"""Deterministic mutation scope resolution (M5b step 1).

Scope is resolved at plan time and bound into the approval hash: explicit
``--mutation-paths`` win, otherwise non-test source files are discovered
(approved-case evidence files first), and ``--changed-since`` narrows to
changed source files.  Nothing here executes target code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.fs_utils import iter_pruned_files
from asta.mutation.models import (
    MutationConfig,
    is_test_path,
    validate_target_path,
)

PYTHON_SUFFIXES = (".py",)
JS_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
MAX_DISCOVERED_TARGETS = 100
_CONFIG_NAMES = {
    "setup.py", "conftest.py", "vite.config.ts", "vite.config.js",
    "vitest.config.ts", "vitest.config.js", "jest.config.js",
    "jest.config.ts", "webpack.config.js", "babel.config.js",
    "stryker.conf.js", "stryker.conf.json", "mutmut_config.py",
}


def _is_mutatable(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if name in _CONFIG_NAMES or name.endswith(".d.ts"):
        return False
    if is_test_path(rel):
        return False
    return rel.endswith(PYTHON_SUFFIXES + JS_SUFFIXES)


def discover_targets(source_path: Path) -> list[str]:
    """All mutatable source files, deterministic order."""
    source_path = Path(source_path)
    if not source_path.is_dir():
        return []
    out: list[str] = []
    for candidate in iter_pruned_files(
        source_path, ("*.py", "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs")
    ):
        rel = candidate.relative_to(source_path).as_posix()
        if _is_mutatable(rel):
            out.append(rel)
    return sorted(out)


def expand_explicit_targets(source_path: Path, paths: list[str]) -> list[str]:
    """Expand explicit files/dirs; missing or non-source paths are errors."""
    source_path = Path(source_path)
    out: list[str] = []
    for raw in paths:
        rel = validate_target_path(raw)
        candidate = source_path / Path(*rel.split("/"))
        if candidate.is_dir():
            expanded = [
                p.relative_to(source_path).as_posix()
                for p in iter_pruned_files(
                    candidate,
                    ("*.py", "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs"),
                )
            ]
            expanded = [p for p in expanded if _is_mutatable(p)]
            if not expanded:
                raise ValueError(
                    f"mutation target directory contains no mutatable "
                    f"Python/JS/TS source files: {raw!r}"
                )
            out.extend(expanded)
        elif candidate.is_file():
            if not _is_mutatable(rel):
                raise ValueError(
                    f"mutation target is not a mutatable Python/JS/TS "
                    f"source file: {raw!r}"
                )
            out.append(rel)
        else:
            raise ValueError(
                f"mutation target path does not exist in the project: {raw!r}"
            )
    return sorted(dict.fromkeys(out))


def _preferred_from_cases(test_cases: Any) -> list[str]:
    preferred: list[str] = []
    if isinstance(test_cases, dict):
        for case in test_cases.get("cases") or []:
            if not isinstance(case, dict):
                continue
            for evidence in case.get("evidence") or []:
                if isinstance(evidence, dict) and evidence.get("file"):
                    rel = str(evidence["file"]).replace("\\", "/")
                    if _is_mutatable(rel) and rel not in preferred:
                        preferred.append(rel)
    return preferred


def mutation_requested(authorization_manifest: dict | None) -> dict | None:
    """Return the raw mutation request dict, or None when not opted in.

    Opt-in sources, in order: explicit ``mutation`` manifest entry (plan
    CLI ``--techniques mutation``), then an approved mutation-technique
    case in a ``--from-cases`` payload.
    """
    auth = authorization_manifest or {}
    raw = auth.get("mutation")
    if isinstance(raw, dict) and raw.get("enabled", True):
        return dict(raw)
    if raw is True:
        return {"enabled": True, "techniques": ["mutation"]}
    techniques = auth.get("techniques") or []
    if "mutation" in [str(t).lower() for t in techniques]:
        return {"enabled": True, "techniques": ["mutation"]}
    test_cases = auth.get("test_cases") or {}
    if isinstance(test_cases, dict):
        for case in test_cases.get("cases") or []:
            if isinstance(case, dict) and case.get("technique") == "mutation":
                return {
                    "enabled": True,
                    "techniques": ["mutation"],
                    "source": "approved_mutation_case",
                }
    return None


def resolve_mutation_config(
    *,
    source_path: Path,
    authorization_manifest: dict | None,
    changed_files: list[str] | None = None,
    changed_since: str | None = None,
    full_suite: bool = False,
) -> MutationConfig | None:
    """Resolve the approval-bound config, or None when not opted in."""
    request = mutation_requested(authorization_manifest)
    if request is None:
        return None
    auth = authorization_manifest or {}
    explicit = [str(p) for p in (request.get("target_paths") or [])]
    preferred = _preferred_from_cases(auth.get("test_cases"))
    discovered_count = 0
    truncated = False
    if explicit:
        targets = expand_explicit_targets(Path(source_path), explicit)
    else:
        discovered = discover_targets(Path(source_path))
        discovered_count = len(discovered)
        ordered = [p for p in preferred if p in discovered] + [
            p for p in discovered if p not in preferred
        ]
        targets = ordered[:MAX_DISCOVERED_TARGETS]
        truncated = len(ordered) > MAX_DISCOVERED_TARGETS
    changed_only = bool(changed_since) and not full_suite
    if changed_only:
        changed = {
            str(p).replace("\\", "/") for p in (changed_files or [])
        }
        targets = [p for p in targets if p in changed]
    config = MutationConfig(
        enabled=True,
        techniques=["mutation"],
        target_paths=sorted(targets),
        python_target_paths=sorted(
            p for p in targets if p.endswith(PYTHON_SUFFIXES)
        ),
        js_target_paths=sorted(p for p in targets if p.endswith(JS_SUFFIXES)),
        max_mutants=int(request.get("max_mutants") or 200),
        timeout_seconds=int(request.get("timeout_seconds") or 600),
        per_mutant_timeout_seconds=int(
            request.get("per_mutant_timeout_seconds") or 60
        ),
        changed_since=changed_since,
        changed_files_only=changed_only,
        discovered_target_count=discovered_count,
        discovery_truncated=truncated,
    )
    return config
