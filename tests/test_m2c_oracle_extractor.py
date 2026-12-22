"""Tests for M2c ASTA-225 RequirementOracle extraction & --spec CLI integration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.evaluator import ExpectationSource
from asta.oracle_extractor import extract_oracles_from_file


def test_markdown_and_jira_json_oracle_extraction(tmp_path: Path) -> None:
    """PRD Markdown and Jira JSON exports parse into RequirementOracles with user_criteria source."""
    prd = tmp_path / "prd.md"
    prd.write_text(
        """
## FR-AUTH-1: User Login
Users must authenticate using valid credentials.
- Given valid email and password, return HTTP 200 and session cookie
- [ ] Reject locked account with HTTP 403

## FR-AUTH-2: Password Reset
Send tokenized reset link with API token=sk-abcd1234.
""",
        encoding="utf-8",
    )
    bundle = extract_oracles_from_file(prd)
    assert len(bundle.oracles) == 2
    first = bundle.oracles[0]
    assert first.expectation_source == ExpectationSource.USER_CRITERIA.value
    assert "FR-AUTH-1" in first.tags
    assert len(first.acceptance_criteria) == 2
    assert "sk-abcd1234" not in bundle.model_dump_json()

    jira = tmp_path / "jira.json"
    jira.write_text(
        json.dumps(
            {
                "issues": [
                    {
                        "key": "PAY-42",
                        "fields": {
                            "summary": "Refund endpoint rejects negative amounts",
                            "description": "Reject negative refund requests with 400.",
                            "priority": {"name": "High"},
                            "labels": ["payments", "api"],
                            "acceptance_criteria": ["POST /refunds returns 400 on amount <= 0"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    j_bundle = extract_oracles_from_file(jira)
    assert len(j_bundle.oracles) == 1
    assert j_bundle.oracles[0].priority == "high"
    assert "PAY-42" in j_bundle.oracles[0].tags


def test_inspect_and_draft_cli_with_spec_option(tmp_path: Path, monkeypatch) -> None:
    """`asta inspect --spec` and `asta draft --spec` extract and generate requirement drafts."""
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8")
    (repo / "app.py").write_text("def ok() -> bool:\n    return True\n", encoding="utf-8")
    spec = tmp_path / "story.md"
    spec.write_text("## US-10: Health check\n- GET /health returns 200 ok\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"]
    ).exit_code == 0

    insp = runner.invoke(cli, ["inspect", str(repo), "--spec", str(spec), "--json"])
    assert insp.exit_code == 0
    insp_data = json.loads(insp.output)["data"]
    assert len(insp_data["oracles"]["oracles"]) == 1

    draft_res = runner.invoke(cli, ["draft", str(repo), "--spec", str(spec), "--json"])
    assert draft_res.exit_code == 0
    draft_data = json.loads(draft_res.output)["data"]
    assert draft_data["oracles_count"] == 1
    assert any(d["type"] == "requirement_oracle" for d in draft_data["drafts"]["drafts"])


def test_spec_rejects_oversized_or_missing_files(tmp_path: Path) -> None:
    """Spec extractor fails safely on missing or oversized inputs."""
    with pytest.raises(ValueError, match="does not exist"):
        extract_oracles_from_file(tmp_path / "missing.md")
    big = tmp_path / "big.md"
    big.write_bytes(b"a" * (2 * 1024 * 1024 + 5))
    with pytest.raises(ValueError, match="exceeds"):
        extract_oracles_from_file(big)


def test_ac_lines_stay_attached_and_empty_headings_skipped(tmp_path: Path) -> None:
    """AC-* lines inside FR/US blocks attach to current_ac, and empty headings emit no oracles."""
    prd = tmp_path / "spec.md"
    prd.write_text(
        """
# Product Specification

## Empty Overview Section

## FR-1: User Dashboard
Main dashboard page displays account summary.
AC-1: Greeting displays logged-in username
### AC-2: Balance card renders INR currency
- AC-3: Recent transactions table loads

FR-2: Audit Export
AC-1: CSV export downloads valid UTF-8 rows
""",
        encoding="utf-8",
    )
    bundle = extract_oracles_from_file(prd)
    assert len(bundle.oracles) == 2
    assert bundle.oracles[0].title.startswith("FR-1:")
    assert len(bundle.oracles[0].acceptance_criteria) == 3
    assert any("AC-1:" in ac for ac in bundle.oracles[0].acceptance_criteria)
    assert any("AC-2:" in ac for ac in bundle.oracles[0].acceptance_criteria)
    assert bundle.oracles[1].title.startswith("FR-2:")
    assert len(bundle.oracles[1].acceptance_criteria) == 1
    assert all("Empty Overview Section" not in orc.title for orc in bundle.oracles)


def test_inspect_and_draft_ai_opt_in_wires_llm_client(tmp_path: Path, monkeypatch) -> None:
    """`--ai` uses LLMClient only when [ai].enabled=true and passes it through analyze_and_draft."""
    from types import SimpleNamespace

    repo = tmp_path / "ai_repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[project]\nname="aidemo"\nversion="0.1.0"\ndependencies=["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    (repo / "asta.toml").write_text(
        'schema_version = 1\n'
        '[project]\nname = "aidemo"\nsource = "."\n'
        '[scope]\ntypes = ["unit"]\nrisk_approval = "low"\n'
        '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
        '[ai]\nenabled = true\nprovider = "ollama"\nmodel = "llama3.1"\n',
        encoding="utf-8",
    )
    spec = tmp_path / "reqs.md"
    spec.write_text("## US-1: Health\n- GET /ping returns pong\n", encoding="utf-8")

    monkeypatch.setenv("DUMMY_KEY", "sk-dummy-1234567890")
    monkeypatch.chdir(tmp_path)

    class _FakeLLM:
        def __init__(self, **_kw):
            self.calls = 0

        def generate_structured(self, *, task, response_model, **_kw):
            self.calls += 1
            if task.value == "oracle_extract":
                return SimpleNamespace(
                    parsed=response_model(
                        requirements=[
                            {
                                "id": "US-1",
                                "title": "Normalized Health",
                                "description": "Health endpoint",
                                "acceptance_criteria": ["GET /ping -> 200"],
                                "priority": "high",
                            }
                        ]
                    )
                )
            return SimpleNamespace(
                parsed=response_model(
                    gaps=[{"type": "ai_edge", "severity": "medium", "description": "Check empty query"}],
                    suggestions=[
                        {
                            "type": "pytest_unit",
                            "test_type": "unit",
                            "file": "tests/test_ai_edge.py",
                            "content": "from app import ping\n\ndef test_edge():\n    assert ping() == 'pong'\n",
                            "description": "AI edge test",
                        }
                    ],
                )
            )

    monkeypatch.setattr("asta.ai.provider.LLMClient", _FakeLLM)

    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"]
        ).exit_code
        == 0
    )

    insp = runner.invoke(cli, ["inspect", str(repo), "--spec", str(spec), "--ai", "--json"])
    assert insp.exit_code == 0, insp.output
    insp_oracles = json.loads(insp.output)["data"]["oracles"]["oracles"]
    assert insp_oracles[0]["extraction_mode"] == "ai_normalized"

    dft = runner.invoke(cli, ["draft", str(repo), "--ai", "--json"])
    assert dft.exit_code == 0, dft.output
    dft_data = json.loads(dft.output)["data"]
    assert any(g.get("expectation_source") == "ai_inferred" for g in dft_data["gap_analysis"]["gaps"])
    assert any(d["file"] == "tests/test_ai_edge.py" for d in dft_data["drafts"]["drafts"])
