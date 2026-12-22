"""Unit and persistence tests for deterministic M1c report generation."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from asta.persistence import PersistenceManager
from asta.reporting import ATTEMPT_STATUSES, REPORT_JSON_SCHEMA, ReportComposer, ReportError


def _project() -> dict:
    return {
        "id": "proj_report_test",
        "name": "report-fixture",
        "source_path": "C:/fixtures/report-fixture",
        "profile": {"detected_type": "python", "language": "python", "frameworks": ["pytest"]},
        "scope": {"types": ["unit", "integration"]},
    }


def _summary() -> dict:
    statuses = list(ATTEMPT_STATUSES)
    checks = []
    for index, status in enumerate(statuses):
        domain = "unit" if index < 4 else "integration"
        checks.append({
            "check_id": f"check_{index}",
            "check_key": f"pytest_{domain}_{index}",
            "capability_id": f"pytest_{domain}",
            "test_type": domain,
            "status": status,
            "reason": f"recorded {status.lower()} result",
            "attempts": [{
                "attempt_id": f"attempt_{index}",
                "attempt_number": 1,
                "status": status,
                "exit_code": 0 if status == "Passed" else 1,
                "duration_seconds": 0.25,
                "artifacts": {},
            }],
        })
    return {
        "run_id": "run_report_test_001",
        "project_id": "proj_report_test",
        "project_name": "report-fixture",
        "status": "completed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "started_at": "2026-11-30T10:00:00Z",
        "completed_at": "2026-11-30T10:00:03Z",
        "plan_revision": 3,
        "content_hash": "a" * 64,
        "binding_id": "bind_report_test",
        "scope_types": ["unit", "integration"],
        "source_hash_before": "b" * 64,
        "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {"coverage": "not measured", "mutation_score": "not measured"},
        "checks": checks,
    }


def test_report_json_matches_versioned_schema_and_has_all_statuses(tmp_path: Path) -> None:
    report = ReportComposer(tmp_path).build_report(_summary(), _project())

    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    assert report["schema_version"] == "1.0.0"
    assert report["status_counts"] == dict.fromkeys(ATTEMPT_STATUSES, 1)
    assert report["attempt_status_counts"] == dict.fromkeys(ATTEMPT_STATUSES, 1)
    assert report["unmeasured_metrics"] == {"coverage": "not measured", "mutation_score": "not measured"}
    assert "only to the checks and scope" in report["scope_notice"]
    assert {item["status"] for item in report["dispositions"]} == {
        "Pending", "Declined", "Unsupported", "Not applicable", "Blocked", "Awaiting authorization"
    }


def test_generate_writes_per_domain_and_consolidated_reports_as_run_artifacts(tmp_path: Path) -> None:
    composer = ReportComposer(tmp_path)
    generated = composer.generate(_summary(), _project())
    paths = {item.path.name for item in generated}

    # With report_format="all" (default), expect all formats
    expected = {
        "report.json",
        "report_unit.md",
        "report_integration.md",
        "report_consolidated.md",
        "report.html",
        "junit.xml",
        "report.sarif",
        "report.csv",
        "report.pdf",
    }
    assert paths == expected
    pm = PersistenceManager(tmp_path)
    for item in generated:
        content = item.path.read_bytes()
        assert hashlib.sha256(content).hexdigest() == item.sha256
        assert pm.artifact_manager.verify_artifact_integrity(item.artifact_id)
        assert pm.artifact_manager.get_artifact(item.artifact_id) == content
    consolidated = (tmp_path / "reports" / "run_report_test_001" / "report_consolidated.md").read_text(encoding="utf-8")
    for status in ATTEMPT_STATUSES:
        assert f"| {status} |" in consolidated
    assert "Not applicable" in consolidated
    assert "not measured" in consolidated
    assert "do not certify" in consolidated


def test_replay_recomposes_identical_report_bytes_and_artifact_ids(tmp_path: Path) -> None:
    composer = ReportComposer(tmp_path)
    first = composer.generate(_summary(), _project())
    first_result = {item.path.name: (item.path.read_bytes(), item.artifact_id, item.sha256) for item in first}
    second = composer.generate(_summary(), _project())
    second_result = {item.path.name: (item.path.read_bytes(), item.artifact_id, item.sha256) for item in second}

    assert second_result == first_result


def test_report_redacts_registered_canary_from_json_and_markdown(tmp_path: Path) -> None:
    summary = _summary()
    secret = "ASTA_TEST_SECRET_CANARY_private_value"
    summary["checks"][0]["reason"] = f"<script>server echoed {secret}</script>"

    generated = ReportComposer(tmp_path).generate(summary, _project(), extra_canaries=[secret])
    for item in generated:
        assert secret.encode() not in item.path.read_bytes()
    json_report = json.loads((tmp_path / "reports" / "run_report_test_001" / "report.json").read_text(encoding="utf-8"))
    assert "[REDACTED]" in json.dumps(json_report)
    markdown = (tmp_path / "reports" / "run_report_test_001" / "report_unit.md").read_text(encoding="utf-8")
    assert "[REDACTED]" in markdown
    assert "&lt;script&gt;" in markdown


def test_report_flags_missing_and_corrupt_evidence_without_trusting_it(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    missing_summary = _summary()
    missing_summary["checks"][0]["attempts"][0]["artifacts"] = {
        "stdout": {"artifact_id": "art_missing", "artifact_type": "stdout", "content_hash": "0" * 64}
    }
    missing = ReportComposer(tmp_path).build_report(missing_summary, _project(), artifact_manager=pm.artifact_manager)
    assert missing["evidence"][0]["integrity"] == "missing"
    assert any("art_missing is missing" in issue for issue in missing["integrity_issues"])

    stored = pm.artifact_manager.store_artifact("attempt_test", "stdout", b"original")
    Path(stored["file_path"]).write_bytes(b"tampered")
    corrupt_summary = _summary()
    corrupt_summary["checks"][0]["attempts"][0]["artifacts"] = {"stdout": stored}
    corrupt = ReportComposer(tmp_path).build_report(corrupt_summary, _project(), artifact_manager=pm.artifact_manager)
    assert corrupt["evidence"][0]["integrity"] == "corrupt"
    assert any("is corrupt" in issue for issue in corrupt["integrity_issues"])


def test_run_id_path_traversal_is_rejected(tmp_path: Path) -> None:
    summary = _summary()
    summary["run_id"] = "../outside"
    with pytest.raises(ReportError, match="unsafe path"):
        ReportComposer(tmp_path).generate(summary, _project())


def test_report_and_adapters_have_no_ai_imports() -> None:
    repo_root = Path(__file__).parents[1]
    files = [repo_root / "asta" / "reporting.py", *sorted((repo_root / "asta" / "adapters").glob("*.py"))]
    forbidden = ("openai", "anthropic", "ollama", "llm", "langchain", "google.generativeai")
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module.lower())
        assert not any(any(name in module for name in forbidden) for module in imported), path


def test_report_replay_and_triage_do_not_import_ai_provider(tmp_path: Path) -> None:
    """Confirm deterministic report generation, triage, and `report --replay` never load AI."""
    import subprocess
    import sys

    script = r"""
