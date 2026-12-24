"""Small stdlib filesystem traversal helpers with directory pruning."""

from __future__ import annotations

import fnmatch
import os
import re
import tempfile
from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path

DEFAULT_IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".asta",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        "bin",
        "obj",
    }
)


def iter_pruned_files(
    root: Path,
    patterns: Sequence[str] = ("*",),
    *,
    ignore_dirs: AbstractSet[str] = DEFAULT_IGNORE_DIRS,
    sort_entries: bool = True,
) -> Iterator[Path]:
    """Yield files under ``root`` matching any glob pattern while pruning ignored directories."""
    if not root.is_dir():
        return
    normalized_patterns = tuple(p.replace("\\", "/") for p in patterns)
    has_path_pattern = any("/" in p for p in normalized_patterns)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if sort_entries:
            dirnames[:] = sorted(d for d in dirnames if d not in ignore_dirs)
            iter_files = sorted(filenames)
        else:
            dirnames[:] = [d for d in dirnames if d not in ignore_dirs]
            iter_files = filenames
        dir_path = Path(dirpath)
        for fname in iter_files:
            candidate = dir_path / fname
            rel_posix = (
                candidate.relative_to(root).as_posix() if has_path_pattern else ""
            )
            matched = False
            for pat in normalized_patterns:
                if "/" in pat:
                    # Match relative suffix patterns like "__tests__/*.js" anywhere in the tree.
                    if fnmatch.fnmatch(rel_posix, pat) or fnmatch.fnmatch(rel_posix, f"*/{pat}"):
                        matched = True
                        break
                elif fnmatch.fnmatch(fname, pat):
                    matched = True
                    break
            if matched:
                yield candidate


def has_pruned_file(
    root: Path,
    patterns: Sequence[str],
    *,
    ignore_dirs: AbstractSet[str] = DEFAULT_IGNORE_DIRS,
) -> bool:
    """Return True if at least one file under ``root`` matches any pattern (pruned walk)."""
    return next(iter_pruned_files(root, patterns, ignore_dirs=ignore_dirs, sort_entries=False), None) is not None


_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def validate_safe_id(value: str, *, kind: str = "ID") -> str:
    """Reject IDs that could escape a directory when used as a path component."""
    text = str(value or "")
    if text in {".", ".."} or not _SAFE_ID_RE.fullmatch(text):
        raise ValueError(f"Unsafe {kind}: {value!r}")
    return text


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write text via tmp file + os.replace so readers never see a torn file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
