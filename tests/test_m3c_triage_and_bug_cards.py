"""Tests for M3c root-cause triage, bug cards, and evidence-cited AI explanations (v1.7.0)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner
from jsonschema import Draft202012Validator, FormatChecker

from asta.ai.prompts import TriageClusterExplanationItem, TriageExplanationPayload
from asta.ai.triage import (
    BugCard,
    TriageReport,
    build_triage_report,
    explain_triage_with_ai,
    render_bug_card_markdown,
    render_bug_cards_index_markdown,
)
from asta.cli import cli
from asta.mcp_server import create_mcp_server
from asta.models import Project
from asta.persistence import PersistenceManager
from asta.reporting import REPORT_JSON_SCHEMA, ReportComposer


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_multi_layer_summary(workspace: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    pm = PersistenceManager(workspace)
    run_id = "run_m3c_001"
    a_int = pm.artifact_manager.store_run_artifact(
        run_id, "stderr", b"psycopg2.OperationalError: postgres connection refused", redaction_state="checked_clean"
    )
    a_api = pm.artifact_manager.store_run_artifact(
        run_id, "http_trace", b"503 Service Unavailable postgres unreachable", redaction_state="checked_clean"
    )
    a_ui = pm.artifact_manager.store_run_artifact(
        run_id, "screenshot", b"png-bytes-fake", redaction_state="checked_clean"
    )
    a_flake = pm.artifact_manager.store_run_artifact(
        run_id, "playwright_trace", b"zip-bytes-fake", redaction_state="checked_clean"
    )
    a_app = pm.artifact_manager.store_run_artifact(
        run_id, "junit_xml", b"<testsuite/>", redaction_state="checked_clean"
    )

    project = {
        "id": "proj_m3c",
        "name": "orders-app",
        "source_path": str(workspace / "src_orders"),
        "detected_type": "web",
        "language": "python",
    }
    summary: dict[str, Any] = {
        "run_id": run_id,
        "run_name": "triage-run",
        "project_id": "proj_m3c",
        "project_name": "orders-app",
        "status": "completed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "plan_revision": 1,
        "content_hash": "a" * 64,
        "binding_id": "bind_m3c",
        "scope_types": ["unit", "integration", "api", "ui", "security", "accessibility"],
        "allowed_targets": ["http://127.0.0.1:8000"],
        "checks_total": 6,
        "passed_count": 0,
        "failed_count": 4,
        "flaky_count": 1,
        "blocked_count": 1,
        "checks": [
            {
                "check_id": "chk_int",
                "check_key": "pytest_integration",
                "capability_id": "pytest_integration",
                "test_type": "integration",
                "status": "Failed",
                "reason": "postgres connection refused at 127.0.0.1:5432",
                "expectation_source": "existing_test",
                "attempts": [
                    {
                        "attempt_id": "att_int_1",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 1.2,
                        "artifacts": {"stderr": a_int},
                    }
                ],
                "findings": [
                    {
                        "title": "Integration DB connection failed",
                        "kind": "test_failure",
                        "severity": "high",
                        "status": "Failed",
                        "expected": "Query succeeds",
                        "actual": "psycopg2.OperationalError: postgres connection refused",
                        "reproduction_command": "pytest tests/integration/test_db.py",
                    }
                ],
            },
            {
                "check_id": "chk_api",
                "check_key": "httpx_api_assert",
                "capability_id": "httpx_api_assert",
                "test_type": "api",
                "status": "Failed",
                "reason": "HTTP 503 postgres unreachable",
                "expectation_source": "user_criteria",
                "attempts": [
                    {
                        "attempt_id": "att_api_1",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 0.4,
                        "artifacts": {"http_trace": a_api},
                    }
                ],
                "findings": [
                    {
                        "title": "GET /orders returned 503",
                        "kind": "test_failure",
                        "severity": "critical",
                        "status": "Failed",
                        "expected": "HTTP 200",
                        "actual": "503 postgres sidecar unreachable",
                        "reproduction_command": "asta rerun --run-id run_m3c_001",
                    }
                ],
            },
            {
                "check_id": "chk_ui",
                "check_key": "playwright_ui",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Blocked",
                "reason": "postgres sidecar readiness failed",
                "expectation_source": "existing_test",
                "attempts": [
                    {
                        "attempt_id": "att_ui_1",
                        "attempt_number": 1,
                        "status": "Blocked",
                        "exit_code": 2,
                        "duration_seconds": 0.1,
                        "artifacts": {"screenshot": a_ui},
                    }
                ],
            },
            {
                "check_id": "chk_flake",
                "check_key": "playwright_checkout",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Flaky",
                "reason": "strict mode violation waiting for selector button.pay",
                "expectation_source": "existing_test",
                "attempts": [
                    {
                        "attempt_id": "att_flk_1",
                        "attempt_number": 1,
                        "status": "Flaky",
                        "exit_code": 0,
                        "duration_seconds": 2.0,
                        "artifacts": {"playwright_trace": a_flake},
                    }
                ],
                "findings": [
                    {
                        "title": "Checkout button locator flaky",
                        "kind": "flaky_result",
                        "severity": "medium",
                        "status": "Flaky",
                        "expected": "Single pay button clickable",
                        "actual": "strict mode violation waiting for selector button.pay",
                        "file_path": "tests/e2e/checkout.spec.ts",
                        "line": 18,
                    }
                ],
            },
            {
                "check_id": "chk_unit",
                "check_key": "pytest_unit",
                "capability_id": "pytest_unit",
                "test_type": "unit",
                "status": "Failed",
                "reason": "AssertionError: total 11 != 10",
                "expectation_source": "existing_test",
                "attempts": [
                    {
                        "attempt_id": "att_unit_1",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 0.3,
                        "artifacts": {"junit_xml": a_app},
                    }
                ],
                "findings": [
                    {
                        "title": "test_discount_total",
                        "kind": "test_failure",
                        "severity": "high",
                        "status": "Failed",
                        "expected": "10",
                        "actual": "AssertionError: total 11 != 10",
                        "file_path": "tests/test_pricing.py",
                        "line": 42,
                        "reproduction_command": "pytest tests/test_pricing.py::test_discount_total",
                    }
                ],
            },
            {
                "check_id": "chk_sec",
                "check_key": "security_sast",
                "capability_id": "security_sast",
                "test_type": "security",
                "status": "Failed",
                "reason": "Semgrep found 1 high finding",
                "expectation_source": "defined_universal_check",
                "attempts": [],
                "findings": [
                    {
                        "title": "Use of eval()",
                        "kind": "security_finding",
                        "severity": "high",
                        "status": "Failed",
                        "rule_id": "python.lang.security.audit.eval-detected",
                        "file_path": "app/calc.py",
                        "line": 9,
                        "expected": "No dynamic eval()",
                        "actual": "eval(user_expr) detected",
                    }
                ],
            },
        ],
    }
    return summary, project


def test_cross_layer_sidecar_crash_clusters_preserve_all_evidence(tmp_path: Path) -> None:
    summary, project = _make_multi_layer_summary(tmp_path)
    composer = ReportComposer(tmp_path)
    pm = PersistenceManager(tmp_path)
    report = composer.build_report(summary, project, artifact_manager=pm.artifact_manager)

    triage = build_triage_report(report)
    sidecar_clusters = [c for c in triage.clusters if c.category == "shared_sidecar_crash"]
    assert len(sidecar_clusters) == 1
    sc = sidecar_clusters[0]
    assert sc.is_shared_infrastructure is True
    assert set(sc.check_ids) == {"chk_int", "chk_api", "chk_ui"}
    assert set(sc.domains) == {"integration", "api", "ui"}
    assert len(sc.finding_indices) == 2
    assert len(sc.evidence_refs) == 3
    assert all(ref.verified and ref.content_hash for ref in sc.evidence_refs)
    assert sc.severity == "critical"
    assert triage.deduplicated_count >= 2

    # Missing/corrupt evidence marks BugCard.evidence_integrity_ok=False
    tampered_report = json.loads(json.dumps(report))
    tampered_report["evidence"][0]["integrity"] = "corrupt"
    tampered_triage = build_triage_report(tampered_report)
    assert any(not card.evidence_integrity_ok for card in tampered_triage.bug_cards)

    # Ensure deterministic IDs across repeated calls
    triage_repeat = build_triage_report(report)
    assert triage_repeat.model_dump() == triage.model_dump()


def test_triage_separates_distinct_failure_categories(tmp_path: Path) -> None:
    report = {
        "run_id": "run_cats",
        "evidence": [
            {"artifact_id": "art_1", "content_hash": _sha("1"), "artifact_type": "stderr"},
        ],
        "checks": [
            {
                "check_id": "c_net",
                "check_key": "httpx_api_assert",
                "capability_id": "httpx_api_assert",
                "test_type": "api",
                "status": "Blocked",
                "reason": "egress proxy denied host example.org",
                "attempts": [],
            },
            {
                "check_id": "c_a11y",
                "check_key": "playwright_accessibility",
                "capability_id": "playwright_accessibility",
                "test_type": "accessibility",
                "status": "Failed",
                "reason": "image-alt violation",
                "attempts": [],
            },
            {
                "check_id": "c_contract",
                "check_key": "schemathesis_api",
                "capability_id": "schemathesis_api",
                "test_type": "api",
                "status": "Failed",
                "reason": "OpenAPI schema violation HTTP 500",
                "attempts": [],
            },
        ],
        "findings": [
            {
                "check_id": "c_sec",
                "kind": "security_finding",
                "title": "CVE-2026-0001",
                "severity": "high",
                "status": "Failed",
                "advisory_id": "GHSA-xxxx-yyyy",
                "package_name": "requests",
                "actual": "vulnerable version",
                "evidence": [{"artifact_id": "art_1", "content_hash": _sha("1")}],
            },
        ],
    }
    triage = build_triage_report(report)
    cats = {c.category for c in triage.clusters}
    assert {"network_egress_block", "a11y_defect", "api_contract_defect", "security_finding"} <= cats
    sec_card = next(b for b in triage.bug_cards if b.category == "security_finding")
    assert sec_card.advisory_id == "GHSA-xxxx-yyyy"
    assert sec_card.package_name == "requests"
    assert sec_card.evidence_integrity_ok is True


def test_explain_triage_with_ai_accepts_verified_and_rejects_hallucinated_citations(
    tmp_path: Path,
) -> None:
    summary, project = _make_multi_layer_summary(tmp_path)
    pm = PersistenceManager(tmp_path)
    report = ReportComposer(tmp_path).build_report(
        summary, project, artifact_manager=pm.artifact_manager
    )
    triage = build_triage_report(report)
    assert len(triage.clusters) >= 3

    good_cluster = next(c for c in triage.clusters if c.category == "shared_sidecar_crash")
    bad_cluster = next(c for c in triage.clusters if c.category == "app_bug")
    empty_cluster = next(c for c in triage.clusters if c.category == "selector_flake")
    good_art_id = good_cluster.evidence_refs[0].artifact_id

    class _FakeLLM:
        def generate_structured(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                model="mock-triage-v1",
                parsed=TriageExplanationPayload(
                    cluster_explanations=[
                        TriageClusterExplanationItem(
                            cluster_id=good_cluster.cluster_id,
                            summary="Postgres outage cascaded across integration, API, and UI checks.",
                            likely_root_cause="Postgres sidecar failed readiness or stopped accepting connections.",
                            recommended_fix_hint="Inspect postgres container logs and readiness healthcheck.",
                            confidence=0.91,
                            cited_evidence_ids=[good_art_id, "chk_api"],
                        ),
                        TriageClusterExplanationItem(
                            cluster_id=bad_cluster.cluster_id,
                            summary="Hallucinated claim citing missing evidence.",
                            likely_root_cause="Nonexistent trace.",
                            confidence=0.7,
                            cited_evidence_ids=["art_does_not_exist"],
                        ),
                        TriageClusterExplanationItem(
                            cluster_id=empty_cluster.cluster_id,
                            summary="Uncited explanation must be omitted.",
                            likely_root_cause="Unknown.",
                            confidence=0.4,
                            cited_evidence_ids=[],
                        ),
                        TriageClusterExplanationItem(
                            cluster_id="rc_nonexistent",
                            summary="Unknown cluster.",
                            likely_root_cause="Unknown.",
                            confidence=0.5,
                            cited_evidence_ids=[good_art_id],
                        ),
                    ]
                ),
            )

    explained = explain_triage_with_ai(
        triage, report, llm_client=_FakeLLM(), ai_enabled=True
    )
    assert explained.rejected_ai_explanations == 3
    good_card = next(b for b in explained.bug_cards if b.cluster_id == good_cluster.cluster_id)
    bad_card = next(b for b in explained.bug_cards if b.cluster_id == bad_cluster.cluster_id)
    empty_card = next(b for b in explained.bug_cards if b.cluster_id == empty_cluster.cluster_id)

    assert good_card.ai_explanation is not None
    assert good_card.ai_explanation.inferred is True
    assert good_card.ai_explanation.advisory_only is True
    assert good_card.ai_explanation.confidence == 0.91
    assert good_card.ai_explanation.cited_evidence_ids == [good_art_id, "chk_api"]
    assert bad_card.ai_explanation is None
    assert empty_card.ai_explanation is None

    md = render_bug_card_markdown(good_card)
    assert "Inferred — Non-Authoritative" in md
    assert good_art_id in md
    assert "Bug Cards & Root-Cause Triage" in render_bug_cards_index_markdown(explained)


def test_report_json_schema_markdown_html_sarif_and_replay_invariants(tmp_path: Path) -> None:
    summary, project = _make_multi_layer_summary(tmp_path)
    composer = ReportComposer(tmp_path)

    gen_all_1 = composer.generate(summary, project, report_format="all", replay=True)
    gen_all_2 = composer.generate(summary, project, report_format="all", replay=True)
    snap_1 = {item.path.name: (item.path.read_bytes(), item.sha256) for item in gen_all_1}
    snap_2 = {item.path.name: (item.path.read_bytes(), item.sha256) for item in gen_all_2}
    assert snap_1 == snap_2

    report_json = json.loads(snap_1["report.json"][0].decode("utf-8"))
    assert (
        list(
            Draft202012Validator(REPORT_JSON_SCHEMA, format_checker=FormatChecker()).iter_errors(
                report_json
            )
        )
        == []
    )
    assert report_json["triage"]["cluster_count"] >= 4
    assert len(report_json["bug_cards"]) == report_json["triage"]["cluster_count"]
    assert all(c["ai_explanation"] is None for c in report_json["bug_cards"])

    consolidated_md = snap_1["report_consolidated.md"][0].decode("utf-8")
    assert "## Root-Cause Triage & Bug Cards" in consolidated_md
    assert "shared_sidecar_crash" in consolidated_md

    html_out = snap_1["report.html"][0].decode("utf-8")
    assert "Root-Cause Triage &amp; Bug Cards" in html_out

    sarif_out = json.loads(snap_1["report.sarif"][0].decode("utf-8"))
    assert any("astaClusterId" in r.get("properties", {}) for r in sarif_out["runs"][0]["results"])

    # Standalone bug-cards format writes index, JSON bundle, and one Markdown file per bug card.
    gen_cards = composer.generate(summary, project, report_format="bug-cards", replay=True)
    card_names = {item.path.name for item in gen_cards}
    assert "bug_cards.json" in card_names
    assert "bug_cards.md" in card_names
    for bc in report_json["bug_cards"]:
        assert f"bug_card_{bc['bug_id']}.md" in card_names


def test_cli_status_and_mcp_triage_parity(tmp_path: Path, monkeypatch: Any) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = tmp_path / "src_orders"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname="orders"\nversion="0.1.0"\n', encoding="utf-8")

    monkeypatch.chdir(ws)
    proj = Project.create(str(repo), ws, scope_types=["unit", "integration", "api"], name="orders-app")
    proj.ownership_confirmed = True
    proj.save(ws)

    summary, _ = _make_multi_layer_summary(ws)
    summary["project_id"] = proj.id
    summary["project_name"] = proj.name
    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(json.dumps(summary), encoding="utf-8")

    runner = CliRunner()
    rep_res = runner.invoke(
        cli,
        ["report", str(repo), "--run-id", "run_m3c_001", "--format", "bug-cards", "--no-ai", "--json"],
    )
    assert rep_res.exit_code == 0, rep_res.output
    rep_json = json.loads(rep_res.output)
    assert rep_json["data"]["triage"]["cluster_count"] >= 4
    assert len(rep_json["data"]["bug_cards"]) == rep_json["data"]["triage"]["cluster_count"]
    out_names = {Path(item["path"]).name for item in rep_json["data"]["generated_reports"]}
    assert {"bug_cards.json", "bug_cards.md"} <= out_names

    st_res = runner.invoke(cli, ["status", str(repo), "--run-id", "run_m3c_001", "--json"])
    assert st_res.exit_code == 0, st_res.output
    st_json = json.loads(st_res.output)
    assert st_json["data"]["triage"]["cluster_count"] == rep_json["data"]["triage"]["cluster_count"]

    mcp = create_mcp_server(ws)
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", {})
    mcp_rep = tools["asta_report"].fn(
        path_or_url=str(repo),
        run_id="run_m3c_001",
        report_format="bug-cards",
        no_ai=True,
    )
    assert mcp_rep["ok"] is True, mcp_rep
    assert mcp_rep["triage"]["cluster_count"] == rep_json["data"]["triage"]["cluster_count"]
    assert len(mcp_rep["bug_cards"]) == len(rep_json["data"]["bug_cards"])


def test_wave2_redaction_before_triage_xss_ai_triage_lock_and_ai_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave 2: redact before triage, ai_triage merge lock, XSS/Markdown escaping, SecretRedactor, ai setup."""
    from asta.ai.triage import _index_verified_evidence
    from asta.audit import SecretRedactor

    summary, project = _make_multi_layer_summary(tmp_path)
    canary = "MixedCase_Canary_Token_AbC123"
    summary["checks"].append(
        {
            "check_id": "chk_secret",
            "check_key": "pytest:secret",
            "capability_id": "pytest_unit",
            "test_type": "unit",
            "domain": "unit",
            "status": "Failed",
            "reason": f"AssertionError leaking {canary}\u2028ls",
            "attempts": [],
            "findings": [
                {
                    "title": "Nested check issue",
                    "kind": "security_finding",
                    "severity": "high",
                    "status": "Failed",
                    "rule_id": "NESTED-001",
                    "file_path": "src/a.py",
                    "line": 12,
                }
            ],
        }
    )

    composer = ReportComposer(tmp_path)
    rep = composer.build_report(summary, project, extra_canaries=(canary,))
    assert canary not in json.dumps(rep.get("triage") or {})
    assert canary not in json.dumps(rep.get("bug_cards") or [])
    assert any(f.get("rule_id") == "NESTED-001" for f in rep.get("findings") or [])

    # Forged ai_triage cannot overwrite deterministic fields; invalid payload records integrity_issue
    forged = json.loads(json.dumps(rep["triage"]))
    forged["bug_cards"] = json.loads(json.dumps(rep["bug_cards"]))
    forged["clusters"][0]["severity"] = "low"
    forged["clusters"][0]["category"] = "selector_flake"
    forged["bug_cards"][0]["severity"] = "low"
    forged["bug_cards"][0]["evidence_integrity_ok"] = True
    rep_forged = composer.build_report(summary, project, extra_canaries=(canary,), ai_triage=forged)
    assert rep_forged["triage"]["clusters"][0]["severity"] == rep["triage"]["clusters"][0]["severity"]
    assert rep_forged["triage"]["clusters"][0]["category"] == rep["triage"]["clusters"][0]["category"]

    rep_invalid = composer.build_report(
        summary, project, extra_canaries=(canary,), ai_triage={"not": "valid"}
    )
    assert any("Invalid AI triage payload" in s for s in rep_invalid["integrity_issues"])

    # HTML escapeHtml escapes quotes; BugCard Markdown escapes HTML, pipes, and newlines
    html_out = ReportComposer.render_html(rep)
    assert ".replace(/\"/g, '&quot;')" in html_out
    assert ".replace(/'/g, '&#39;')" in html_out
    assert "\u2028" not in html_out
    assert "\\u2028" in html_out

    xss_card = BugCard(
        bug_id="bug_xss",
        cluster_id="rc_xss",
        category="app_bug",
        severity="high",
        status="Failed",
        title="<script>alert(1)</script>|line2\nline3",
        affected_checks=["chk_1"],
        affected_domains=["unit"],
        expected="ok",
        actual="<img src=x onerror=alert(1)>\nboom",
        reproduction_steps=["Run | step\nnow"],
    )
    card_md = render_bug_card_markdown(xss_card)
    assert "<script>" not in card_md and "&lt;script&gt;" in card_md
    assert "<img" not in card_md and "&lt;img" in card_md
    idx_md = render_bug_cards_index_markdown(
        TriageReport(
            run_id="r1",
            total_findings=1,
            total_non_passing_checks=1,
            cluster_count=1,
            deduplicated_count=0,
            clusters=[],
            bug_cards=[xss_card],
        )
    )
    assert "<script>" not in idx_md and "\\|" in idx_md

    # _index_verified_evidence fails closed on unlisted IDs and corrupt integrity
    ev_idx = _index_verified_evidence(
        {
            "evidence": [
                {"artifact_id": "a_ok", "content_hash": "h1", "integrity": "verified"},
                {"artifact_id": "a_unlisted", "content_hash": "h2", "integrity": "verified"},
                {"artifact_id": "a_corrupt", "content_hash": "h3", "integrity": "corrupt"},
            ]
        },
        verified_evidence_hashes={"a_ok": "h1", "a_corrupt": "h3"},
    )
    assert ev_idx["a_ok"]["verified"] is True
    assert ev_idx["a_unlisted"]["verified"] is False
    assert ev_idx["a_corrupt"]["verified"] is False

    # SecretRedactor.redact_json_text catches AKIA, AIza, mid-string sk-..., and PEM keys
    raw_json = json.dumps(
        {
            "aws": "prefix AKIAIOSFODNN7EXAMPLE suffix",
            "gcp": "AIzaSyD1234567890abcdef",
            "oai": "https://api.example.com?key=sk-proj-abcdef123456",
            "pem": "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
        }
    )
    red_json, red_paths = SecretRedactor.redact_json_text(raw_json)
    parsed_red = json.loads(red_json)
    assert "AKIAIOSFODNN7EXAMPLE" not in red_json
    assert "AIzaSyD1234567890abcdef" not in red_json
    assert "sk-proj-abcdef123456" not in red_json
    assert "PRIVATE KEY" not in red_json
    assert len(red_paths) >= 4
    assert "[REDACTED]" in parsed_red["aws"]

    # asta ai setup consent defaults: loopback ollama vs remote openai
    ws = tmp_path / "ai_ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    r_ollama = runner.invoke(
        cli,
        [
            "ai",
            "setup",
            "--provider",
            "ollama",
            "--endpoint",
            "http://127.0.0.1:11434",
            "--model",
            "qwen2.5-coder",
            "--yes",
            "--json",
        ],
    )
    assert r_ollama.exit_code == 0, r_ollama.output
    ollama_data = json.loads(r_ollama.output)["data"]
    assert ollama_data["allow_remote"] is False
    assert ollama_data["require_preview_confirmation"] is True

    r_remote_blocked = runner.invoke(
        cli,
        [
            "ai",
            "setup",
            "--provider",
            "openai",
            "--endpoint",
            "https://api.openai.com/v1",
            "--model",
            "gpt-test",
            "--yes",
            "--json",
        ],
    )
    assert r_remote_blocked.exit_code == 2
    assert json.loads(r_remote_blocked.output)["error"]["code"] == "remote_consent_required"

    r_remote_ok = runner.invoke(
        cli,
        [
            "ai",
            "setup",
            "--provider",
            "openai",
            "--endpoint",
            "https://api.openai.com/v1",
            "--model",
            "gpt-test",
            "--yes",
            "--allow-remote",
            "--json",
        ],
    )
    assert r_remote_ok.exit_code == 0, r_remote_ok.output
    remote_data = json.loads(r_remote_ok.output)["data"]
    assert remote_data["allow_remote"] is True
    assert remote_data["require_preview_confirmation"] is True

    # ai status handles project name without crashing
    st_ai = runner.invoke(cli, ["ai", "status", "--path", "nonexistent_proj", "--json"])
    assert st_ai.exit_code == 0

    # report --replay never initializes LLM client
    repo = tmp_path / "replay_repo"
    repo.mkdir()
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="rep-proj")
    proj.ownership_confirmed = True
    proj.save(ws)
    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(json.dumps(summary), encoding="utf-8")

    monkeypatch.setattr(
        "asta.commands.report.maybe_init_llm_client_with_consent",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("LLM must not init on --replay")),
    )
    rep_replay = runner.invoke(
        cli, ["report", str(repo), "--run-id", "run_m3c_001", "--replay", "--json"]
    )
    assert rep_replay.exit_code == 0, rep_replay.output