import json
import os
import sys
import types
from pathlib import Path
from click.testing import CliRunner

class _BlockAI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"asta.ai.provider", "asta.ai.triage"} or fullname.startswith("asta.ai.provider."):
            raise AssertionError(f"AI module must not be imported during replay: {fullname}")
        return None

sys.meta_path.insert(0, _BlockAI())

# Stub `asta.commands` package so importing `asta.commands.report` tests report/common directly
# without eager sibling imports (`draft`/`explore`/`fix`/`heal`) from `asta/commands/__init__.py`.
pkg = types.ModuleType("asta.commands")
pkg.__path__ = [str(Path("asta/commands").resolve())]
sys.modules["asta.commands"] = pkg

import asta.triage  # noqa: F401
from asta.commands.report import sta_report
from asta.models import Project
from asta.reporting import ReportComposer

ws = Path(sys.argv[1]) / "ws"
repo = Path(sys.argv[1]) / "repo"
ws.mkdir(parents=True, exist_ok=True)
repo.mkdir(parents=True, exist_ok=True)

proj_obj = Project.create(str(repo), ws, scope_types=["unit"], name="report-fixture")
summary = {
    "run_id": "run_replay_ai_free",
    "project_id": proj_obj.id,
    "project_name": proj_obj.name,
    "status": "completed",
    "verdict": "Failures found",
    "quality_disposition": "Rejected",
    "started_at": "2026-11-30T10:00:00Z",
    "completed_at": "2026-11-30T10:00:03Z",
    "plan_revision": 1,
    "content_hash": "a" * 64,
    "binding_id": "bind_replay",
    "scope_types": ["unit"],
    "source_hash_before": "b" * 64,
    "source_hash_after": "b" * 64,
    "source_unchanged": True,
    "unmeasured": {"coverage": "not measured", "mutation_score": "not measured"},
    "checks": [{
        "check_id": "check_1",
        "check_key": "pytest_unit_1",
        "capability_id": "pytest_unit",
        "test_type": "unit",
        "status": "Failed",
        "reason": "assert 1 == 2",
        "attempts": [{
            "attempt_id": "att_1",
            "attempt_number": 1,
            "status": "Failed",
            "exit_code": 1,
            "duration_seconds": 0.1,
            "artifacts": {},
        }],
    }],
}
composer = ReportComposer(ws)
composer.generate(summary, proj_obj.to_dict(), report_format="all")
assert "asta.ai.provider" not in sys.modules

