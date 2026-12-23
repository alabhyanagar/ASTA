"""Tests for M4c integration policy, redaction, credential resolution, and ledger."""

from __future__ import annotations

import ast
from pathlib import Path

import jsonschema
import pytest

from asta.integrations.ledger import PublishLedger
from asta.integrations.policy import (
    PublishPolicyError,
    build_http_client,
    resolve_integration_token,
    validate_api_base_url,
    validate_publish_target,
)
from asta.integrations.redaction import (
    redact_outbound_text,
    redact_pr_summary,
    sanitize_repo_rel_path,
)
from asta.schema import ASTA_TOML_SCHEMA


def test_redact_outbound_text_and_pr_summary() -> None:
    raw = (
        "Failed with Authorization: Bearer topsecret_token_999, "
        "GITHUB_TOKEN=ghp_abc1234567890, glpat-xyz987654321, "
        "lin_api_1234567890ab, and api_key=MY_KEY_12345"
    )
    clean = redact_outbound_text(raw, extra_canaries=("CANARY_XYZ",))
    assert "topsecret_token_999" not in clean
    assert "ghp_abc1234567890" not in clean
    assert "glpat-xyz987654321" not in clean
    assert "lin_api_1234567890ab" not in clean
    assert "MY_KEY_12345" not in clean
    assert "[REDACTED]" in clean

    summary = redact_pr_summary(
        {
            "project": "demo",
            "verdict": "Failures found",
            "failed_checks": [
                {
                    "check_key": "api",
                    "capability_id": "httpx",
                    "reason": "Bearer leak_abc_123 failed CANARY_XYZ",
                }
            ],
        },
        extra_canaries=("CANARY_XYZ",),
    )
    assert "leak_abc_123" not in summary["failed_checks"][0]["reason"]
    assert "CANARY_XYZ" not in summary["failed_checks"][0]["reason"]


def test_sanitize_repo_rel_path_blocks_traversal_and_absolute() -> None:
    assert sanitize_repo_rel_path("src/app.py") == "src/app.py"
    assert sanitize_repo_rel_path(r"src\sub\app.py") == "src/sub/app.py"
    assert sanitize_repo_rel_path("../secret.txt") is None
    assert sanitize_repo_rel_path("src/../../etc/passwd") is None
    assert sanitize_repo_rel_path("/etc/passwd") is None
    assert sanitize_repo_rel_path(r"C:\Windows\win.ini") is None
    assert sanitize_repo_rel_path("") is None


def test_policy_allowlist_and_https_url_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_publish_target(target="org/repo", allowlist=["org/repo"]) == "org/repo"
    assert (
        validate_publish_target(target="other/repo", allowlist=["org/repo"], allow_override=True)
        == "other/repo"
    )
    with pytest.raises(PublishPolicyError, match="allowlist"):
        validate_publish_target(target="other/repo", allowlist=["org/repo"])

    assert validate_api_base_url("https://api.github.com/") == "https://api.github.com"
    with pytest.raises(PublishPolicyError, match="https"):
        validate_api_base_url("http://api.github.com")
    with pytest.raises(PublishPolicyError, match="Blocked"):
        validate_api_base_url("https://169.254.169.254/latest")
    with pytest.raises(PublishPolicyError, match="Blocked"):
        validate_api_base_url("https://[::ffff:169.254.169.254]/latest")
    with pytest.raises(PublishPolicyError, match="Blocked"):
        validate_api_base_url("https://[fd00:ec2::254]/latest")
    with pytest.raises(PublishPolicyError, match="Blocked"):
        validate_api_base_url("https://0xa9fea9fe/latest")
    with pytest.raises(PublishPolicyError, match="credentials"):
        validate_api_base_url("https://user:pass@jira.example")
    with pytest.raises(PublishPolicyError, match="query"):
        validate_api_base_url("https://jira.example?x=1")
    with pytest.raises(PublishPolicyError, match="Invalid"):
        validate_api_base_url("javascript:alert(1)//")
    with pytest.raises(PublishPolicyError, match="Invalid"):
        validate_api_base_url("file:///etc/passwd")
    assert validate_api_base_url("http://127.0.0.1:8080", allow_loopback_http=True) == "http://127.0.0.1:8080"

    monkeypatch.setenv("ASTA_TEST_INTEG_TOK", "tok_value_123")
    assert resolve_integration_token("env:ASTA_TEST_INTEG_TOK") == "tok_value_123"
    with pytest.raises(PublishPolicyError):
        resolve_integration_token("env:ASTA_MISSING_VAR_XYZ")
    with pytest.raises(PublishPolicyError) as exc_info:
        resolve_integration_token("ghp_should_not_be_echoed_99999")
    assert "ghp_should_not_be_echoed_99999" not in str(exc_info.value)

    with build_http_client() as client:
        assert client.follow_redirects is False


def test_integrations_schema_and_zero_ai_imports(tmp_path: Path) -> None:
    doc = {
        "schema_version": 1,
        "project": {"name": "demo", "source": "."},
        "scope": {"types": ["unit"], "risk_approval": "low"},
        "execution": {"timeout_seconds": 60, "max_workers": 2},
        "integrations": {
            "allowed_repos": ["org/repo"],
            "allowed_issue_projects": ["PROJ"],
            "credential_ref": "env:GITHUB_TOKEN",
        },
    }
    jsonschema.Draft7Validator(ASTA_TOML_SCHEMA).validate(doc)

    # Ledger round-trip upsert.
    ledger = PublishLedger(tmp_path / "asta.db")
    ledger.upsert_record(
        project_id="proj_1",
        kind="issue",
        provider="github",
        target_ref="org/repo",
        fingerprint="fp1",
        remote_id="42",
        remote_url="https://github.com/org/repo/issues/42",
        remote_state="open",
        last_run_id="run_1",
    )
    rec = ledger.get_record(
        project_id="proj_1",
        kind="issue",
        provider="github",
        target_ref="org/repo",
        fingerprint="fp1",
    )
    assert rec is not None and rec.remote_id == "42"

    # Zero AI imports across asta/integrations/.
    for py_file in Path("asta/integrations").glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("asta.ai"), f"{py_file} imports {node.module}"
