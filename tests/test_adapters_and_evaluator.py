"""Unit and contract tests for AdapterManifest (ASTA-060), PytestAdapter (ASTA-061/063),
DeterministicEvaluator (ASTA-080/081), and AST zero-AI-import boundary guarantees.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from asta.adapters.manifest import (
    PYTEST_ADAPTER_MANIFEST,
    AdapterRegistry,
    ManifestValidationError,
    validate_command_args,
    validate_manifest,
    validate_marker_expression,
    validate_relative_selector,
)
from asta.adapters.pytest_adapter import PytestAdapter
from asta.evaluator import (
    AttemptStatus,
    DeterministicEvaluator,
    ExpectationSource,
    OverallVerdict,
    QualityDisposition,
    RetryPolicy,
)


def _sample_junit_xml(tests: int = 2, failures: int = 0, errors: int = 0, skipped: int = 0) -> bytes:
    cases: list[str] = []
    passed = tests - failures - errors - skipped
    for i in range(max(0, passed)):
        cases.append(f'<testcase classname="tests.unit.test_demo" name="test_pass_{i}" time="0.01" />')
    for i in range(failures):
        cases.append(
            f'<testcase classname="tests.unit.test_demo" name="test_fail_{i}" time="0.02">'
            f'<failure message="assert 1 == 2">AssertionError: secret_api_key=ghp_1234567890abcdef1234567890</failure>'
            f"</testcase>"
        )
    for i in range(errors):
        cases.append(
            f'<testcase classname="tests.unit.test_demo" name="test_err_{i}" time="0.01">'
            f'<error message="RuntimeError">boom</error></testcase>'
        )
    for i in range(skipped):
        cases.append(
            f'<testcase classname="tests.unit.test_demo" name="test_skip_{i}" time="0.00">'
            f'<skipped message="skip reason" /></testcase>'
        )
    xml = (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<testsuites><testsuite name="pytest" tests="{tests}" failures="{failures}" '
        f'errors="{errors}" skipped="{skipped}" time="0.05">{"".join(cases)}</testsuite></testsuites>'
    )
    return xml.encode("utf-8")


class TestAdapterManifestContract:
    def test_builtin_pytest_manifest_and_registry(self):
        registry = AdapterRegistry()
        manifest = registry.get("pytest_adapter")
        assert manifest is not None
        assert manifest.adapter_id == PYTEST_ADAPTER_MANIFEST.adapter_id
        assert manifest.command_template.allow_shell is False
        assert registry.get_by_capability("pytest_unit") == manifest
        assert registry.get_by_capability("pytest_integration") == manifest

    def test_rejects_disallowed_executable_and_shell_true(self):
        raw = PYTEST_ADAPTER_MANIFEST.model_dump()
        raw["command_template"]["executable"] = "bash"
        with pytest.raises(ManifestValidationError):
            validate_manifest(raw)

        raw2 = PYTEST_ADAPTER_MANIFEST.model_dump()
        raw2["command_template"]["allow_shell"] = True
        with pytest.raises(ManifestValidationError):
            validate_manifest(raw2)

    def test_selector_and_marker_validation(self):
        assert validate_relative_selector("tests/unit") == "tests/unit"
        assert validate_relative_selector("tests\\unit\\test_a.py::test_fn") == "tests/unit/test_a.py::test_fn"

        for bad in (
            "",
            "-q",
            "/etc/passwd",
            "\\windows\\system32",
            "C:\\temp\\tests",
            "../outside",
            "tests/../../etc",
            "tests/unit; rm -rf /",
            "tests/test_a.py::../bad",
        ):
            with pytest.raises(ManifestValidationError):
                validate_relative_selector(bad)

        assert validate_marker_expression("unit and not slow") == "unit and not slow"
        with pytest.raises(ManifestValidationError):
            validate_marker_expression("unit; cat /etc/passwd")

    def test_command_args_allowlist(self):
        adapter = PytestAdapter()
        argv = adapter.build_command(
            selectors=["tests/unit"],
            ignore_paths=["tests/integration"],
            marker="unit",
            flags=["-q", "--tb=short"],
        )
        assert argv[:3] == ["python", "-m", "pytest"]
        assert "--ignore=tests/integration" in argv
        assert "--junitxml=/workspace/outputs/junit.xml" in argv

        for bad_argv in (
            ["bash", "-c", "pytest"],
            ["python", "-m", "pytest", "--eval", "tests/unit"],
            ["python", "-m", "pytest", "--confcutdir=/etc", "tests/unit"],
            ["python", "-m", "pytest", "-o", "cache_dir=/tmp/evil", "tests/unit"],
            ["python", "-m", "pytest", "tests/unit;id"],
        ):
            with pytest.raises(ManifestValidationError):
                validate_command_args(PYTEST_ADAPTER_MANIFEST, bad_argv)


class TestPytestAdapterMapping:
    def test_passed_with_tests(self):
        adapter = PytestAdapter()
        out = adapter.parse_output(
            exit_code=0,
            duration_seconds=0.42,
            stdout="pytest-8.3.5\n2 passed",
            stderr="",
            junit_xml_bytes=_sample_junit_xml(tests=2),
        )
        data = out.to_dict()
        assert data["raw_outcome"] == "passed"
        assert data["junit_valid"] is True
        assert data["tests_total"] == 2
        assert data["tests_executed"] == 2
        assert data["passed_count"] == 2
        assert data["tool_version"] == "8.3.5"

    def test_failed_redacts_secrets(self):
        adapter = PytestAdapter()
        out = adapter.parse_output(
            exit_code=1,
            duration_seconds=0.5,
            stdout="1 failed",
            stderr="",
            junit_xml_bytes=_sample_junit_xml(tests=2, failures=1),
            extra_canaries=("MY_CANARY_TOKEN_99",),
        )
        assert out.raw_outcome == "failed"
        assert out.failed_count == 1
        assert "ghp_1234567890" not in out.cases[1]["details"]
        assert "REDACTED" in out.cases[1]["details"]

    def test_zero_tests_and_all_skipped_never_pass(self):
        adapter = PytestAdapter()
        out_empty = adapter.parse_output(
            exit_code=5,
            duration_seconds=0.1,
            stdout="no tests ran",
            stderr="",
            junit_xml_bytes=_sample_junit_xml(tests=0),
        )
        assert out_empty.raw_outcome == "no_tests_collected"

        out_skipped = adapter.parse_output(
            exit_code=0,
            duration_seconds=0.1,
            stdout="2 skipped",
            stderr="",
            junit_xml_bytes=_sample_junit_xml(tests=2, skipped=2),
        )
        assert out_skipped.raw_outcome == "all_skipped"

    def test_missing_malformed_oversized_and_xxe_junit_map_to_malformed_output(self):
        adapter = PytestAdapter()

        missing = adapter.parse_output(
            exit_code=0, duration_seconds=0.1, stdout="", stderr="", junit_xml_bytes=None
        )
        assert missing.raw_outcome == "malformed_output"
        assert missing.junit_valid is False

        malformed = adapter.parse_output(
            exit_code=0, duration_seconds=0.1, stdout="", stderr="", junit_xml_bytes=b"<testsuites><broken"
        )
        assert malformed.raw_outcome == "malformed_output"

        xxe_payload = (
            b'<?xml version="1.0"?>'
            b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b'<testsuites><testsuite tests="1"><testcase classname="x" name="&xxe;" /></testsuite></testsuites>'
        )
        xxe_res = adapter.parse_output(
            exit_code=0, duration_seconds=0.1, stdout="", stderr="", junit_xml_bytes=xxe_payload
        )
        assert xxe_res.raw_outcome == "malformed_output"
        assert "DOCTYPE or ENTITY" in (xxe_res.failure_reason or "")

        oversized = adapter.parse_output(
            exit_code=0,
            duration_seconds=0.1,
            stdout="",
            stderr="",
            junit_xml_bytes=b"x" * (PYTEST_ADAPTER_MANIFEST.limits.junit_max_bytes + 10),
        )
        assert oversized.raw_outcome == "malformed_output"

        conflict = adapter.parse_output(
            exit_code=0,
            duration_seconds=0.1,
            stdout="",
            stderr="",
            junit_xml_bytes=_sample_junit_xml(tests=1, failures=1),
        )
        assert conflict.raw_outcome == "malformed_output"

    def test_timeout_resource_killed_and_cancelled(self):
        adapter = PytestAdapter()
        assert (
            adapter.parse_output(
                exit_code=124, duration_seconds=5.0, stdout="", stderr="", junit_xml_bytes=None, timed_out=True
            ).raw_outcome
            == "timed_out"
        )
        assert (
            adapter.parse_output(
                exit_code=137, duration_seconds=1.0, stdout="", stderr="", junit_xml_bytes=None, killed=True
            ).raw_outcome
            == "resource_killed"
        )
        assert (
            adapter.parse_output(
                exit_code=143, duration_seconds=0.5, stdout="", stderr="", junit_xml_bytes=None, cancelled=True
            ).raw_outcome
            == "cancelled"
        )


class TestDeterministicEvaluator:
    def _make_out(self, raw_outcome: str, exit_code: int = 0) -> dict:
        return {
            "raw_outcome": raw_outcome,
            "exit_code": exit_code,
            "junit_valid": raw_outcome != "malformed_output",
            "tests_total": 1 if raw_outcome not in ("no_tests_collected", "malformed_output") else 0,
            "tests_executed": 1 if raw_outcome in ("passed", "failed") else 0,
            "passed_count": 1 if raw_outcome == "passed" else 0,
            "failed_count": 1 if raw_outcome == "failed" else 0,
            "error_count": 1 if raw_outcome == "error" else 0,
            "skipped_count": 1 if raw_outcome == "all_skipped" else 0,
            "failure_reason": f"reason:{raw_outcome}",
        }

    def test_authoritative_sources_vs_non_authoritative(self):
        ev = DeterministicEvaluator()
        for src in (
            ExpectationSource.USER_CRITERIA,
            ExpectationSource.FORMAL_SPECIFICATION,
            ExpectationSource.EXISTING_TEST,
            ExpectationSource.CONFIGURED_THRESHOLD,
            ExpectationSource.DEFINED_UNIVERSAL_CHECK,
        ):
            res = ev.evaluate_attempt(
                adapter_output=self._make_out("passed"),
                expectation_source=src,
            )
            assert res.status == AttemptStatus.PASSED
            assert res.authoritative_oracle is True

        for non_auth in (ExpectationSource.AI_INFERRED, ExpectationSource.NONE, "unknown"):
            res = ev.evaluate_attempt(
                adapter_output=self._make_out("passed"),
                expectation_source=non_auth,
            )
            assert res.status == AttemptStatus.INCONCLUSIVE
            assert res.authoritative_oracle is False

    def test_all_eight_attempt_statuses_and_timeout_rule(self):
        ev = DeterministicEvaluator()
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("passed"), expectation_source=ExpectationSource.EXISTING_TEST
            ).status
            == AttemptStatus.PASSED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("failed", 1), expectation_source=ExpectationSource.EXISTING_TEST
            ).status
            == AttemptStatus.FAILED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("all_skipped"), expectation_source=ExpectationSource.EXISTING_TEST
            ).status
            == AttemptStatus.SKIPPED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=None,
                expectation_source=ExpectationSource.EXISTING_TEST,
                blocked_reason="Docker unavailable",
            ).status
            == AttemptStatus.BLOCKED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=None,
                expectation_source=ExpectationSource.EXISTING_TEST,
                unsupported_reason="Unseparable selector",
            ).status
            == AttemptStatus.UNSUPPORTED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("passed"),
                expectation_source=ExpectationSource.AI_INFERRED,
            ).status
            == AttemptStatus.INCONCLUSIVE
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("timed_out", 124),
                expectation_source=ExpectationSource.EXISTING_TEST,
                explicit_timeout_assertion=False,
            ).status
            == AttemptStatus.ERROR
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("timed_out", 124),
                expectation_source=ExpectationSource.CONFIGURED_THRESHOLD,
                explicit_timeout_assertion=True,
            ).status
            == AttemptStatus.FAILED
        )
        assert (
            ev.evaluate_attempt(
                adapter_output=self._make_out("passed"),
                expectation_source=ExpectationSource.EXISTING_TEST,
                evidence_persisted=False,
            ).status
            == AttemptStatus.ERROR
        )

    def test_retry_history_fail_then_pass_classifies_flaky(self):
        ev = DeterministicEvaluator()
        assert RetryPolicy().max_retries == 0

        a1 = ev.evaluate_attempt(
            adapter_output=self._make_out("failed", 1),
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        a2 = ev.evaluate_attempt(
            adapter_output=self._make_out("passed", 0),
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        chk = ev.evaluate_check_attempts(
            check_id="chk_1",
            check_key="pytest_unit",
            capability_id="pytest_unit",
            attempts=[a1, a2],
        )
        assert chk.status == AttemptStatus.FLAKY
        assert chk.attempt_statuses == (AttemptStatus.FAILED, AttemptStatus.PASSED)

        run_eval = ev.evaluate_run([chk], tested_scope=["unit"])
        assert run_eval.overall_verdict == OverallVerdict.UNRELIABLE_RESULTS
        assert run_eval.quality_disposition == QualityDisposition.NEEDS_REVIEW
        assert run_eval.unmeasured["coverage"] == "not measured"
        assert run_eval.unmeasured["mutation_score"] == "not measured"

    def test_overall_verdict_precedence_and_quality_disposition(self):
        ev = DeterministicEvaluator()
        pass_a = ev.evaluate_attempt(
            adapter_output=self._make_out("passed"),
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        fail_a = ev.evaluate_attempt(
            adapter_output=self._make_out("failed", 1),
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        skip_a = ev.evaluate_attempt(
            adapter_output=self._make_out("no_tests_collected"),
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        inconc_a = ev.evaluate_attempt(
            adapter_output=self._make_out("passed"),
            expectation_source=ExpectationSource.AI_INFERRED,
        )

        chk_pass = ev.evaluate_check_attempts(
            check_id="c1", check_key="k1", capability_id="pytest_unit", attempts=[pass_a]
        )
        chk_fail = ev.evaluate_check_attempts(
            check_id="c2", check_key="k2", capability_id="pytest_integration", attempts=[fail_a]
        )
        chk_skip = ev.evaluate_check_attempts(
            check_id="c3", check_key="k3", capability_id="pytest_integration", attempts=[skip_a]
        )
        chk_inc = ev.evaluate_check_attempts(
            check_id="c4", check_key="k4", capability_id="pytest_integration", attempts=[inconc_a]
        )

        # Clean pass
        r_clean = ev.evaluate_run([chk_pass], tested_scope=["unit"], unmeasured={"coverage": "0"})
        assert r_clean.overall_verdict == OverallVerdict.PASSED_IN_TESTED_SCOPE
        assert r_clean.quality_disposition == QualityDisposition.ACCEPTED
        assert r_clean.unmeasured["coverage"] == "not measured"

        # Failure overrides everything
        r_fail = ev.evaluate_run([chk_pass, chk_fail], tested_scope=["unit", "integration"])
        assert r_fail.overall_verdict == OverallVerdict.FAILURES_FOUND
        assert r_fail.quality_disposition == QualityDisposition.REJECTED

        # Passed in scope + Inconclusive/Skipped -> Needs review
        r_review = ev.evaluate_run([chk_pass, chk_inc], tested_scope=["unit", "integration"])
        assert r_review.overall_verdict == OverallVerdict.PASSED_IN_TESTED_SCOPE
        assert r_review.quality_disposition == QualityDisposition.NEEDS_REVIEW

        # Only skipped -> No result
        r_none = ev.evaluate_run([chk_skip], tested_scope=["unit"])
        assert r_none.overall_verdict == OverallVerdict.NO_RESULT
        assert r_none.quality_disposition == QualityDisposition.NEEDS_REVIEW

    def test_ast_zero_ai_imports_in_execution_and_evaluation(self):
        root = Path(__file__).resolve().parent.parent / "asta"
        forbidden_prefixes = (
            "openai",
            "anthropic",
            "google.generativeai",
            "google.genai",
            "litellm",
            "langchain",
            "llama_index",
            "transformers",
            "torch",
        )
        targets = [
            root / "evaluator.py",
            root / "audit.py",
            *sorted((root / "adapters").rglob("*.py")),
            *sorted((root / "worker").rglob("*.py")),
        ]
        for py_file in targets:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not any(alias.name.startswith(p) for p in forbidden_prefixes), (
                            f"Forbidden AI import {alias.name} in {py_file}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not any(node.module.startswith(p) for p in forbidden_prefixes), (
                        f"Forbidden AI import {node.module} in {py_file}"
                    )

    def test_manifest_wildcard_import_resolves_all_exported_symbols(self):
        import asta.adapters.manifest as manifest_mod
        from asta.adapters.base import BaseAdapter

        namespace: dict[str, object] = {}
        exec("from asta.adapters.manifest import *", namespace)
        for name in manifest_mod.__all__:
            assert name in namespace, f"Broken __all__ export in manifest.py: {name}"
        with pytest.raises(TypeError):
            BaseAdapter()

    def test_jest_json_fallback_passed_skipped_failed_and_zero_tests(self):
        import json as _json

        from asta.adapters.jest_adapter import JEST_ADAPTER_MANIFEST, JestAdapter
        from asta.adapters.manifest import validate_command_args

        adapter = JestAdapter()
        argv = adapter.build_command(["tests/unit/calc.test.ts"], runner="jest")
        validate_command_args(JEST_ADAPTER_MANIFEST, argv)
        assert "--json" in argv
        assert "--outputFile=/workspace/outputs/jest_results.json" in argv
        assert "--reporters=jest-junit" not in argv

        passed_json = _json.dumps(
            {
                "testResults": [
                    {
                        "name": "calc.test.ts",
                        "status": "passed",
                        "assertionResults": [
                            {"title": "adds", "status": "passed", "duration": 5},
                            {"title": "todo_case", "status": "skipped", "duration": 0},
                        ],
                    }
                ]
            }
        ).encode("utf-8")
        out_pass = adapter.parse_output(
            exit_code=0,
            duration_seconds=0.2,
            stdout="",
            stderr="",
            junit_xml_bytes=None,
            jest_json_bytes=passed_json,
            runner="jest",
        )
        assert out_pass.raw_outcome == "passed"
        assert out_pass.passed_count == 1
        assert out_pass.skipped_count == 1

        fail_json = _json.dumps(
            {
                "testResults": [
                    {
                        "name": "calc.test.ts",
                        "status": "failed",
                        "assertionResults": [
                            {
                                "title": "divides",
                                "status": "failed",
                                "failureMessages": ["Expected 2, got 1"],
                            }
                        ],
                    }
                ]
            }
        ).encode("utf-8")
        out_fail = adapter.parse_output(
            exit_code=1,
            duration_seconds=0.2,
            stdout="",
            stderr="",
            junit_xml_bytes=None,
            jest_json_bytes=fail_json,
            runner="jest",
        )
        assert out_fail.raw_outcome == "failed"
        assert "Expected 2, got 1" in out_fail.cases[0]["message"]

    def test_junit_maven_gradle_preflight_and_tool_versions(self):
        from asta.adapters.junit_adapter import JUNIT_ADAPTER_MANIFEST, JUnitAdapter
        from asta.adapters.manifest import validate_command_args

        adapter = JUnitAdapter()
        mvn_argv = adapter.build_command(["."], build_tool="mvn")
        validate_command_args(JUNIT_ADAPTER_MANIFEST, mvn_argv)
        assert mvn_argv[:2] == ["mvn", "test"]
        assert "." not in mvn_argv
        assert "-DreportsDirectory=/workspace/outputs/surefire-reports" in mvn_argv

        gradle_argv = adapter.build_command(["."], build_tool="gradle")
        validate_command_args(JUNIT_ADAPTER_MANIFEST, gradle_argv)
        assert gradle_argv[:2] == ["gradle", "test"]
        assert "." not in gradle_argv
        assert "--project-cache-dir=/workspace/outputs/.gradle-cache" in gradle_argv

        assert adapter.extract_tool_version("", b'{"mvn_version": "Apache Maven 3.9.6"}') == "Apache Maven 3.9.6"
        assert adapter.extract_tool_version("", b'{"gradle_version": "Gradle 8.7"}') == "Gradle 8.7"

    def test_dotnet_trx_timeout_and_unnamespaced_error_info(self):
        from asta.adapters.dotnet_test_adapter import parse_trx_xml

        trx_namespaced = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">'
            b"<Results>"
            b'<UnitTestResult testName="TimeoutCase" outcome="Timeout" duration="00:00:05.000">'
            b"<Output><ErrorInfo><Message>Timed out waiting</Message><StackTrace>at Foo.cs:10</StackTrace></ErrorInfo></Output>"
            b"</UnitTestResult>"
            b"</Results>"
            b"<ResultSummary><Counters total=\"1\" executed=\"1\" passed=\"0\" failed=\"0\" error=\"0\" timeout=\"1\" aborted=\"0\" /></ResultSummary>"
            b"</TestRun>"
        )
        summary_ns = parse_trx_xml(trx_namespaced)
        assert summary_ns.failures_count == 1
        assert summary_ns.cases[0].message == "Timed out waiting"
        assert summary_ns.cases[0].details == "at Foo.cs:10"

        trx_plain = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<TestRun><Results>"
            b'<UnitTestResult testName="AbortedCase" outcome="Aborted">'
            b"<Output><ErrorInfo><Message>Worker crashed</Message><StackTrace>line 42</StackTrace></ErrorInfo></Output>"
            b"</UnitTestResult>"
            b"</Results></TestRun>"
        )
        summary_plain = parse_trx_xml(trx_plain)
        assert summary_plain.failures_count == 1
        assert summary_plain.cases[0].message == "Worker crashed"
        assert summary_plain.cases[0].details == "line 42"
