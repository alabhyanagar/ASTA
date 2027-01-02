"""Deterministic, incremental codebase indexer (G1 step 1).

Walks a project, reuses SymbolContextExtractor's static parsers, and records
per-file symbols/routes/schemas/imports/calls/test names plus content hashes.
Never imports or executes target code; never writes into the target repo.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from asta.audit import SecretRedactor
from asta.context_extractor import (
    IGNORED_CONTEXT_DIRS,
    SUPPORTED_EXTENSIONS,
    SymbolContextExtractor,
)
from asta.fs_utils import iter_pruned_files
from asta.understand.models import CodeIndex, IndexedFile, IndexStats

MAX_FILE_BYTES = 512 * 1024
DEFAULT_MAX_FILES = 5000
_DOC_EXTENSIONS = {".md": "markdown"}
# M5c: protocol contract files are indexed for discovery evidence.
_PROTOCOL_EXTENSIONS = {
    ".graphql": "graphql", ".graphqls": "graphql",
    ".proto": "proto", ".wsdl": "wsdl",
}
_TEST_DIR_NAMES = {"tests", "test", "__tests__", "spec", "specs"}
_JS_IMPORT_RE = re.compile(r"""(?:from|require\()\s*['"]([^'"]+)['"]""")
_JS_TEST_RE = re.compile(r"""\b(?:it|test|describe)\s*\(\s*['"`]([^'"`]+)['"`]""")
_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_HEADING_RE = re.compile(r"^#{1,4}\s+(.+)$")


def is_test_path(rel_posix: str) -> bool:
    parts = [p.lower() for p in rel_posix.split("/")]
    name = parts[-1]
    if any(p in _TEST_DIR_NAMES for p in parts[:-1]):
        return True
    return (
        name.startswith("test_")
        or name.endswith(("_test.py", "_test.go"))
        or ".test." in name
        or ".spec." in name
        or name.endswith(("test.java", "tests.java", "it.java", "test.cs", "tests.cs"))
    )


def _scrub(text: str) -> str:
    redacted, _ = SecretRedactor.redact_text(text)
    return redacted


def _python_details(source: str) -> tuple[list[str], list[str], list[str], bool]:
    """Return (raw imports, called names, test names, parse_error)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], [], [], True
    imports: list[str] = []
    calls: list[str] = []
    tests: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            imports.append(prefix + (node.module or ""))
            imports.extend(f"{prefix}{node.module or ''}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                calls.append(func.id)
            elif isinstance(func, ast.Attribute):
                calls.append(func.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                tests.append(node.name)
    return sorted(set(imports)), sorted(set(calls)), tests, False


def _generic_details(source: str, language: str) -> tuple[list[str], list[str], list[str]]:
    imports = sorted(set(_JS_IMPORT_RE.findall(source))) if language in {
        "javascript",
        "typescript",
    } else []
    tests = _JS_TEST_RE.findall(source) if language in {"javascript", "typescript"} else []
    calls = sorted(set(_CALL_RE.findall(source)))
    return imports, calls, tests


def build_index(
    root: Path,
    *,
    project_id: str | None = None,
    previous: CodeIndex | None = None,
    rebuild: bool = False,
    max_files: int = DEFAULT_MAX_FILES,
) -> CodeIndex:
    """Index ``root`` incrementally against ``previous`` (unless rebuild)."""
    root = Path(root).resolve()
    prev_map = {} if (rebuild or previous is None) else previous.file_map()
    extractor = SymbolContextExtractor(root, char_budget=10_000_000)
    extensions = {**SUPPORTED_EXTENSIONS, **_DOC_EXTENSIONS, **_PROTOCOL_EXTENSIONS}

    from asta.mobile.discovery import is_mobile_discovery_file

    candidates: list[Path] = []
    for path in iter_pruned_files(root, ("*",), ignore_dirs=IGNORED_CONTEXT_DIRS):
        if not path.is_file() or path.is_symlink():
            continue
        rel_posix = path.relative_to(root).as_posix()
        if path.suffix.lower() in extensions or is_mobile_discovery_file(rel_posix):
            candidates.append(path)
    candidates.sort(key=lambda p: p.relative_to(root).as_posix())

    omitted: list[str] = []
    truncated = False
    if len(candidates) > max_files:
        truncated = True
        omitted.extend(p.relative_to(root).as_posix() for p in candidates[max_files:])
        candidates = candidates[:max_files]

    files: list[IndexedFile] = []
    added = changed = reused = 0
    seen: set[str] = set()
    for path in candidates:
        rel = path.relative_to(root).as_posix()
        seen.add(rel)
        try:
            stat = path.stat()
            if stat.st_size > MAX_FILE_BYTES:
                omitted.append(rel)
                truncated = True
                continue
            raw = path.read_bytes()
        except OSError:
            omitted.append(rel)
            continue
        digest = hashlib.sha256(raw).hexdigest()
        prev = prev_map.get(rel)
        if prev is not None and prev.content_hash == digest:
            files.append(prev)
            reused += 1
            continue
        if prev is None:
            added += 1
        else:
            changed += 1
        language = extensions.get(path.suffix.lower(), "mobile")
        source = raw.decode("utf-8", errors="ignore")
        entry = IndexedFile(
            path=rel,
            language=language,
            size_bytes=stat.st_size,
            mtime=stat.st_mtime,
            content_hash=digest,
            is_test=is_test_path(rel),
        )
        from asta.protocols.discovery import scan_text

        entry.protocol_signals = scan_text(rel, source)
        if language in {"graphql", "proto", "wsdl", "mobile"}:
            pass  # contract file: signals above are the evidence
        elif language == "markdown":
            entry.headings = [
                _scrub(m.group(1).strip())[:160]
                for line in source.splitlines()
                if (m := _HEADING_RE.match(line.strip()))
            ][:50]
        else:
            module = extractor._extract_module(rel)  # noqa: SLF001 - internal reuse
            if module is not None:
                entry.symbols = module.symbols
                entry.routes = module.routes
                entry.schemas = module.schemas
                entry.internal_imports = module.internal_imports
            if language == "python":
                entry.imports, entry.calls, entry.test_names, entry.parse_error = (
                    _python_details(source)
                )
            else:
                entry.imports, entry.calls, entry.test_names = _generic_details(
                    source, language
                )
            if entry.is_test and not entry.test_names:
                entry.test_names = [s.name for s in entry.symbols if "test" in s.name.lower()]
        files.append(entry)

    removed = len(set(prev_map) - seen) if prev_map else 0
    index_hash = hashlib.sha256(
        "\n".join(f"{f.path}:{f.content_hash}" for f in files).encode()
    ).hexdigest()
    stats = IndexStats(
        files_indexed=len(files),
        files_added=added,
        files_changed=changed,
        files_removed=removed,
        files_reused=reused,
        symbols=sum(len(f.symbols) for f in files),
        routes=sum(len(f.routes) for f in files),
        schemas=sum(len(f.schemas) for f in files),
        test_files=sum(1 for f in files if f.is_test),
        tests=sum(len(f.test_names) for f in files),
        protocol_signals=sum(len(f.protocol_signals) for f in files),
    )
    return CodeIndex(
        project_id=project_id,
        root_name=root.name,
        index_hash=index_hash,
        files=files,
        omitted_files=sorted(set(omitted)),
        truncated=truncated,
        stats=stats,
    )
