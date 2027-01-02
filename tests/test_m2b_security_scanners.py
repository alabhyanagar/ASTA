"""ASTA-213: SAST / secrets / dependency scanners (offline security worker)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asta.adapters.security_adapter import (
    SECURITY_TOOLS,
    SecurityAdapter,
    parse_bandit_report,
    parse_gitleaks_report,
    parse_osv_report,
    parse_pip_audit_report,
    parse_semgrep_report,
)
from asta.audit import SecretRedactor

CANARY = "AKIAIOSFODNN7EXAMPLESECRETKEY"


class TestBuildCommands:
    @pytest.mark.parametrize("tool", sorted(SECURITY_TOOLS))
    def test_tool_argv_allowlisted_shape(self, tool: str) -> None:
        adapter = SecurityAdapter()
        argv = adapter.build_command(tool=tool)
        assert argv[0] == tool or (tool == "bandit" and argv[0] == "bandit")
        joined = " ".join(argv)
        assert "/workspace/outputs/" in joined
        assert adapter.output_path_for(tool).startswith("/workspace/outputs/")
        for token in argv:
            assert not any(c in token for c in ";|&`$><")

    def test_unknown_tool_rejected(self) -> None:
        with pytest.raises(ValueError):
            SecurityAdapter().build_command(tool="nmap")

    def test_semgrep_offline(self) -> None:
        argv = SecurityAdapter().build_command(tool="semgrep")
        assert "--metrics=off" in argv
        assert any(a.startswith("--config=") for a in argv)

    def test_pip_audit_uses_cache_dir(self) -> None:
        argv = SecurityAdapter().build_command(tool="pip-audit")
        assert any("vuln_db" in a for a in argv)

    def test_osv_offline(self) -> None:
        # Final-review C1: osv-scanner 1.9.2 has no --db-dir/--offline flags;
        # offline mode is --experimental-offline* with the `scan` subcommand.
        argv = SecurityAdapter().build_command(tool="osv-scanner")
        assert "--experimental-offline" in argv
        assert "--experimental-offline-vulnerabilities" in argv
        assert "--db-dir" not in " ".join(argv)
        assert argv[1] == "scan"


SEMGREP = {
    "results": [
        {
            "check_id": "python.lang.security.audit.exec",
            "path": "src/app.py",
            "start": {"line": 12},
            "extra": {
                "severity": "ERROR",
                "message": "Use of eval detected",
                "lines": {"snippet": "eval(user_input)"},
            },
        },
        {
            "check_id": "python.lang.best-practice",
            "path": "src/app.py",
            "start": {"line": 3},
            "extra": {"severity": "INFO", "message": "note", "lines": {"snippet": "x=1"}},
        },
    ]
}

BANDIT = {
    "results": [
        {
            "test_id": "B105",
            "issue_severity": "MEDIUM",
            "issue_text": "Possible hardcoded password",
            "filename": "src/cfg.py",
            "line_number": 7,
            "code": "password = 'hunter2'",
        }
    ]
}

GITLEAKS = [
    {
        "RuleID": "aws-access-key",
        "Description": "AWS access key",
        "StartLine": 4,
        "File": "src/keys.py",
        "Match": CANARY,
        "Secret": CANARY,
    }
]

PIP_AUDIT = {
    "dependencies": [
        {
            "name": "requests",
            "version": "2.19.0",
            "vulns": [
                {
                    "id": "PYSEC-2018-28",
                    "fix_versions": ["2.20.0"],
                    "description": "CVE-2018-18074",
                }
            ],
        }
    ]
}

OSV = {
    "results": [
        {
            "packages": [
                {
                    "package": {"name": "lodash", "version": "4.17.4"},
                    "source": {"path": "package-lock.json"},
                    "vulnerabilities": [
                        {
                            "id": "GHSA-35jh-r3h4-6jhm",
                            "summary": "Prototype pollution",
                            "database_specific": {"severity": "CRITICAL"},
                        }
                    ],
                }
            ]
        }
    ]
}


class TestParsers:
    def test_semgrep(self) -> None:
        findings = parse_semgrep_report(SEMGREP, extra_canaries=())
        assert findings[0]["rule_id"] == "python.lang.security.audit.exec"
        assert findings[0]["severity"] == "high"
        assert findings[0]["file_path"] == "src/app.py"
        assert findings[0]["line"] == 12
        assert findings[1]["severity"] == "info"

    def test_bandit_redacts_snippet(self) -> None:
        findings = parse_bandit_report(BANDIT, extra_canaries=("hunter2",))
        assert findings[0]["rule_id"] == "B105"
        assert findings[0]["severity"] == "medium"
        assert "hunter2" not in (findings[0].get("snippet") or "")

    def test_gitleaks_never_keeps_secret(self) -> None:
        findings = parse_gitleaks_report(GITLEAKS, extra_canaries=(CANARY,))
        assert findings[0]["rule_id"] == "aws-access-key"
        assert findings[0]["severity"] == "high"
        blob = json.dumps(findings)
        assert CANARY not in blob
        assert "AKIA" not in blob

    def test_pip_audit(self) -> None:
        findings = parse_pip_audit_report(PIP_AUDIT, extra_canaries=())
        assert len(findings) == 1
        f = findings[0]
        assert f["advisory_id"] == "PYSEC-2018-28"
        assert f["package_name"] == "requests"
        assert f["severity"] == "high"

    def test_osv(self) -> None:
        findings = parse_osv_report(OSV, extra_canaries=())
        assert findings[0]["advisory_id"] == "GHSA-35jh-r3h4-6jhm"
        assert findings[0]["severity"] == "critical"
        assert findings[0]["package_name"] == "lodash"

    def test_garbage_rejected(self) -> None:
        with pytest.raises(ValueError):
            parse_semgrep_report({"nope": []}, extra_canaries=())
        with pytest.raises(ValueError):
            parse_gitleaks_report({"not": "a list"}, extra_canaries=())  # type: ignore[arg-type]


class TestOutcomes:
    def _parse(self, tool: str, payload: dict | list, **kw):
        adapter = SecurityAdapter()
        return adapter.parse_output(
            tool=tool,
            exit_code=kw.get("exit_code", 1),
            duration_seconds=1.0,
            stdout="",
            stderr="",
            scan_json_bytes=json.dumps(payload).encode(),
            fail_on_severity=kw.get("fail_on_severity", "high"),
        )

    def test_blocking_severity_fails(self) -> None:
        out = self._parse("semgrep", SEMGREP)
        assert out.raw_outcome == "failed"
        assert out.blocking_count == 1
        assert len(out.findings) == 2

    def test_medium_only_passes_but_records(self) -> None:
        out = self._parse("bandit", BANDIT)
        assert out.raw_outcome == "passed"
        assert out.blocking_count == 0
        assert len(out.findings) == 1

    def test_clean_passes(self) -> None:
        out = self._parse("semgrep", {"results": []}, exit_code=0)
        assert out.raw_outcome == "passed"
        assert out.findings == []

    def test_missing_report_is_error(self) -> None:
        adapter = SecurityAdapter()
        out = adapter.parse_output(
            tool="gitleaks", exit_code=0, duration_seconds=1.0,
            stdout="", stderr="", scan_json_bytes=None,
        )
        assert out.raw_outcome == "malformed_output"

    def test_fail_on_severity_config(self) -> None:
        adapter = SecurityAdapter()
        out = adapter.parse_output(
            tool="bandit", exit_code=1, duration_seconds=1.0,
            stdout="", stderr="",
            scan_json_bytes=json.dumps(BANDIT).encode(),
            fail_on_severity="medium",
        )
        assert out.raw_outcome == "failed"

    def test_fatal_exit_code_never_passes(self) -> None:
        # semgrep: >=2 means it failed to run; a clean-looking partial report
        # must never be evaluated as Passed.
        out = self._parse("semgrep", {"results": []}, exit_code=2)
        assert out.raw_outcome == "malformed_output"
        assert "2" in (out.failure_reason or "")

    def test_fatal_exit_code_keeps_findings_for_evidence(self) -> None:
        out = self._parse("semgrep", SEMGREP, exit_code=2)
        assert out.raw_outcome == "malformed_output"
        assert len(out.findings) == 2

    def test_exit_one_with_empty_report_is_not_passed(self) -> None:
        # gitleaks/pip-audit use exit 1 for operational errors too; an empty
        # report contradicts a findings exit code and must not be green.
        out = self._parse("gitleaks", [], exit_code=1)
        assert out.raw_outcome == "malformed_output"

    def test_nonblocking_findings_with_exit_one_still_pass(self) -> None:
        out = self._parse("bandit", BANDIT, exit_code=1, fail_on_severity="high")
        assert out.raw_outcome == "passed"
        assert out.findings


class TestParserRobustness:
    """Final-review hardening: malformed scanner output must fail closed."""

    def _parse_raw(self, tool: str, payload: object, exit_code: int = 0):
        adapter = SecurityAdapter()
        return adapter.parse_output(
            tool=tool,
            exit_code=exit_code,
            duration_seconds=1.0,
            stdout="",
            stderr="",
            scan_json_bytes=json.dumps(payload).encode(),
        )

    def test_semgrep_bad_line_type_malformed_not_crash(self) -> None:
        bad = {"results": [{"check_id": "x", "path": "a.py", "start": {"line": [1]},
                            "extra": {"severity": "ERROR", "message": "m"}}]}
        out = self._parse_raw("semgrep", bad)
        assert out.raw_outcome == "failed"  # ERROR finding blocks; bad line coerced to None
        assert out.findings[0]["line"] is None

    def test_bandit_negative_line_normalized(self) -> None:
        findings = parse_bandit_report(
            {"results": [{"test_id": "B1", "issue_severity": "LOW", "issue_text": "t",
                          "filename": "a.py", "line_number": -3, "code": "x"}]},
            extra_canaries=(),
        )
        assert findings[0]["line"] is None

    def test_pip_audit_dict_vulns_malformed(self) -> None:
        out = self._parse_raw("pip-audit", {"dependencies": [{"name": "x", "vulns": {"id": "CVE-1"}}]})
        assert out.raw_outcome == "malformed_output"

    def test_osv_dict_packages_malformed(self) -> None:
        out = self._parse_raw("osv-scanner", {"results": [{"packages": {"a": 1}}]})
        assert out.raw_outcome == "malformed_output"

    def test_gitleaks_null_report_is_clean(self) -> None:
        out = self._parse_raw("gitleaks", None)
        assert out.raw_outcome == "passed"
        assert out.findings == []

    def test_semgrep_string_lines_snippet(self) -> None:
        findings = parse_semgrep_report(
            {"results": [{"check_id": "r", "path": "/workspace/source/a.py",
                          "start": {"line": 2},
                          "extra": {"severity": "ERROR", "message": "m", "lines": "eval(x)"}}]},
            extra_canaries=(),
        )
        assert findings[0]["snippet"] == "eval(x)"
        assert findings[0]["file_path"] == "a.py"

    def test_osv_medium_severity_mapped(self) -> None:
        findings = parse_osv_report(
            {"results": [{"packages": [{"package": {"name": "p", "version": "1"},
                                        "source": {"path": "f.lock"},
                                        "vulnerabilities": [{"id": "V1", "summary": "s",
                                                             "database_specific": {"severity": "MEDIUM"}}]}]}]},
            extra_canaries=(),
        )
        assert findings[0]["severity"] == "medium"


class TestRegistration:
    def test_capabilities_registered(self) -> None:
        from asta.capability import CapabilityRegistry

        registry = CapabilityRegistry()
        caps = registry.list_by_test_type("security")
        ids = {c.capability_id for c in caps}
        assert {"security_sast", "security_secrets", "security_sca"} <= ids
        for cap in caps:
            # M5d adds security-type authz/dast/iac caps on m5d_adapter.
            assert cap.adapter_id in {"security_adapter", "m5d_adapter"}

    def test_adapter_manifest_registered(self) -> None:
        from asta.adapters.manifest import AdapterRegistry

        registry = AdapterRegistry()
        manifest = registry.get_by_capability("security_sast")
        assert manifest is not None
        assert manifest.adapter_id == "security_adapter"

    def test_security_worker_image_mapped(self) -> None:
        from asta.worker.runner import WorkerRunner

        assert WorkerRunner.ADAPTER_WORKER_IMAGES["security_adapter"] == "asta-worker-security:1.1"

    def test_dockerfile_security(self) -> None:
        path = Path(__file__).resolve().parent.parent / "asta" / "worker" / "Dockerfile.security"
        assert path.exists()
        text = path.read_text(encoding="utf-8")
        for tool in ("semgrep", "bandit", "gitleaks", "pip-audit", "osv-scanner"):
            assert tool in text
        assert "USER 1000:1000" in text
        assert "asta-worker-entrypoint" in text


class TestPlannerBinding:
    def _project(self, tmp_path: Path) -> Path:
        root = tmp_path / "proj"
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (root / "requirements.txt").write_text("requests==2.19.0\n", encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n[tool.pytest.ini_options]\n',
            encoding="utf-8",
        )
        (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "test_app.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        return root

    def test_plan_binds_security_checks(self, tmp_path: Path) -> None:
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner
        from tests.test_planner import TestDeterministicPlanner

        root = self._project(tmp_path)
        facts = inspect_project(str(root)).to_dict()["facts"]
        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(root.resolve())
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["unit", "security"], risk_approval="high"),
            authorization_manifest={"allowed_targets": [], "authorized_risks": ["low", "medium"]},
        )
        sec = [c for c in plan.checks if c.adapter_id == "security_adapter"]
        assert sec, "expected security checks"
        sca = next(c for c in sec if c.capability_id == "security_sca")
        assert sca.state == "included"
        assert sca.execution_spec["tool"] == "pip-audit"
        assert sca.execution_spec["network_policy"]["enabled"] is False
        assert sca.execution_spec["command_argv"][0] == "pip-audit"
        # Every included security check binds tool/output/severity/network.
        for check in sec:
            if check.state != "included":
                continue
            spec = check.execution_spec
            assert spec["tool"] in SECURITY_TOOLS
            assert spec["output_path"].startswith("/workspace/outputs/scan_")
            assert spec["fail_on_severity"] == "high"
            assert spec["network_policy"]["enabled"] is False
            assert spec["command_argv"][0] == spec["tool"]

    def test_security_tools_config_excludes(self, tmp_path: Path) -> None:
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner
        from tests.test_planner import TestDeterministicPlanner

        root = self._project(tmp_path)
        facts = inspect_project(str(root)).to_dict()["facts"]
        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(root.resolve())
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["security"], risk_approval="high"),
            authorization_manifest={
                "allowed_targets": [],
                "authorized_risks": ["low", "medium"],
                "security_tools": ["semgrep"],
            },
        )
        sec = [c for c in plan.checks if c.adapter_id == "security_adapter" and c.state == "included"]
        tools = {c.execution_spec.get("tool") for c in sec}
        assert tools == {"semgrep"}


class TestReportingSecurity:
    def test_findings_in_report_and_sarif(self, tmp_path: Path) -> None:
        from asta.reporting import ReportComposer
        from tests.test_reporting_m1c import _summary

        summary = _summary()
        summary["security_findings"] = [
            {
                "tool": "semgrep",
                "capability_id": "security_sast",
                "rule_id": "python.lang.security.audit.exec",
                "severity": "high",
                "title": "Use of eval detected",
                "file_path": "src/app.py",
                "line": 12,
                "snippet": "eval(x)",
            }
        ]
        project = {"name": "demo", "source_path": "/tmp/demo"}
        composer = ReportComposer(tmp_path)
        report = composer.build_report(summary, project)
        sec = [f for f in report["findings"] if f["kind"] == "security_finding"]
        assert len(sec) == 1
        assert sec[0]["rule_id"] == "python.lang.security.audit.exec"
        sarif = composer.render_sarif(report)
        assert "python.lang.security.audit.exec" in sarif
        # Final-review I1: security findings must appear as SARIF results.
        import json as _json

        doc = _json.loads(sarif)
        results = doc["runs"][0]["results"]
        sec_results = [r for r in results if r["ruleId"] == "python.lang.security.audit.exec"]
        assert sec_results, "SARIF must contain the security result"
        assert sec_results[0]["level"] == "error"  # high severity -> error level
        region = sec_results[0]["locations"][0]["physicalLocation"]["region"]
        assert region["startLine"] == 12
        # Referenced rules must be declared; levels map per severity.
        rule_ids = {r["id"] for r in doc["runs"][0]["tool"]["driver"].get("rules", [])}
        assert {r["ruleId"] for r in results} <= rule_ids
        for result in results:
            assert isinstance(result["message"]["text"], str) and result["message"]["text"]


class TestSecurityConfig:
    def test_security_block_validates(self, tmp_path: Path) -> None:
        from asta.schema import load_toml

        cfg = tmp_path / "asta.toml"
        cfg.write_text(
            'schema_version = 1\n[project]\nname = "x"\nsource = "."\n'
            '[scope]\ntypes = ["security"]\nrisk_approval = "low"\n'
            '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
            '[security]\ntools = ["semgrep", "gitleaks"]\nfail_on_severity = "critical"\n',
            encoding="utf-8",
        )
        config, errors = load_toml(cfg)
        assert errors == []
        assert config["security"]["tools"] == ["semgrep", "gitleaks"]

    def test_redactor_available(self) -> None:
        redacted, _ = SecretRedactor.redact_text(f"leak {CANARY} end")
        assert "AKIA" not in redacted

    def test_monorepo_subproject_security_paths_pass_preflight(self, tmp_path: Path) -> None:
        from asta.adapters.manifest import AdapterRegistry
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope, project_add_command
        from asta.planner import create_plan
        from asta.recommendation import RecommendationReviewWorkflow, approve_command_impl
        from asta.worker.preflight import validate_approval_and_execution_bindings

        repo = tmp_path / "monorepo"
        (repo / "backend").mkdir(parents=True)
        (repo / "frontend").mkdir(parents=True)
        (repo / "backend" / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
        (repo / "frontend" / "package-lock.json").write_text('{"name":"fe","lockfileVersion":3}\n', encoding="utf-8")
        (repo / "backend" / "app.py").write_text("x = 1\n", encoding="utf-8")

        ws = tmp_path / "ws"
        ws.mkdir()
        proj = project_add_command(str(repo), scope_types=["security"], workspace_path=ws, confirm_ownership=True)
        facts = list(inspect_project(str(repo)).to_dict()["facts"])
        plan = create_plan(
            proj,
            facts,
            ProjectScope(types=["security"], risk_approval="low"),
            {"allowed_targets": [], "security_tools": ["pip-audit", "osv-scanner"], "security_fail_on_severity": "high"},
        )
        plan.save(ws, proj.id)
        proj.selected_plan_revision = plan.plan_revision
        proj.save(ws)
        res = approve_command_impl(
            path=str(repo),
            confirm_all=True,
            show_plan=False,
            workspace_path=ws,
            non_interactive=True,
            quiet=True,
        )
        assert res["ok"] is True
        wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
        binding = wf.binding_manager.get_binding_for_plan(proj.name, plan.plan_revision, plan.content_hash)

        by_cap = {c.capability_id: c for c in plan.checks}
        assert by_cap["security_sca"].state == "included"
        assert by_cap["security_sca"].execution_spec["requirement_path"] == "backend/requirements.txt"
        assert "\\" not in by_cap["security_sca"].execution_spec["requirement_path"]
        assert by_cap["security_osv"].state == "included"
        assert by_cap["security_osv"].execution_spec["requirement_path"] == "frontend/package-lock.json"

        validate_approval_and_execution_bindings(
            project=proj,
            plan=plan,
            binding=binding,
            selected_types=["security"],
            adapter_registry=AdapterRegistry(),
        )
