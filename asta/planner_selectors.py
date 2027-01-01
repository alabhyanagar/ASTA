"""Deterministic subproject, marker, and non-overlapping test-selector helpers for planner."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from asta.fs_utils import iter_pruned_files

IGNORED_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".asta", "node_modules", "dist", "build"}
)


def resolve_subproject_dir(source_path: Path, filenames: tuple[str, ...]) -> str:
    """Return safe relative subproject directory containing the first matching manifest."""
    if not source_path.exists() or not source_path.is_dir():
        return "."
    for pattern in filenames:
        matches = [
            m
            for m in iter_pruned_files(source_path, (pattern,), ignore_dirs=IGNORED_DIRS)
            if m.is_file()
        ]
        if matches:
            rel_dir = matches[0].parent.relative_to(source_path).as_posix()
            return "." if rel_dir in {"", "."} else rel_dir
    return "."


def selectors_use_marker(source_path: Path, selectors: list[str], marker: str) -> bool:
    """Return True when selected test files actually reference `@pytest.mark.<marker>`."""
    if not source_path.exists() or not source_path.is_dir():
        return False
    pattern = re.compile(rf"\bmark\.{re.escape(marker)}\b")
    for sel in selectors:
        rel_sel = sel.split("::", 1)[0]
        target = source_path if rel_sel in {"", "."} else (source_path / rel_sel)
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = list(
                iter_pruned_files(target, ("*.py",), ignore_dirs=IGNORED_DIRS, sort_entries=False)
            )
        else:
            candidates = []
        for file_path in candidates:
            try:
                if pattern.search(file_path.read_text(encoding="utf-8", errors="ignore")):
                    return True
            except OSError:
                continue
    return False


def expand_pytest_selectors(source_path: Path, sels: list[str], ignores: list[str]) -> set[str]:
    """Expand pytest directory/file selectors minus ignored paths into relative POSIX paths."""
    expanded: set[str] = set()
    for sel in sels:
        target = source_path / sel
        if target.is_dir():
            for candidate in iter_pruned_files(target, ("*.py",), ignore_dirs=IGNORED_DIRS):
                if candidate.is_file():
                    expanded.add(candidate.relative_to(source_path).as_posix())
        elif target.is_file():
            expanded.add(Path(sel).as_posix())
    for ignore in ignores:
        target = source_path / ignore
        if target.is_dir():
            for candidate in iter_pruned_files(target, ("*.py",), ignore_dirs=IGNORED_DIRS):
                if candidate.is_file():
                    expanded.discard(candidate.relative_to(source_path).as_posix())
        else:
            expanded.discard(Path(ignore).as_posix())
    return expanded


_MOCK_ENV_RE = re.compile(r"\bASTA_MOCK_[A-Z0-9_]*_URL\b")


def mock_dependent_test_files(source_path: Path) -> list[str]:
    """Relative paths of test files that require ASTA mock sidecars.

    Such tests read ``ASTA_MOCK_<SERVICE>_URL`` (injected only when a
    plan opts into ``--requires-mocks``).  Including them in a plan
    without mocks guarantees a KeyError failure unrelated to the code
    under test (manual M5c finding: leftover M5b ``test_mock_health``
    failed the protocol/async run), so the planner excludes them
    unless mocks are part of the plan.
    """
    if not source_path.exists() or not source_path.is_dir():
        return []
    found: list[str] = []
    for path in iter_pruned_files(source_path, ("*.py",), ignore_dirs=IGNORED_DIRS):
        rel = path.relative_to(source_path)
        if not (rel.name.startswith("test_") or rel.name.endswith("_test.py")):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if _MOCK_ENV_RE.search(text):
            found.append(rel.as_posix())
    return sorted(found)


def _expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]+)\}", pattern)
    if not match:
        return [pattern]
    out: list[str] = []
    for alt in match.group(1).split(","):
        out.extend(_expand_braces(pattern[:match.start()] + alt + pattern[match.end():]))
    return out


def _vitest_include_patterns(pkg_root: Path) -> list[str]:
    """Literal `include: [...]` patterns from the Vitest config, if any.

    Vitest applies config include patterns on top of CLI file filters:
    a selector outside them yields "No test files found" (exit 1, no
    JUnit) instead of running — e.g. PolyCalc's
    ``include: ['tests/**/*.test.tsx']`` excludes
    ``tests/integration/api.test.ts`` (manual M5b finding).
    """
    for cfg in ("vitest.config.ts", "vitest.config.js",
                "vitest.config.mts", "vitest.config.mjs"):
        path = pkg_root / cfg
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        match = re.search(r"include\s*:\s*\[([^\]]*)\]", text)
        if not match:
            return []
        patterns: list[str] = []
        for raw in re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)):
            patterns.extend(_expand_braces(raw.removeprefix("./")))
        return patterns
    return []

def resolve_js_selectors(
    source_path: Path, *, integration: bool = False
) -> tuple[str, str, list[str], list[str]]:
    """Resolve workdir, runner (vitest/jest), and non-overlapping JS/TS test selectors."""
    if not source_path.exists() or not source_path.is_dir():
        return ".", "jest", [], []
    pkg_dirs: list[Path] = []
    for pattern in (
        "vitest.config.ts",
        "vitest.config.js",
        "vitest.config.mts",
        "jest.config.js",
        "jest.config.ts",
    ):
        for m in iter_pruned_files(source_path, (pattern,), ignore_dirs=IGNORED_DIRS):
            if m.is_file() and m.parent not in pkg_dirs:
                pkg_dirs.append(m.parent)
    pkg_root = pkg_dirs[0] if pkg_dirs else source_path
    rel_pkg = pkg_root.relative_to(source_path).as_posix()
    rel_pkg = "." if rel_pkg in {"", "."} else rel_pkg

    is_vitest = any(
        (pkg_root / cfg).exists()
        for cfg in ("vitest.config.ts", "vitest.config.js", "vitest.config.mts", "vitest.config.mjs")
    )
    runner = "vitest" if is_vitest else "jest"

    patterns = ("*.test.js", "*.test.jsx", "*.test.ts", "*.test.tsx", "*.spec.js", "*.spec.ts")
    test_files = sorted(
        {
            p
            for p in iter_pruned_files(
                pkg_root, patterns, ignore_dirs=IGNORED_DIRS, sort_entries=False
            )
            if p.is_file()
        }
    )
    int_files = [
        p
        for p in test_files
        if any(
            part.lower() in {"integration", "integrations"}
            for part in p.relative_to(pkg_root).parts[:-1]
        )
        or "integration" in p.stem.lower()
    ]
    unit_files = [p for p in test_files if p not in int_files]

    selected = int_files if integration else unit_files
    if not selected and not integration and test_files:
        selected = test_files
    if runner == "vitest" and selected:
        include = _vitest_include_patterns(pkg_root)
        if include:
            selected = [
                p for p in selected
                if any(
                    PurePosixPath(p.relative_to(pkg_root).as_posix()).match(pat)
                    # Glob **/ also matches zero directories in Vitest.
                    or PurePosixPath(
                        p.relative_to(pkg_root).as_posix()
                    ).match(pat.replace("**/", ""))
                    for pat in include
                )
            ]
    selectors = sorted(p.relative_to(pkg_root).as_posix() for p in selected)
    return rel_pkg, runner, selectors, []


def js_coverage_supported(source_path: Path, pkg_rel: str) -> bool:
    """True when the target project declares a Vitest coverage provider."""
    pkg_dir = source_path if pkg_rel in {"", "."} else source_path / pkg_rel
    manifest_path = pkg_dir / "package.json"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    deps: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        section = data.get(key)
        if isinstance(section, dict):
            deps.update(section)
    return any(str(name).startswith("@vitest/coverage") for name in deps)


def resolve_pytest_selectors(
    source_path: Path,
    included_caps: set[str],
    *,
    mocks_enabled: bool = True,
) -> dict[str, dict[str, Any]]:
    """Compute non-overlapping test selectors for unit and integration pytest checks.

    When ``mocks_enabled`` is False, mock-dependent test files (see
    :func:`mock_dependent_test_files`) are excluded: dropped from
    explicit file selectors and added to ``ignore_paths`` (pytest
    ``--ignore=``) when a directory selector would collect them.
    """
    if not included_caps:
        return {}

    if not source_path.exists() or not source_path.is_dir():
        result: dict[str, dict[str, Any]] = {}
        if "pytest_unit" in included_caps:
            result["pytest_unit"] = {"selectors": ["tests"], "ignore_paths": []}
        if "pytest_integration" in included_caps:
            result["pytest_integration"] = {
                "selectors": ["tests/integration"],
                "ignore_paths": [],
            }
        return result

    all_tests: list[Path] = []
    for path in iter_pruned_files(source_path, ("*.py",), ignore_dirs=IGNORED_DIRS):
        rel = path.relative_to(source_path)
        name = rel.name
        if name.startswith("test_") or name.endswith("_test.py"):
            all_tests.append(rel)

    mock_dependent = (
        [] if mocks_enabled else mock_dependent_test_files(source_path)
    )
    if mock_dependent:
        mock_set = set(mock_dependent)
        all_tests = [rel for rel in all_tests if rel.as_posix() not in mock_set]

    integration_files = [
        rel
        for rel in all_tests
        if any(part.lower() == "integration" for part in rel.parts[:-1])
        or "integration" in rel.name.lower()
    ]
    unit_files = [rel for rel in all_tests if rel not in integration_files]

    unit_dir_exists = (source_path / "tests" / "unit").is_dir()
    int_dir_exists = (source_path / "tests" / "integration").is_dir()
    tests_dir_exists = (source_path / "tests").is_dir()

    def _all_under(files: list[Path], prefix: str) -> bool:
        return bool(files) and all(
            f.as_posix().startswith(prefix.rstrip("/") + "/") for f in files
        )

    result = {}
    if "pytest_unit" in included_caps and "pytest_integration" in included_caps:
        if (
            unit_dir_exists
            and _all_under(unit_files, "tests/unit")
            and int_dir_exists
            and _all_under(integration_files, "tests/integration")
        ):
            result["pytest_unit"] = {"selectors": ["tests/unit"], "ignore_paths": []}
            result["pytest_integration"] = {
                "selectors": ["tests/integration"],
                "ignore_paths": [],
            }
        elif (
            int_dir_exists
            and _all_under(integration_files, "tests/integration")
            and tests_dir_exists
            and _all_under(unit_files, "tests")
        ):
            result["pytest_unit"] = {
                "selectors": ["tests"],
                "ignore_paths": ["tests/integration"],
            }
            result["pytest_integration"] = {
                "selectors": ["tests/integration"],
                "ignore_paths": [],
            }
        elif unit_files and integration_files:
            result["pytest_unit"] = {
                "selectors": sorted(f.as_posix() for f in unit_files),
                "ignore_paths": [],
            }
            result["pytest_integration"] = {
                "selectors": sorted(f.as_posix() for f in integration_files),
                "ignore_paths": [],
            }
        else:
            single_sel = ["tests"] if tests_dir_exists else ["."]
            result["pytest_unit"] = {"selectors": single_sel, "ignore_paths": []}
            result["pytest_integration"] = {
                "unsupported_reason": (
                    "Cannot separate integration tests from unit suite into non-overlapping selectors; "
                    "representing the suite once under pytest_unit to prevent duplicate execution."
                )
            }
    elif "pytest_unit" in included_caps:
        if unit_dir_exists and _all_under(unit_files, "tests/unit"):
            result["pytest_unit"] = {"selectors": ["tests/unit"], "ignore_paths": []}
        elif (
            int_dir_exists
            and _all_under(integration_files, "tests/integration")
            and tests_dir_exists
            and _all_under(unit_files, "tests")
        ):
            result["pytest_unit"] = {
                "selectors": ["tests"],
                "ignore_paths": ["tests/integration"],
            }
        elif unit_files and integration_files:
            result["pytest_unit"] = {
                "selectors": sorted(f.as_posix() for f in unit_files),
                "ignore_paths": [],
            }
        elif tests_dir_exists:
            result["pytest_unit"] = {"selectors": ["tests"], "ignore_paths": []}
        elif all_tests:
            result["pytest_unit"] = {
                "selectors": sorted(f.as_posix() for f in all_tests),
                "ignore_paths": [],
            }
        else:
            result["pytest_unit"] = {"selectors": ["."], "ignore_paths": []}
    elif "pytest_integration" in included_caps:
        if int_dir_exists and _all_under(integration_files, "tests/integration"):
            result["pytest_integration"] = {
                "selectors": ["tests/integration"],
                "ignore_paths": [],
            }
        elif integration_files:
            result["pytest_integration"] = {
                "selectors": sorted(f.as_posix() for f in integration_files),
                "ignore_paths": [],
            }
        else:
            result["pytest_integration"] = {
                "unsupported_reason": "No distinct integration test selector found."
            }
    if mock_dependent:
        def _is_integration(rel: str) -> bool:
            parts = PurePosixPath(rel).parts
            return (
                any(part.lower() == "integration" for part in parts[:-1])
                or "integration" in parts[-1].lower()
            )

        for cap, entry in result.items():
            selectors = entry.get("selectors")
            if not selectors:
                continue
            kept: list[str] = []
            ignores = list(entry.get("ignore_paths", []))
            excluded_here: list[str] = []
            for sel in selectors:
                if sel in mock_dependent:
                    excluded_here.append(sel)
                    continue
                kept.append(sel)
                for mock_file in mock_dependent:
                    if sel == "." or mock_file.startswith(sel.rstrip("/") + "/"):
                        if mock_file not in ignores:
                            ignores.append(mock_file)
                        excluded_here.append(mock_file)
            # Explicit file selectors already dropped mock files via
            # all_tests filtering; still record what was excluded.
            relevant = [
                m for m in mock_dependent
                if _is_integration(m) == (cap == "pytest_integration")
            ]
            if excluded_here or relevant:
                entry["excluded_mock_dependent"] = sorted(
                    set(excluded_here) | set(relevant))
            if kept:
                entry["selectors"] = kept
                entry["ignore_paths"] = ignores
            else:
                entry.pop("selectors", None)
                entry.pop("ignore_paths", None)
                entry["unsupported_reason"] = (
                    "Only mock-dependent tests found (require "
                    "--requires-mocks); excluded from this plan: "
                    + ", ".join(sorted(set(excluded_here)))
                )
    return result
