from asta.m5d.reporting import build_m5d_summary, render_markdown_lines, validate_m5d_summary


def test_summary_lines():
    results = [
        {"id": "a1", "kind": "authz", "name": "m", "status": "failed",
         "evidence": {"cells": [{"passed": True}, {"passed": False}],
                      "idor_findings": 1}},
        {"id": "l1", "kind": "load", "name": "l", "status": "passed",
         "evidence": {"load": {"p95_ms": 10, "p99_ms": 20, "error_rate_pct": 0,
                               "users": 5, "duration_seconds": 2}}},
        {"id": "i1", "kind": "iac", "name": "i", "status": "failed",
         "evidence": {"findings": [{}], "waived": [{}]}},
    ]
    summary = build_m5d_summary(results)
    lines = "\n".join(summary["summary_lines"])
    assert "AuthZ: 1/2 cells" in lines and "1 IDOR" in lines
    assert "Load: p95=10ms" in lines and "(sandbox)" in lines
    assert "IaC: 1 findings (1 waived)" in lines
    assert validate_m5d_summary(summary)["summary_lines"] == summary["summary_lines"]
    assert "DB / AuthZ" in "\n".join(render_markdown_lines(summary))
    assert validate_m5d_summary({"groups": {"x": {"results": [{"bad": 1}]}}}) is None