runs_dir = ws / ".asta" / "projects" / proj_obj.id / "runs"
runs_dir.mkdir(parents=True, exist_ok=True)
(runs_dir / "run_1.json").write_text(json.dumps(summary), encoding="utf-8")

import os
os.chdir(ws)
res = CliRunner().invoke(
    sta_report,
    [str(repo), "--run-id", summary["run_id"], "--replay", "--json"],
)
assert res.exit_code == 0, res.output
assert "asta.ai.provider" not in sys.modules
print("REPLAY_AI_FREE_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "REPLAY_AI_FREE_OK" in proc.stdout


def test_csv_formula_neutralization_junit_cdata_and_minimal_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify CSV formula prefixing, JUnit CDATA escaping, and fallback PDF xref validity."""
    import builtins
    import re

    summary = _summary()
    summary["project_name"] = "=SUM(A1:A2)"
    summary["checks"][0]["reason"] = "+cmd <tag> & ]]> tail"
    summary["checks"][1]["reason"] = "@at_formula"
    summary["checks"][2]["reason"] = "-neg_formula"
    summary["checks"][3]["reason"] = "\ttab_formula"
    summary["checks"][4]["reason"] = "\rcr_formula"
    # Ensure check 0 and its last attempt are Failed so JUnit emits <failure><![CDATA[...]]></failure>.
    summary["checks"][0]["status"] = "Failed"
    summary["checks"][0]["attempts"][0]["status"] = "Failed"

    proj = _project()
    proj["name"] = "=SUM(A1:A2)"
    composer = ReportComposer(tmp_path)
    report = composer.build_report(summary, proj)

    csv_text = composer.render_csv(report)
    assert "'=SUM(A1:A2)" in csv_text
    assert "'+cmd <tag> & ]]> tail" in csv_text
    assert "'@at_formula" in csv_text
    assert "'-neg_formula" in csv_text
    assert "'\ttab_formula" in csv_text
    assert "'\rcr_formula" in csv_text

    junit_text = composer.render_junit_xml(report)
    assert "<![CDATA[+cmd <tag> & ]]]]><![CDATA[> tail]]>" in junit_text
    assert "&lt;tag&gt;" not in junit_text.split("<failure", 1)[1].split("</failure>", 1)[0]

    # Force fallback minimal PDF path by blocking reportlab import.
    real_import = builtins.__import__

    def _no_reportlab(name: str, *args: object, **kwargs: object) -> object:
        if name == "reportlab" or name.startswith("reportlab."):
            raise ImportError("reportlab disabled for fallback test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_reportlab)
    generated = composer.generate(summary, proj, report_format="pdf")
    pdf_bytes = generated[0].path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert b"/Font << /F1 5 0 R >>" in pdf_bytes
    assert b"/BaseFont /Helvetica" in pdf_bytes

    m_start = re.search(rb"startxref\n(\d+)\n%%EOF", pdf_bytes)
    assert m_start is not None
    xref_pos = int(m_start.group(1))
    assert pdf_bytes[xref_pos : xref_pos + 5] == b"xref\n"
    xref_entries = re.findall(rb"(\d{10}) 00000 n \n", pdf_bytes[xref_pos:])
    assert len(xref_entries) == 5
    for idx, raw_off in enumerate(xref_entries, start=1):
        off = int(raw_off)
        assert pdf_bytes[off : off + 6] == f"{idx} 0 ob".encode("ascii")
