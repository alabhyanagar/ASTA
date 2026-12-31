"""AI-free test gap analysis and draft generation for ASTA."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asta.inspection import inspect_project

logger = logging.getLogger(__name__)
_SCAN_IGNORE_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", ".asta", "__pycache__", "dist", "build", "target", "bin", "obj"}
)


class _AIGapsPayload(BaseModel):
    """Payload for AI-generated gaps and suggestions."""

    model_config = ConfigDict(extra="forbid")

    gaps: list[dict[str, Any]] = Field(default_factory=list)
    suggestions: list[dict[str, Any]] = Field(default_factory=list)


@dataclass(frozen=True)
class GapAnalysisResult:
    """Result of test gap analysis."""
    project_path: str
    stacks: list[str]
    existing_coverage: dict[str, int]
    gaps: list[dict[str, Any]]
    suggested_checks: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_path": self.project_path,
            "stacks": self.stacks,
            "existing_coverage": self.existing_coverage,
            "gaps": self.gaps,
            "suggested_checks": self.suggested_checks,
        }


@dataclass(frozen=True)
class DraftResult:
    """Generated test drafts."""
    project_path: str
    drafts: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_path": self.project_path,
            "drafts": self.drafts,
        }


def _suggest_crawl_playwright_draft(page_contexts: list[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a gap record and starter Playwright .spec.ts from crawled PageContext records."""
    import json as _json

    page_entries: list[tuple[str, list[str]]] = []
    seen_urls: set[str] = set()
    form_count = 0
    for raw in page_contexts[:15]:
        data = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        url = str(data.get("url") or "").strip() or "/"
        forms = list(data.get("forms") or [])
        form_count += len(forms)
        page_controls: list[str] = []
        for form in forms[:3]:
            for field in (form.get("fields") or [])[:5]:
                name = field.get("name")
                if name:
                    sel = f'[name="{name}"]'
                    stmt = f"  await expect(page.locator({_json.dumps(sel)}).first()).toBeVisible();"
                    if stmt not in page_controls:
                        page_controls.append(stmt)
        if url not in seen_urls:
            seen_urls.add(url)
            page_entries.append((url, page_controls[:8]))

    if not page_entries:
        page_entries = [("/", [])]

    tests_blocks = []
    for idx, (page_url, page_controls) in enumerate(page_entries, start=1):
        extra = ("\n" + "\n".join(page_controls)) if page_controls else ""
        tests_blocks.append(
            f"test('crawled page {idx}: loads cleanly without runtime errors', async ({{ page }}) => {{\n"
            f"  const errors: string[] = [];\n"
            f"  page.on('pageerror', (err) => errors.push(String(err)));\n"
            f"  page.on('console', (msg) => {{ if (msg.type() === 'error') errors.push(msg.text()); }});\n"
            f"  const response = await page.goto({_json.dumps(page_url)}, {{ waitUntil: 'domcontentloaded' }});\n"
            f"  expect(response?.status() ?? 0).toBeLessThan(400);\n"
            f"  expect(errors).toEqual([]);{extra}\n"
            f"}});\n"
        )

    content = (
        "// Auto-generated from ASTA --crawl PageContext discoveries for human review\n"
        "import { test, expect } from '@playwright/test';\n\n"
        + "\n".join(tests_blocks)
    )
    gap = {
        "type": "web_crawl_coverage",
        "stack": "playwright",
        "severity": "medium",
        "description": (
            f"Crawled {len(page_contexts)} live web page(s) ({form_count} form(s)) missing Playwright E2E/a11y specs."
        ),
        "expectation_source": "crawled_dom_context",
    }
    suggestion = {
        "type": "ui",
        "file": "tests/e2e/crawled_web.spec.ts",
        "content": content,
        "description": f"Playwright E2E draft generated from {len(page_entries)} crawled web route(s)",
    }
    return gap, suggestion


def _pascal_identifier(slug: str) -> str:
    parts = [p for p in slug.split("_") if p]
    ident = "".join(p[:1].upper() + p[1:] for p in parts) or "Requirement"
    if ident[0].isdigit():
        ident = f"Req{ident}"
    return ident


