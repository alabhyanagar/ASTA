"""AI-free test gap analysis and draft generation for ASTA."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asta.inspection import inspect_project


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

    urls: list[str] = []
    form_count = 0
    control_checks: list[str] = []
    for raw in page_contexts[:15]:
        data = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        url = str(data.get("url") or "").strip()
        if url:
            urls.append(url)
        forms = list(data.get("forms") or [])
        form_count += len(forms)
        for form in forms[:3]:
            for field in (form.get("fields") or [])[:5]:
                name = field.get("name")
                if name:
                    sel = f'[name="{name}"]'
                    control_checks.append(
                        f"  await expect(page.locator({_json.dumps(sel)}).first()).toBeVisible();"
                    )

    if not urls:
        urls = ["/"]
    unique_urls = list(dict.fromkeys(urls))
    control_snippet = "\n".join(control_checks[:8])
    tests_blocks = []
    for idx, page_url in enumerate(unique_urls, start=1):
        extra = f"\n{control_snippet}" if idx == 1 and control_snippet else ""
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
        "description": f"Playwright E2E draft generated from {len(unique_urls)} crawled web route(s)",
    }
    return gap, suggestion


def analyze_test_gaps(
    project_path: str,
    *,
    oracles: list[Any] | None = None,
    page_contexts: list[Any] | None = None,
) -> GapAnalysisResult:
    """
    Analyze test gaps in a project without AI.

    Uses static analysis of source code, existing tests, and framework patterns
    to identify uncovered code paths, missing test types, and weak assertions.
    """
    project_root = Path(project_path).resolve()
    inspection = inspect_project(str(project_root))

    # Extract detected stacks
    stacks = []
    for fact in inspection.facts:
        if fact.category == "stack":
            stacks.append(fact.name)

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

    # Add general gaps
    general_gaps, general_suggestions = _analyze_general_gaps(project_root, existing_tests)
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
        gaps.append(
            {
                "type": "requirement_oracle",
                "oracle_id": orc_id,
                "severity": "medium",
                "description": f"Requirement oracle '{title}' ({len(criteria)} criteria) needs verification test coverage.",
                "expectation_source": "user_criteria",
            }
        )
        safe_slug = "".join(ch if ch.isalnum() else "_" for ch in orc_id.lower()).strip("_") or "oracle"
        criteria_comments = "\n".join(f"# AC: {c}" for c in criteria) or "# AC: Verify requirement behavior"
        suggested_checks.append(
            {
                "type": "requirement_oracle",
                "test_type": "acceptance",
                "file": f"tests/requirements/test_{safe_slug}.py",
                "content": (
                    f'"""Requirement oracle verification stub for {title}."""\n'
                    f"# Expectation source: user_criteria (oracle_id={orc_id})\n"
                    f"{criteria_comments}\n"
                    "import pytest\n\n\n"
                    f"@pytest.mark.acceptance\n"
                    f"def test_{safe_slug}() -> None:\n"
                    f'    pytest.skip("Review and implement oracle checks for {title}")\n'
                ),
                "description": f"Requirement oracle test draft for '{title}'",
            }
        )

    if page_contexts:
        bb_gap, bb_suggestion = _suggest_crawl_playwright_draft(page_contexts)
        gaps.append(bb_gap)
        suggested_checks.append(bb_suggestion)

    return GapAnalysisResult(
        project_path=str(project_root),
        stacks=stacks,
        existing_coverage=existing_coverage,
        gaps=gaps,
        suggested_checks=suggested_checks,
    )


def _scan_existing_tests(project_root: Path) -> dict[str, list[Path]]:
    """Scan for existing test files by type."""
    test_patterns = {
        "unit": ["test_*.py", "*_test.py", "tests/unit/**/*.py"],
        "integration": ["tests/integration/**/*.py", "tests/*integration*.py"],
        "regression": ["tests/regression/**/*.py", "tests/*regression*.py"],
        "system": ["tests/system/**/*.py", "tests/*system*.py", "tests/e2e/**/*.py"],
        "api": ["tests/api/**/*.py", "tests/*api*.py"],
        "ui": ["tests/ui/**/*.py", "tests/*ui*.py", "tests/*playwright*.py"],
    }

    results = {}
    for test_type, patterns in test_patterns.items():
        files = []
        for pattern in patterns:
            files.extend(project_root.glob(pattern))
        # Filter out __pycache__ and other noise
        files = [f for f in files if "__pycache__" not in f.parts and f.is_file()]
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
            # Check if this is a web API project
            if any(f.name in ("fastapi", "django", "flask") for f in project_root.rglob("*.py")):
                gaps.append({
                    "type": "missing_api_tests",
                    "stack": "python",
                    "severity": "medium",
                    "description": "Web API detected but no API tests found. Add HTTPX/Schemathesis tests.",
                })
                suggestions.append(_suggest_python_api_tests(project_root))

        # Check for mutation testing
        if not any(f.name == "mutmut" for f in project_root.rglob("pyproject.toml")):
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
    existing_tests: dict[str, list[Path]]
) -> tuple[list[dict], list[dict]]:
    """Analyze general project-wide gaps."""
    gaps = []
    suggestions = []

    # Check for CI/CD
    ci_files = list(project_root.glob(".github/workflows/*.yml")) + list(project_root.glob(".gitlab-ci.yml"))
    if not ci_files:
        gaps.append({
            "type": "no_ci_cd",
            "severity": "medium",
            "description": "No CI/CD pipeline found. Add GitHub Actions or GitLab CI.",
        })

    # Check for test configuration
    if not any(f.name in ("pytest.ini", "pyproject.toml", "setup.cfg") for f in project_root.iterdir()):
        gaps.append({
            "type": "no_test_config",
            "severity": "low",
            "description": "No pytest configuration found. Add pyproject.toml with [tool.pytest] section.",
        })

    # Check for dependency on test runners
    has_test_runner = False
    for pyproject in project_root.glob("pyproject.toml"):
        try:
            content = pyproject.read_text()
            if "pytest" in content or "jest" in content or "vitest" in content:
                has_test_runner = True
                break
        except (OSError, UnicodeDecodeError):
            pass

    if not has_test_runner:
        gaps.append({
            "type": "no_test_runner",
            "severity": "medium",
            "description": "No test runner configured in pyproject.toml. Add pytest/jest/vitest as dev dependency.",
        })

    return gaps, suggestions


def _suggest_python_unit_tests(project_root: Path) -> dict[str, Any]:
    """Generate Python unit test draft."""
    # Find a simple module to create a test for
    modules = list(project_root.glob("*.py"))
    if not modules:
        modules = list(project_root.rglob("*.py"))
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
import pytest
from {module_name} import *

def test_example():
    """Example unit test - replace with actual tests."""
    assert True  # Replace with actual assertions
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
from httpx import AsyncClient

@pytest.mark.integration
async def test_api_health():
    """Test API health endpoint."""
    # Replace with actual integration test
    async with AsyncClient(base_url="http://localhost:8000") as client:
        response = await client.get("/health")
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
from hypothesis import given

# Load OpenAPI schema
schema = schemathesis.from_path("../openapi.json")

# Test all operations
@schema.parametrize()
@given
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
        "content": f'''"""Unit test example for {stack}."""
import {{ expect, test }} from '@jest/globals';

test('example unit test', () => {{
    expect(true).toBe(true);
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
) -> tuple[GapAnalysisResult, DraftResult]:
    """
    Run complete gap analysis and generate drafts.

    Args:
        project_path: Path to project root
        output_dir: Optional directory to write drafts (defaults to .asta/drafts)
        oracles: Optional RequirementOracle records from spec ingestion (ASTA-225)
        page_contexts: Optional PageContext crawl records for Playwright draft generation

    Returns:
        Tuple of (GapAnalysisResult, DraftResult)
    """
    project_root = Path(project_path).resolve()
    gap_analysis = analyze_test_gaps(
        str(project_root), oracles=oracles, page_contexts=page_contexts
    )
    draft_result = generate_test_drafts(str(project_root), gap_analysis)

    # Write drafts if output_dir specified
    if output_dir:
        output_path = Path(output_dir)
    else:
        output_path = project_root / ".asta" / "drafts"
    output_path.mkdir(parents=True, exist_ok=True)

    for draft in draft_result.drafts:
        draft_file = output_path / draft["file"]
        draft_file.parent.mkdir(parents=True, exist_ok=True)
        draft_file.write_text(draft["content"], encoding="utf-8")

    return gap_analysis, draft_result
