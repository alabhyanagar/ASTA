"""Tests for M2c ASTA-222 natural-language scope normalization and confirmation gate."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from click.testing import CliRunner

from asta.ai.provider import AIConfig, LLMClient
from asta.cli import cli
from asta.scope import propose_scope_from_nl


def test_nl_scope_deterministic_phrase_matching() -> None:
    """Deterministic taxonomy rules normalize login/a11y/security requests without AI."""
    prop = propose_scope_from_nl("verify login flow e2e, wcag accessibility, and owasp security checks")
    assert prop["resolution_mode"] == "deterministic"
    assert prop["requires_confirmation"] is True
    assert "system" in prop["proposed_types"]
    assert "security" in prop["proposed_types"]


def test_nl_scope_ai_fallback_when_deterministic_empty() -> None:
    """When deterministic phrases match nothing, enabled LLMClient proposes valid taxonomy types."""
    client = LLMClient(
        AIConfig(enabled=True, provider="ollama"),
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    json={"message": {"content": '{"test_types": ["api", "integration"], "clarification_question": null}'}},
                )
            )
        ),
    )
    prop = propose_scope_from_nl("verify billing ledger edge cases before release", llm_client=client)
    assert prop["resolution_mode"] == "ai_assisted"
    assert set(prop["proposed_types"]) == {"api", "integration"}


def test_plan_cli_nl_requires_explicit_confirmation(tmp_path: Path, monkeypatch) -> None:
    """`asta plan --nl` blocks unconfirmed NL proposals and succeeds with `--confirm-scope`."""
    repo = tmp_path / "svc"
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname='svc'\nversion='0.1.0'\n", encoding="utf-8")
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert (
        runner.invoke(cli, ["project", "add", str(repo), "--confirm-ownership", "--json"]).exit_code
        == 0
    )

    blocked = runner.invoke(cli, ["plan", str(repo), "--nl", "run unit tests", "--json"])
    assert blocked.exit_code == 2
    assert json.loads(blocked.output)["error"]["code"] == "scope_confirmation_required"

    ok = runner.invoke(
        cli, ["plan", str(repo), "--nl", "run unit tests", "--confirm-scope", "--json"]
    )
    assert ok.exit_code == 0
    assert json.loads(ok.output)["data"]["scope_types"] == ["unit"]