def _oracle_already_covered(
    orc_id: str,
    safe_slug: str,
    existing_tests: dict[str, list[Path]],
) -> bool:
    needle_id = orc_id.lower()
    all_files = {p for files in existing_tests.values() for p in files}
    for test_file in all_files:
        stem_lower = test_file.stem.lower()
        if safe_slug and (safe_slug in stem_lower or needle_id in stem_lower):
            return True
        try:
            text = test_file.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        if needle_id in text or (safe_slug and f"oracle_id={safe_slug}" in text):
            return True
    return False


def _build_oracle_draft(
    *,
    orc_id: str,
    safe_slug: str,
    title: str,
    criteria: list[str],
    stacks: list[str],
    intake_mode: str,
    target_url: str | None,
) -> dict[str, Any]:
    import json as _json

    stack_set = {s.lower() for s in stacks}
    has_python = any(s.startswith("python") for s in stack_set)
    has_js_web = any(s.startswith(("javascript", "typescript", "playwright")) for s in stack_set)
    has_go = any(s.startswith("go") for s in stack_set)
    has_java = any(s.startswith("java") and not s.startswith("javascript") for s in stack_set)
    has_dotnet = any(s.startswith(("dotnet", "csharp")) for s in stack_set)
    criteria_lines = criteria or [f"Verify requirement: {title}"]

    if intake_mode == "black_box" or (not has_python and has_js_web):
        ac_comments = "\n".join(f"// AC: {c}" for c in criteria_lines)
        goto_url = target_url or "/"
        content = (
            f"// Requirement oracle draft for {title}\n"
            f"// Expectation source: user_criteria (oracle_id={orc_id})\n"
            f"{ac_comments}\n"
            "import { test, expect } from '@playwright/test';\n\n"
            f"test({_json.dumps(f'{orc_id}: {title}')}, async ({{ page }}) => {{\n"
            f"  const response = await page.goto({_json.dumps(goto_url)}, {{ waitUntil: 'domcontentloaded' }});\n"
            "  expect(response?.status() ?? 0).toBeLessThan(400);\n"
            "  await expect(page.locator('body')).toBeVisible();\n"
            "});\n"
        )
        return {
            "type": "requirement_oracle",
            "test_type": "acceptance",
            "stack": "playwright" if intake_mode == "black_box" else "typescript",
            "file": f"tests/requirements/{safe_slug}.spec.ts",
            "content": content,
            "description": f"Playwright requirement oracle draft for '{title}'",
        }

    if has_go and not has_python:
        fn_name = _pascal_identifier(safe_slug)
        ac_comments = "\n".join(f"// AC: {c}" for c in criteria_lines)
        content = (
            "package requirements\n\n"
            "import \"testing\"\n\n"
            f"// Requirement oracle draft for {title}\n"
            f"// Expectation source: user_criteria (oracle_id={orc_id})\n"
            f"{ac_comments}\n"
            f"func Test{fn_name}(t *testing.T) {{\n"
            f'\tt.Skip("Review and implement oracle checks for {title}")\n'
            "}\n"
        )
        return {
            "type": "requirement_oracle",
            "test_type": "acceptance",
            "stack": "go",
            "file": f"tests/requirements/{safe_slug}_test.go",
            "content": content,
            "description": f"Go requirement oracle draft for '{title}'",
        }

    if has_java and not has_python:
        cls_name = f"{_pascal_identifier(safe_slug)}Test"
        ac_comments = "\n".join(f"// AC: {c}" for c in criteria_lines)
        content = (
            "package requirements;\n\n"
            "import org.junit.jupiter.api.Disabled;\n"
            "import org.junit.jupiter.api.Test;\n\n"
            f"// Expectation source: user_criteria (oracle_id={orc_id})\n"
            f"{ac_comments}\n"
            f"public class {cls_name} {{\n"
            "    @Test\n"
            f'    @Disabled("Review and implement oracle checks for {title}")\n'
            "    void verifiesRequirement() {\n"
            "    }\n"
            "}\n"
        )
        return {
            "type": "requirement_oracle",
            "test_type": "acceptance",
            "stack": "java",
            "file": f"src/test/java/requirements/{cls_name}.java",
            "content": content,
            "description": f"JUnit requirement oracle draft for '{title}'",
        }

    if has_dotnet and not has_python:
        cls_name = f"{_pascal_identifier(safe_slug)}Tests"
        ac_comments = "\n".join(f"// AC: {c}" for c in criteria_lines)
        content = (
            "using Xunit;\n\n"
            f"// Expectation source: user_criteria (oracle_id={orc_id})\n"
            f"{ac_comments}\n"
            f"public class {cls_name}\n{{\n"
            f'    [Fact(Skip = "Review and implement oracle checks for {title}")]\n'
            "    public void VerifiesRequirement()\n    {\n    }\n"
            "}\n"
        )
        return {
            "type": "requirement_oracle",
            "test_type": "acceptance",
            "stack": "dotnet",
            "file": f"tests/requirements/{cls_name}.cs",
            "content": content,
            "description": f".NET requirement oracle draft for '{title}'",
        }

    if has_python:
        criteria_comments = "\n".join(f"# AC: {c}" for c in criteria_lines)
        return {
            "type": "requirement_oracle",
            "test_type": "acceptance",
            "stack": "python",
            "file": f"tests/requirements/test_{safe_slug}.py",
            "content": (
                f'"""Requirement oracle verification stub for {title}."""\n'
                f"# Expectation source: user_criteria (oracle_id={orc_id})\n"
                f"{criteria_comments}\n"
                "import pytest\n\n\n"
                f"_ORACLE_CRITERIA = {_json.dumps(criteria_lines)}\n\n\n"
                "@pytest.mark.acceptance\n"
                f"def test_{safe_slug}() -> None:\n"
                "    assert len(_ORACLE_CRITERIA) >= 1\n"
            ),
            "description": f"Requirement oracle test draft for '{title}'",
        }

    ac_md = "\n".join(f"- [ ] {c}" for c in criteria_lines)
    return {
        "type": "requirement_oracle",
        "test_type": "acceptance",
        "stack": "general",
        "file": f"tests/requirements/{safe_slug}.md",
        "content": (
            f"# {title}\n\n"
            f"Expectation source: `user_criteria` (`oracle_id={orc_id}`)\n\n"
            f"## Acceptance Criteria\n{ac_md}\n"
        ),
        "description": f"Requirement oracle checklist draft for '{title}'",
    }


