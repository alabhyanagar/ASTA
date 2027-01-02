from asta.mobile.reporting import (
    build_mobile_summary,
    render_html_section,
    render_markdown_lines,
    summarize_mobile,
    validate_mobile_summary,
)

RESULTS = [
    {"id": "login", "name": "Login", "kind": "android", "platform": "android",
     "status": "passed", "duration_seconds": 1.0, "assertions": [],
     "first_error": None, "evidence": {"screenshots": [{"file": "a.png", "bytes": 3}]},
     "expected_source": "spec", "case_id": "TC-001"},
    {"id": "ios-login", "name": "iOS login", "kind": "ios", "platform": "ios",
     "status": "unsupported", "duration_seconds": 0.0, "assertions": [],
     "first_error": "unsupported: requires macOS + Xcode simulator",
     "evidence": {}, "expected_source": "spec", "case_id": None},
]


def test_summary_line_android_ios():
    summary = build_mobile_summary(RESULTS)
    line = summary["summary_lines"][0]
    assert line.startswith("Mobile: android 1/1 flows")
    assert "ios unsupported (host gate" in line
    assert validate_mobile_summary(summary)["summary_lines"] == [line]
    assert validate_mobile_summary({"groups": {"android": {"results": [
        {"id": "x", "status": "passed", "platform": "windows"}]}}}) is None


def test_summarize_from_check_details_and_render():
    details = [{"attempts": [{"adapter_output": {"mobile_results": RESULTS}}]}]
    summary = summarize_mobile(details)
    assert summary["groups"]["android"]["passed"] == 1
    md = "\n".join(render_markdown_lines(summary))
    assert "## Mobile" in md and "screenshot: a.png" in md
    assert "Mobile" in render_html_section(summary)


def test_case_results_mapping_for_defects_retest():
    from asta.cases.plan import summarize_case_results

    payload = {"case_ids": ["TC-001"], "cases": [{
        "id": "TC-001", "title": "Login", "expected_result": "Welcome",
        "expected_source": "spec", "execution": "automated"}]}
    failed = [dict(RESULTS[0], status="failed",
                   first_error="Assertion is false: Welcome",
                   assertions=[{"name": "maestro_segment_0", "passed": False,
                                "message": "Welcome not visible"}])]
    checks = [{"capability_id": "android_mobile", "attempts": [
        {"adapter_output": {"mobile_results": failed}}]}]
    out = summarize_case_results(payload, checks)
    row = out["results"]["TC-001"]
    assert row["status"] == "failed"
    assert row["node_id"] == "android:login"


def test_api_and_mcp_surfaces_exist():
    from asta.api.routers.protocols import mobile_payload  # noqa: F401
    from asta.mcp_server import AstaMCPService

    assert hasattr(AstaMCPService, "mobile_results")
    import inspect

    assert "mobile_checks" in inspect.signature(AstaMCPService.plan).parameters
