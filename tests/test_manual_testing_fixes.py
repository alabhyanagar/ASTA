"""Regression tests for 2026-12-24 manual-testing findings (v2.3.1)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from asta.adapters.playwright_crawler import crawl_failure_warning
from asta.adapters.pytest_adapter import PytestExecutionOutput
from asta.ai.advisor import recommend_plan_with_ai
from asta.ai.generator import _project_python_symbols, validate_draft_imports
from asta.ai.healer import HealOutcome, _classify_diagnostic_result
from asta.ai.prompts import PlanAdvisoryPayload
from asta.ai.provider import AIConfig, AITask, LLMClient
from asta.commands.baseline import _dedupe_visual_candidates
from asta.worker.runner import DraftDiagnosticResult


def _vision_model(cfg: AIConfig) -> str:
    return LLMClient(cfg)._resolve_route(AITask.EXPLORE_VISION)[1]


def test_remote_vision_never_uses_local_qwen_default() -> None:
    cfg = AIConfig(
        enabled=True,
        provider="gemini",
        model="gemini-3.5-flash",
        endpoint="https://generativelanguage.googleapis.com/v1beta",
        allow_remote=True,
    )
    assert _vision_model(cfg) == "gemini-3.5-flash"


def test_local_ollama_vision_default_preserved_and_explicit_wins() -> None:
    assert _vision_model(AIConfig(enabled=True)) == "qwen2.5vl:7b"
    cfg = AIConfig(enabled=True, provider="gemini", model="m", vision_model="v",
                   endpoint="https://example.test/v1", allow_remote=True)
    assert _vision_model(cfg) == "v"


def _diag(**kw: object) -> DraftDiagnosticResult:
    base = {
        "adapter_id": "pytest", "adapter_version": "1", "tool_name": "pytest",
        "tool_version": "1", "exit_code": 2, "duration_seconds": 0.1,
        "raw_outcome": "error", "tests_total": 1, "tests_executed": 0,
        "passed_count": 0, "failed_count": 1, "error_count": 1, "skipped_count": 0,
        "junit_valid": True, "failure_reason": "collection ImportError",
    }
    base.update(kw)
    return DraftDiagnosticResult(
        docker_ready=True, pytest_output=PytestExecutionOutput(**base)  # type: ignore[arg-type]
    )


def test_collection_error_is_test_error_not_app_bug() -> None:
    cls, _ = _classify_diagnostic_result(_diag())
    assert cls == "TEST_ERROR"
    cls2, _ = _classify_diagnostic_result(
        _diag(exit_code=1, raw_outcome="failed", error_count=0)
    )
    assert cls2 == "APP_BUG"


def test_provider_unavailable_outcome_exists() -> None:
    assert HealOutcome.PROVIDER_UNAVAILABLE.value == "provider_unavailable"


def test_baseline_dedupe_prefers_ui_candidate() -> None:
    key = {"snapshot_key": "root_x", "browser": "chromium", "viewport": "1280x720", "theme": "dark"}
    verified = [
        {**key, "artifact_id": "art_a11y", "capability": "playwright_accessibility", "test_type": "accessibility"},
        {**key, "artifact_id": "art_ui", "capability": "playwright_ui", "test_type": "ui"},
        {**key, "viewport": "390x844", "artifact_id": "art_mob", "capability": "playwright_ui", "test_type": "ui"},
    ]
    deduped, skipped = _dedupe_visual_candidates(verified)
    assert skipped == 1
    assert {d["artifact_id"] for d in deduped} == {"art_ui", "art_mob"}


def test_draft_invented_symbol_rejected(tmp_path: Path) -> None:
    pkg = tmp_path / "smoke_app"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "pricing.py").write_text(
        "def validate_discount_percent(x):\n    return x\n"
        "def calculate_discount_cents(a, b):\n    return a * b // 100\n"
    )
    symbols = _project_python_symbols(tmp_path)
    bad = "from smoke_app.pricing import validate_discount\n"
    good = "from smoke_app.pricing import validate_discount_percent\nimport pytest\n"
    assert validate_draft_imports(bad, symbols)
    assert validate_draft_imports(good, symbols) == []


def test_crawl_502_reported_as_unreachable() -> None:
    page = SimpleNamespace(status_code=502, console_errors=["Failed to load resource: 502"])
    warning = crawl_failure_warning([page])
    assert warning is not None
    assert "unreachable" in warning
    assert "--host 127.0.0.1" in warning
    ok = SimpleNamespace(status_code=200, console_errors=[])
    assert crawl_failure_warning([ok]) is None


def test_black_box_advisory_never_recommends_source_scopes() -> None:
    payload = PlanAdvisoryPayload(
        recommended_scope_types=["unit", "integration", "api"],
        rationale="x",
    )
    fake_client = SimpleNamespace(
        generate_structured=lambda **kw: SimpleNamespace(parsed=payload)
    )
    result = recommend_plan_with_ai(
        stacks=[], llm_client=fake_client, ai_enabled=True, intake_mode="black_box"
    )
    assert result is not None
    assert set(result.recommended_scope_types) <= {"ui", "accessibility", "api"}
    assert "unit" not in result.recommended_scope_types