def analyze_test_gaps(
    project_path: str,
    *,
    oracles: list[Any] | None = None,
    page_contexts: list[Any] | None = None,
    context_bundle: Any = None,
    intake_mode: str = "local",
    target_url: str | None = None,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> GapAnalysisResult:
    """
    Analyze test gaps in a project without AI.

    Uses static analysis of source code, existing tests, and framework patterns
    to identify uncovered code paths, missing test types, and weak assertions.

    When ai_enabled=True and llm_client is provided, uses AI to enhance gap analysis
    and generate more comprehensive suggestions.
    """
    project_root = Path(project_path).resolve()
    inspection = inspect_project(str(project_root))

    # Extract detected stacks (combining framework stacks + base language facts without duplication)
    stacks: list[str] = []
    for fact in inspection.facts:
        if fact.category == "stack" and fact.name not in stacks:
            stacks.append(fact.name)
    for fact in inspection.facts:
        if fact.category == "language":
            raw_lang = (
                str(fact.value)
                if fact.name == "primary" and fact.value
                else str(fact.name)
            ).lower()
            if raw_lang in {"", "unknown"}:
                continue
            mapped = "dotnet" if raw_lang in {"csharp", "fsharp"} else raw_lang
            if not any(s.lower().startswith(mapped) for s in stacks):
                stacks.append(mapped)

    # Analyze existing tests
    existing_tests = _scan_existing_tests(project_root)
    existing_coverage = _calculate_coverage_summary(existing_tests)

    # Identify gaps per stack
    gaps = []
    suggested_checks = []

    for stack in stacks:
        stack_gaps, stack_suggestions = _analyze_stack_gaps(project_root, stack, existing_tests)
        gaps.extend(stack_gaps)
        suggested_checks.extend(stack_suggestions)

    # Add general gaps (skipped for black_box URL targets without local repos)
    general_gaps, general_suggestions = _analyze_general_gaps(
        project_root, existing_tests, stacks=stacks, intake_mode=intake_mode
    )
    gaps.extend(general_gaps)
    suggested_checks.extend(general_suggestions)

    for orc in oracles or []:
        title = orc.title if hasattr(orc, "title") else str(orc.get("title") or "Requirement")
        orc_id = orc.oracle_id if hasattr(orc, "oracle_id") else str(orc.get("oracle_id") or "orc")
        criteria = (
            list(orc.acceptance_criteria)
            if hasattr(orc, "acceptance_criteria")
            else list(orc.get("acceptance_criteria") or [])
        )
        safe_slug = "".join(ch if ch.isalnum() else "_" for ch in orc_id.lower()).strip("_") or "oracle"
        if _oracle_already_covered(orc_id, safe_slug, existing_tests):
            continue
        gaps.append(
            {
                "type": "requirement_oracle",
                "oracle_id": orc_id,
                "severity": "medium",
                "description": f"Requirement oracle '{title}' ({len(criteria)} criteria) needs verification test coverage.",
                "expectation_source": "user_criteria",
            }
        )
        suggested_checks.append(
            _build_oracle_draft(
                orc_id=orc_id,
                safe_slug=safe_slug,
                title=title,
                criteria=criteria,
                stacks=stacks,
                intake_mode=intake_mode,
                target_url=target_url,
            )
        )

    if page_contexts:
        bb_gap, bb_suggestion = _suggest_crawl_playwright_draft(page_contexts)
        gaps.append(bb_gap)
        suggested_checks.append(bb_suggestion)

    # AI-enhanced gap analysis (if enabled)
    if ai_enabled and llm_client is not None:
        try:
            ai_gaps, ai_suggestions = _ai_enhance_gaps(
                project_root,
                llm_client,
                stacks,
                existing_tests,
                gaps,
                suggested_checks,
                context_bundle=context_bundle,
                intake_mode=intake_mode,
                confirm_remote_cb=confirm_remote_cb,
            )
            gaps.extend(ai_gaps)
            suggested_checks.extend(ai_suggestions)
        except Exception as exc:
            # FR-AI-004: preserve deterministic gaps on AI fallback/error
            logger.warning("AI gap enhancement failed; keeping deterministic gaps: %s", exc)

    return GapAnalysisResult(
        project_path=str(project_root),
        stacks=stacks,
        existing_coverage=existing_coverage,
        gaps=gaps,
        suggested_checks=suggested_checks,
    )


def _scan_existing_tests(project_root: Path) -> dict[str, list[Path]]:
    """Scan for existing test files across supported languages by type."""
    test_patterns = {
        "unit": [
            "test_*.py",
            "*_test.py",
            "tests/unit/**/*.py",
            "**/*.test.ts",
            "**/*.test.tsx",
            "**/*.test.js",
            "**/*.test.jsx",
            "**/*_test.go",
            "**/*Test.java",
            "**/*Tests.java",
            "**/*Test.cs",
            "**/*Tests.cs",
        ],
        "integration": [
            "tests/integration/**/*.py",
            "tests/*integration*.py",
            "tests/integration/**/*.ts",
            "tests/integration/**/*.js",
            "**/*IT.java",
            "**/*IntegrationTests.cs",
        ],
        "regression": ["tests/regression/**/*.py", "tests/*regression*.py"],
        "system": ["tests/system/**/*.py", "tests/*system*.py", "tests/e2e/**/*.py"],
        "api": ["tests/api/**/*.py", "tests/*api*.py", "tests/api/**/*.ts", "tests/api/**/*.js"],
        "ui": [
            "tests/ui/**/*.py",
            "tests/*ui*.py",
            "tests/*playwright*.py",
            "**/*.spec.ts",
            "**/*.spec.tsx",
            "**/*.spec.js",
        ],
    }

    results = {}
    for test_type, patterns in test_patterns.items():
        files = []
        for pattern in patterns:
            files.extend(project_root.glob(pattern))
        files = [
            f
            for f in files
            if f.is_file() and not any(part in _SCAN_IGNORE_DIRS for part in f.relative_to(project_root).parts)
        ]
        results[test_type] = list(set(files))
    return results


def _calculate_coverage_summary(existing_tests: dict[str, list[Path]]) -> dict[str, int]:
    """Calculate summary of existing test coverage by type."""
    return {test_type: len(files) for test_type, files in existing_tests.items()}


def _analyze_stack_gaps(
    project_root: Path,
    stack: str,
    existing_tests: dict[str, list[Path]]
) -> tuple[list[dict], list[dict]]:
    """Analyze gaps for a specific technology stack."""
    gaps = []
    suggestions = []

    if stack.startswith("python"):
        # Check for missing test types
        if not existing_tests.get("unit"):
            gaps.append({
                "type": "missing_unit_tests",
                "stack": "python",
                "severity": "high",
                "description": "No unit tests found. Add pytest unit tests for core modules.",
            })
            suggestions.append(_suggest_python_unit_tests(project_root))

        if not existing_tests.get("integration"):
            gaps.append({
                "type": "missing_integration_tests",
                "stack": "python",
                "severity": "medium",
                "description": "No integration tests found. Add pytest integration tests for API/service boundaries.",
            })
            suggestions.append(_suggest_python_integration_tests(project_root))

        if not existing_tests.get("api"):
            # Check if this is a web API project by scanning Python source contents (pruned).
            is_web_api = False
            for dirpath, dirnames, filenames in os.walk(project_root):
                dirnames[:] = [d for d in dirnames if d not in _SCAN_IGNORE_DIRS]
                for fname in filenames:
                    if not fname.endswith(".py"):
                        continue
                    try:
                        text = (Path(dirpath) / fname).read_text(encoding="utf-8", errors="ignore").lower()
                    except OSError:
                        continue
                    if any(
                        token in text
                        for token in (
                            "import fastapi",
                            "from fastapi",
                            "import django",
                            "from django",
                            "import flask",
                            "from flask",
                        )
                    ):
                        is_web_api = True
                        break
                if is_web_api:
                    break
            if is_web_api:
                gaps.append({
                    "type": "missing_api_tests",
                    "stack": "python",
                    "severity": "medium",
                    "description": "Web API detected but no API tests found. Add HTTPX/Schemathesis tests.",
                })
                suggestions.append(_suggest_python_api_tests(project_root))

        # Check for mutation testing in pyproject.toml contents (pruned).
        has_mutmut = False
        for dirpath, dirnames, filenames in os.walk(project_root):
            dirnames[:] = [d for d in dirnames if d not in _SCAN_IGNORE_DIRS]
            if "pyproject.toml" in filenames:
                try:
                    content = (Path(dirpath) / "pyproject.toml").read_text(
                        encoding="utf-8", errors="ignore"
                    )
                except OSError:
                    continue
                if "mutmut" in content.lower():
                    has_mutmut = True
                    break
        if not has_mutmut:
            gaps.append({
                "type": "no_mutation_testing",
                "stack": "python",
                "severity": "low",
                "description": "No mutation testing configured. Add mutmut for mutation testing.",
            })

    elif stack.startswith("javascript") or stack.startswith("typescript"):
        if not existing_tests.get("unit"):
            gaps.append({
                "type": "missing_unit_tests",
                "stack": stack,
                "severity": "high",
                "description": f"No {stack} unit tests found. Add Jest/Vitest unit tests.",
            })
            suggestions.append(_suggest_js_unit_tests(project_root, stack))

    elif stack.startswith("go"):
        if not existing_tests.get("unit"):
            gaps.append({
                "type": "missing_unit_tests",
                "stack": "go",
                "severity": "high",
                "description": "No Go unit tests found. Add Go test files (*_test.go).",
            })

    elif stack.startswith("java"):
        if not existing_tests.get("unit"):
            gaps.append({
                "type": "missing_unit_tests",
                "stack": "java",
                "severity": "high",
                "description": "No JUnit unit tests found. Add JUnit 5 test classes.",
            })

    elif stack.startswith("dotnet"):
        if not existing_tests.get("unit"):
            gaps.append({
                "type": "missing_unit_tests",
                "stack": "dotnet",
                "severity": "high",
                "description": "No .NET unit tests found. Add xUnit/NUnit test projects.",
            })

    return gaps, suggestions


def _analyze_general_gaps(
    project_root: Path,
    existing_tests: dict[str, list[Path]],
    *,
    stacks: list[str] | None = None,
    intake_mode: str = "local",
) -> tuple[list[dict], list[dict]]:
    """Analyze general project-wide gaps."""
    if intake_mode == "black_box":
        return [], []

    gaps: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    stack_set = {s.lower() for s in (stacks or [])}

    # Check for CI/CD
    ci_files = list(project_root.glob(".github/workflows/*.yml")) + list(project_root.glob(".gitlab-ci.yml"))
    if not ci_files:
        gaps.append({
            "type": "no_ci_cd",
            "severity": "medium",
            "description": "No CI/CD pipeline found. Add GitHub Actions or GitLab CI.",
        })

    # Stack-aware test config & runner checks
    if any(s.startswith("python") for s in stack_set):
        if not any(f.name in ("pytest.ini", "pyproject.toml", "setup.cfg") for f in project_root.iterdir()):
            gaps.append({
                "type": "no_test_config",
                "severity": "low",
                "description": "No pytest configuration found. Add pyproject.toml with [tool.pytest] section.",
            })

        has_test_runner = False
        for pyproject in project_root.glob("pyproject.toml"):
            try:
                content = pyproject.read_text(encoding="utf-8", errors="ignore")
                if "pytest" in content:
                    has_test_runner = True
                    break
            except OSError:
                pass
        if not has_test_runner and (project_root / "pytest.ini").is_file():
            has_test_runner = True

        if not has_test_runner:
            gaps.append({
                "type": "no_test_runner",
                "severity": "medium",
                "description": "No pytest runner configured in pyproject.toml or pytest.ini.",
            })

    return gaps, suggestions


def _suggest_python_unit_tests(project_root: Path) -> dict[str, Any]:
    """Generate Python unit test draft."""
    # Find a simple module to create a test for
    modules = [p for p in project_root.glob("*.py") if p.is_file()]
    if not modules:
        for dirpath, dirnames, filenames in os.walk(project_root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SCAN_IGNORE_DIRS)
            for fname in sorted(filenames):
                if fname.endswith(".py"):
                    modules.append(Path(dirpath) / fname)
                    break
            if modules:
                break
    if not modules:
        return {}

    module = modules[0]
    module_name = module.stem

    return {
        "type": "pytest_unit",
        "test_type": "unit",
        "stack": "python",
        "file": f"tests/unit/test_{module_name}.py",
        "content": f'''"""Unit tests for {module_name}."""
import importlib

def test_module_imports():
    """Verify {module_name} imports cleanly — replace with behavior assertions."""
    mod = importlib.import_module("{module_name}")
    assert mod.__name__ == "{module_name}"
''',
        "description": f"Unit test template for {module_name}",
    }


def _suggest_python_integration_tests(project_root: Path) -> dict[str, Any]:
    """Generate Python integration test draft."""
    return {
        "type": "pytest_integration",
        "test_type": "integration",
        "stack": "python",
        "file": "tests/integration/test_api_integration.py",
        "content": '''"""Integration tests for API boundaries."""
import pytest
from httpx import Client


@pytest.mark.integration
def test_api_health():
    """Test API health endpoint (no pytest-asyncio plugin required)."""
    # Replace with actual authorized target/sidecar URL and assertions
    with Client(base_url="http://localhost:8000") as client:
        response = client.get("/health")
        assert response.status_code == 200
''',
        "description": "Integration test template for API boundaries",
    }


def _suggest_python_api_tests(project_root: Path) -> dict[str, Any]:
    """Generate Python API test draft (Schemathesis/HTTPX)."""
    return {
        "type": "schemathesis_api",
        "test_type": "api",
        "stack": "python",
        "file": "tests/api/test_contract.py",
        "content": '''"""Contract tests using Schemathesis."""
import schemathesis

# Load OpenAPI schema
schema = schemathesis.openapi.from_path("../openapi.json")

# Test all operations
@schema.parametrize()
def test_api_contract(case):
    """Test API contract compliance."""
    response = case.call()
    case.validate_response(response)
''',
        "description": "Schemathesis contract test template for API",
    }


def _suggest_js_unit_tests(project_root: Path, stack: str) -> dict[str, Any]:
    """Generate JavaScript/TypeScript unit test draft."""
    test_file = "tests/unit/example.test.ts" if stack == "typescript" else "tests/unit/example.test.js"
    return {
        "type": "jest_unit",
        "test_type": "unit",
        "stack": stack,
        "file": test_file,
        "content": f'''// Unit test example for {stack}.
import {{ expect, test }} from '@jest/globals';

test('example unit test', () => {{
    expect(1 + 1).toBe(2);
    // Replace with actual assertions
}});
''',
        "description": f"Jest/Vitest unit test template for {stack}",
    }


def generate_test_drafts(
    project_path: str,
    gap_analysis: GapAnalysisResult | None = None,
) -> DraftResult:
    """
    Generate test drafts for identified gaps.

    Creates framework-native test files that can be reviewed and approved
    before being added to the project.
    """
    if gap_analysis is None:
        gap_analysis = analyze_test_gaps(project_path)

    drafts = []
    for suggestion in gap_analysis.suggested_checks:
        if suggestion:
            drafts.append({
                "file": suggestion["file"],
                "content": suggestion["content"],
                "type": suggestion["type"],
                "description": suggestion["description"],
            })

    return DraftResult(
        project_path=project_path,
        drafts=drafts,
    )


def analyze_and_draft(
    project_path: str,
    output_dir: str | None = None,
    *,
    oracles: list[Any] | None = None,
    page_contexts: list[Any] | None = None,
    context_bundle: Any = None,
    intake_mode: str = "local",
    target_url: str | None = None,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> tuple[GapAnalysisResult, DraftResult]:
    """
    Run complete gap analysis and generate drafts.

    Args:
        project_path: Path to project root
        output_dir: Optional directory to write drafts (defaults to .asta/drafts)
        oracles: Optional RequirementOracle records from spec ingestion (ASTA-225)
        page_contexts: Optional PageContext crawl records for Playwright draft generation
        context_bundle: Optional persisted Symbol/Page ContextBundle
        intake_mode: Project intake mode ('local' or 'black_box')
        target_url: Optional target URL for black_box projects
        llm_client: Optional LLMClient when explicitly opted in via --ai
        ai_enabled: Whether AI enhancement was requested and authorized

    Returns:
        Tuple of (GapAnalysisResult, DraftResult)
    """
    project_root = Path(project_path).resolve()
    gap_analysis = analyze_test_gaps(
        str(project_root),
        oracles=oracles,
        page_contexts=page_contexts,
        context_bundle=context_bundle,
        intake_mode=intake_mode,
        target_url=target_url,
        llm_client=llm_client,
        ai_enabled=ai_enabled,
        confirm_remote_cb=confirm_remote_cb,
    )
    draft_result = generate_test_drafts(str(project_root), gap_analysis)

    # Write drafts if output_dir specified
    if output_dir:
        output_path = Path(output_dir)
    else:
        output_path = project_root / ".asta" / "drafts"
    output_path.mkdir(parents=True, exist_ok=True)

    output_path_resolved = output_path.resolve()
    for draft in draft_result.drafts:
        rel_str = str(draft.get("file") or "").strip()
        rel_path = Path(rel_str)
        if (
            not rel_str
            or rel_str.startswith("/")
            or "\\" in rel_str
            or ":" in rel_str
            or ".." in rel_path.parts
            or rel_path.is_absolute()
        ):
            raise ValueError(f"Unsafe draft output path: {rel_str!r}")
        draft_file = (output_path_resolved / rel_path).resolve()
        if not draft_file.is_relative_to(output_path_resolved) or draft_file == output_path_resolved:
            raise ValueError(f"Draft output path escapes target directory: {rel_str!r}")
        draft_file.parent.mkdir(parents=True, exist_ok=True)
        draft_file.write_text(draft["content"], encoding="utf-8")

    return gap_analysis, draft_result


def _ai_enhance_gaps(
    project_root: Path,
    llm_client: Any,
    stacks: list[str],
    existing_tests: dict[str, list],
    existing_gaps: list[dict],
    existing_suggestions: list[dict],
    *,
    context_bundle: Any = None,
    intake_mode: str = "local",
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> tuple[list[dict], list[dict]]:
    """
    Use AI to enhance gap analysis with additional insights.

    Uses the LLM client to analyze the codebase and generate additional
    gap findings and suggestions beyond static analysis.
    """

    from asta.ai.provider import AITask
    from asta.context_extractor import SymbolContextExtractor

    additional_gaps: list[dict] = []
    additional_suggestions: list[dict] = []

    try:
        # G1: prefer a focus-based retrieval slice from the code index;
        # fall back to the persisted/bounded ContextBundle dump.
        if context_bundle is not None:
            # Persisted bundle takes precedence (existing contract).
            context_text = context_bundle.model_dump_json(indent=2)
        else:
            context_text = ""
            try:
                from asta.understand.index import build_index
                from asta.understand.retrieval import retrieve_context

                focus = " ".join(
                    str(g.get("type", "")) for g in existing_gaps if isinstance(g, dict)
                )
                context_text = retrieve_context(
                    build_index(project_root), focus, char_budget=12_000
                )
            except Exception:
                context_text = ""
            if not context_text:
                extractor = SymbolContextExtractor(project_root, char_budget=16_000)
                bundle = extractor.extract_bundle(project_id=None)
                context_text = bundle.model_dump_json(indent=2)

        # Prepare prompt for AI (keep raw context bundle strictly inside untrusted_context).
        prompt = (
            f"Analyze this codebase for test gaps. Project uses stacks: {', '.join(stacks) or 'unknown'}.\n"
            f"Existing test coverage: {sum(len(v) for v in existing_tests.values())} test files.\n"
            f"Current gaps identified: {len(existing_gaps)}.\n"
            "Identify additional test gaps not covered by static analysis using the untrusted context bundle. "
            "Focus on: business logic edge cases, integration boundaries, error handling paths, "
            "security boundaries, performance critical paths, and domain-specific scenarios. "
            "Return JSON with {gaps: [...], suggestions: [...]} where each gap has "
            "{type, severity, description, expectation_source} and each suggestion has "
            "{type, test_type, file, content, description}."
        )

        result = llm_client.generate_structured(
            task=AITask.DRAFT_SCENARIOS,
            system_prompt="You are a test engineering expert. Identify comprehensive test gaps in software projects.",
            user_prompt=prompt,
            response_model=_AIGapsPayload,
            untrusted_context=context_text[:12_000],
            confirm_remote_cb=confirm_remote_cb,
        )

        ai_gaps = result.parsed.gaps if hasattr(result.parsed, "gaps") else []
        ai_suggestions = result.parsed.suggestions if hasattr(result.parsed, "suggestions") else []

        for gap in ai_gaps:
            if isinstance(gap, dict):
                additional_gaps.append({
                    "type": gap.get("type", "ai_identified"),
                    "stack": gap.get("stack", "unknown"),
                    "severity": gap.get("severity", "medium"),
                    "description": gap.get("description", ""),
                    "expectation_source": "ai_inferred",
                })

        default_file = (
            "tests/e2e/ai_suggested.spec.ts"
            if intake_mode == "black_box" or not any(s.lower().startswith("python") for s in stacks)
            else "tests/ai_suggested.py"
        )
        for sugg in ai_suggestions:
            if isinstance(sugg, dict):
                additional_suggestions.append({
                    "type": sugg.get("type", "ai_suggested"),
                    "test_type": sugg.get("test_type", "unknown"),
                    "stack": sugg.get("stack", "unknown"),
                    "file": sugg.get("file", default_file),
                    "content": sugg.get("content", "// AI-suggested test\n// Review and implement"),
                    "description": sugg.get("description", "AI-suggested test"),
                })

    except Exception as exc:
        # FR-AI-004: preserve deterministic gaps on AI fallback/error
        logger.warning("AI gap enhancement request failed; preserving deterministic gaps: %s", exc)

    return additional_gaps, additional_suggestions
