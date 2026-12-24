"""ASTA-211: Playwright media artifacts, axe-core findings, shard/batching."""

from __future__ import annotations

import pytest

from asta.adapters.playwright_adapter import (
    PlaywrightAdapter,
    parse_axe_results,
)
from asta.evaluator import DeterministicEvaluator, ExpectationSource

PASSING_JUNIT = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites><testsuite name="pw" tests="1" failures="0" errors="0" skipped="0">
<testcase classname="a.spec.ts" name="home loads" time="0.1"/>
</testsuite></testsuites>
"""

AXE_RESULTS = {
    "violations": [
        {
            "id": "color-contrast",
            "impact": "serious",
            "description": "Elements must have sufficient color contrast",
            "help": "Elements must have sufficient color contrast",
            "helpUrl": "https://dequeuniversity.com/rules/axe/color-contrast",
            "tags": ["wcag2aa"],
            "nodes": [
                {"html": "<p>x</p>", "target": ["p"]},
                {"html": "<span>y</span>", "target": ["span"]},
            ],
        },
        {
            "id": "label",
            "impact": "critical",
            "description": "Form elements must have labels",
            "help": "Form elements must have labels",
            "helpUrl": "https://example.invalid/label",
            "tags": ["wcag2a"],
            "nodes": [{"html": "<input>", "target": ["input"]}],
        },
    ],
    "passes": [{"id": "html-has-lang"}],
    "incomplete": [],
    "inapplicable": [],
}


class TestPlaywrightCommand:
    def test_media_flags_emitted_and_allowlisted(self) -> None:
        adapter = PlaywrightAdapter()
        argv = adapter.build_command(selectors=["."])
        assert "--screenshot=only-on-failure" in argv
        assert "--trace=retain-on-failure" in argv
        assert "--output=/workspace/outputs/pw_artifacts" in argv

    def test_shard_flag(self) -> None:
        adapter = PlaywrightAdapter()
        argv = adapter.build_command(selectors=["."], shard="1/4")
        assert "--shard=1/4" in argv

    def test_invalid_shard_rejected(self) -> None:
        from asta.adapters.manifest import ManifestValidationError

        adapter = PlaywrightAdapter()
        with pytest.raises(ManifestValidationError):
            adapter.build_command(selectors=["."], shard="x/y")
        with pytest.raises(ManifestValidationError):
            adapter.build_command(selectors=["."], shard="5/4")

    def test_shard_in_manifest_allowlist(self) -> None:
        adapter = PlaywrightAdapter()
        assert "--shard=" in adapter.manifest.command_template.allowed_flags


class TestAxeParsing:
    def test_parse_violations(self) -> None:
        findings = parse_axe_results(AXE_RESULTS)
        assert len(findings) == 2
        first = findings[0]
        assert first["rule_id"] == "color-contrast"
        assert first["severity"] == "serious"
        assert first["node_count"] == 2
        assert first["target"] == ["p"]
        severities = {f["severity"] for f in findings}
        assert severities == {"serious", "critical"}

    def test_parse_empty_violations(self) -> None:
        assert parse_axe_results({"violations": []}) == []
        assert parse_axe_results({}) == []

    def test_parse_rejects_garbage(self) -> None:
        with pytest.raises(ValueError):
            parse_axe_results({"violations": "nope"})  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            parse_axe_results([1, 2, 3])  # type: ignore[arg-type]

    def test_unknown_impact_normalized(self) -> None:
        findings = parse_axe_results(
            {"violations": [{"id": "x", "impact": "bogus", "nodes": []}]}
        )
        assert findings[0]["severity"] == "unknown"


class TestAxeOutcomes:
    def _parse(self, axe: bytes | None):
        adapter = PlaywrightAdapter()
        return adapter.parse_output(
            exit_code=0,
            duration_seconds=1.0,
            stdout="",
            stderr="",
            junit_xml_bytes=PASSING_JUNIT,
            axe_json_bytes=axe,
        )

    def test_no_axe_passes(self) -> None:
        out = self._parse(None)
        assert out.raw_outcome == "passed"
        assert out.axe_violations == []

    def test_clean_axe_passes(self) -> None:
        import json

        out = self._parse(json.dumps({"violations": []}).encode())
        assert out.raw_outcome == "passed"

    def test_violations_fail_the_check(self) -> None:
        import json

        out = self._parse(json.dumps(AXE_RESULTS).encode())
        assert out.raw_outcome == "accessibility_violations"
        assert out.accessibility_violations == 2
        assert len(out.axe_violations) == 2
        assert "color-contrast" in (out.failure_reason or "")

    def test_evaluator_maps_axe_to_failed(self) -> None:
        import json

        out = self._parse(json.dumps(AXE_RESULTS).encode())
        ev = DeterministicEvaluator().evaluate_attempt(
            adapter_output=out,
            expectation_source=ExpectationSource.EXISTING_TEST,
        )
        assert ev.status.value == "Failed"

    def test_malformed_axe_does_not_change_pass(self) -> None:
        out = self._parse(b"not json")
        assert out.raw_outcome == "passed"
        assert out.axe_violations == []


class TestFinalReviewFixes:
    """Final-review I4 + C2 helpers."""

    def test_merge_axe_reports_combines_files(self) -> None:
        import json

        from asta.worker.runner import _merge_axe_reports

        first = json.dumps({"violations": [{"id": "a-rule", "nodes": []}]}).encode()
        second = json.dumps({"violations": [{"id": "b-rule", "nodes": []}]}).encode()
        merged = _merge_axe_reports([first, second])
        from asta.adapters.playwright_adapter import parse_axe_results

        findings = parse_axe_results(json.loads(merged))
        assert {f["rule_id"] for f in findings} == {"a-rule", "b-rule"}

    def test_merge_axe_skips_malformed_without_masking(self) -> None:
        import json

        from asta.adapters.playwright_adapter import parse_axe_results
        from asta.worker.runner import _merge_axe_reports

        good = json.dumps({"violations": [{"id": "good-rule", "nodes": []}]}).encode()
        merged = _merge_axe_reports([b"not json", good])
        findings = parse_axe_results(json.loads(merged))
        assert [f["rule_id"] for f in findings] == ["asta-axe-report-malformed", "good-rule"]

    def test_contains_any_canary_binary_scan(self) -> None:
        from asta.worker.runner import _contains_any_canary

        assert _contains_any_canary(b"\x00\x01leak cookie-secret-123\xff", ("cookie-secret-123",))
        assert not _contains_any_canary(b"clean bytes", ("cookie-secret-123",))
        assert not _contains_any_canary(b"anything", ())

    def test_contains_any_canary_deflated_zip(self) -> None:
        import io
        import zipfile

        from asta.worker.runner import _contains_any_canary

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("trace.trace", '{"headers": {"Cookie": "session=cookie-secret-123"}}')
        payload = buf.getvalue()
        assert b"cookie-secret-123" not in payload  # compressed: raw scan would miss
        assert _contains_any_canary(payload, ("cookie-secret-123",))

    def test_contains_any_canary_base64_variant(self) -> None:
        import base64

        from asta.worker.runner import _contains_any_canary

        encoded = base64.b64encode(b"cookie-secret-123")
        assert _contains_any_canary(b"data:" + encoded + b";", ("cookie-secret-123",))

    def test_axe_required_malformed_fails_closed(self) -> None:
        adapter = PlaywrightAdapter()
        out = adapter.parse_output(
            exit_code=0,
            duration_seconds=1.0,
            stdout="",
            stderr="",
            junit_xml_bytes=PASSING_JUNIT,
            axe_json_bytes=b"not json",
            axe_required=True,
        )
        assert out.raw_outcome == "malformed_output"

    def test_axe_required_missing_fails_closed(self) -> None:
        adapter = PlaywrightAdapter()
        out = adapter.parse_output(
            exit_code=0,
            duration_seconds=1.0,
            stdout="",
            stderr="",
            junit_xml_bytes=PASSING_JUNIT,
            axe_json_bytes=None,
            axe_required=True,
        )
        assert out.raw_outcome == "malformed_output"


class TestFailureBundleMedia:
    def test_bundle_includes_media_refs(self) -> None:
        from types import SimpleNamespace

        from asta.commands.run import _generate_failure_bundle

        screenshot = {"artifact_id": "art_shot", "content_hash": "abc"}
        trace = {"artifact_id": "art_trace", "content_hash": "def"}
        summary = SimpleNamespace(
            run_id="run_pw1",
            completed_at="2026-12-11T00:00:00Z",
            checks=[
                {
                    "status": "Failed",
                    "check_key": "pw",
                    "capability_id": "playwright_ui",
                    "test_type": "ui",
                    "attempts": [
                        {
                            "exit_code": 1,
                            "duration_seconds": 2.0,
                            "reason": "boom",
                            "artifacts": {
                                "stdout": {"artifact_id": "art_out"},
                                "screenshot": screenshot,
                                "trace": trace,
                            },
                        }
                    ],
                }
            ],
        )
        project = SimpleNamespace(name="demo")

        class _AM:
            def __init__(self) -> None:
                self.stored: list[bytes] = []

            def store_run_artifact(self, run_id, kind, content, **kw):
                self.stored.append(content)
                return {"artifact_id": "art_bundle"}

        class _P:
            def __init__(self) -> None:
                self.artifact_manager = _AM()

        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            persistence = _P()
            _generate_failure_bundle(persistence, summary, project, Path(td))  # type: ignore[arg-type]
            bundle = json.loads(persistence.artifact_manager.stored[0].decode())
            failure = bundle["failures"][0]
            assert failure["screenshot_artifact"] == screenshot
            assert failure["trace_artifact"] == trace
