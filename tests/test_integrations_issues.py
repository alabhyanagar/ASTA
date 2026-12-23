"""Offline MockTransport contract tests for GitHub Issues, Jira, and Linear sync (ASTA-406)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from asta.integrations.issues import bug_fingerprint, sync_bug_cards
from asta.integrations.ledger import PublishLedger
from asta.integrations.policy import build_http_client


def _card(bug_id: str = "bug_1", severity: str = "high") -> dict:
    return {
        "bug_id": bug_id,
        "cluster_id": "clus_1",
        "title": "Checkout 500 with Bearer secret_in_title_888",
        "category": "api_error",
        "severity": severity,
        "reproduction_steps": ["Send POST /checkout with api_key=MY_API_KEY_999"],
        "expected": "200",
        "actual": "500",
        "evidence_refs": [{"artifact_id": "art_1234", "sha256": "deadbeef" * 8}],
        "ai_explanation": {"summary": "Likely null guard missing."},
    }


def test_github_issues_dedup_and_skipped_closed(tmp_path: Path) -> None:
    issues: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/repos/o/r/issues":
            return httpx.Response(200, json=issues)
        if request.method == "GET" and request.url.path.startswith("/repos/o/r/issues/"):
            num = int(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(200, json=issues[num - 1])
        if request.method == "POST" and request.url.path == "/repos/o/r/issues":
            data = json.loads(request.content.decode("utf-8"))
            item = {"number": len(issues) + 1, "state": "open", "html_url": f"https://github.com/o/r/issues/{len(issues) + 1}", **data}
            issues.append(item)
            return httpx.Response(201, json=item)
        if request.method == "PATCH" and request.url.path.startswith("/repos/o/r/issues/"):
            num = int(request.url.path.rsplit("/", 1)[1])
            data = json.loads(request.content.decode("utf-8"))
            issues[num - 1].update(data)
            return httpx.Response(200, json=issues[num - 1])
        return httpx.Response(404)

    ledger = PublishLedger(tmp_path / "asta.db")
    cards = [_card("bug_1", "high"), _card("bug_low", "low")]

    with build_http_client(transport=httpx.MockTransport(handler)) as client:
        r1 = sync_bug_cards(
            provider="github",
            project_id="proj_1",
            target="o/r",
            run_id="run_1",
            bug_cards=cards,
            ledger=ledger,
            client=client,
            token="ghp_test",
            min_severity="medium",
            report_base_url="https://reports.example",
        )
        assert r1.results[0].action == "created"
        assert r1.results[1].action == "skipped_severity"
        assert len(issues) == 1
        assert "secret_in_title_888" not in issues[0]["title"]
        assert "MY_API_KEY_999" not in issues[0]["body"]
        assert "AI Explanation (Inferred — Non-Authoritative)" in issues[0]["body"]

        # Repeat run updates existing open issue.
        r2 = sync_bug_cards(
            provider="github",
            project_id="proj_1",
            target="o/r",
            run_id="run_2",
            bug_cards=[_card("bug_1", "high")],
            ledger=ledger,
            client=client,
            token="ghp_test",
        )
        assert r2.results[0].action == "updated"
        assert len(issues) == 1

        # Reset ledger + close issue externally -> remote fallback finds closed issue & skips without --reopen.
        issues[0]["state"] = "closed"
        fresh_ledger = PublishLedger(tmp_path / "fresh.db")
        r3 = sync_bug_cards(
            provider="github",
            project_id="proj_1",
            target="o/r",
            run_id="run_3",
            bug_cards=[_card("bug_1", "high")],
            ledger=fresh_ledger,
            client=client,
            token="ghp_test",
            reopen=False,
        )
        assert r3.results[0].action == "skipped_closed"
        assert len(issues) == 1

        # With reopen=True, reopens cleanly.
        r4 = sync_bug_cards(
            provider="github",
            project_id="proj_1",
            target="o/r",
            run_id="run_4",
            bug_cards=[_card("bug_1", "high")],
            ledger=fresh_ledger,
            client=client,
            token="ghp_test",
            reopen=True,
        )
        assert r4.results[0].action == "updated"
        assert issues[0]["state"] == "open"


def test_jira_and_linear_create_and_update_dedup(tmp_path: Path) -> None:
    jira_issues: dict[str, dict] = {}
    linear_issues: dict[str, dict] = {}

    def jira_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": list(jira_issues.values())})
        if request.method == "GET" and request.url.path.startswith("/rest/api/3/issue/"):
            key = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json=jira_issues[key])
        if request.method == "POST" and request.url.path == "/rest/api/3/issue":
            key = f"ASTA-{len(jira_issues) + 1}"
            jira_issues[key] = {"key": key, "fields": {"status": {"name": "Open"}}}
            return httpx.Response(201, json={"key": key})
        if request.method == "PUT" and request.url.path.startswith("/rest/api/3/issue/"):
            return httpx.Response(204)
        return httpx.Response(404)

    def linear_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        q = payload["query"]
        if "issues(" in q:
            return httpx.Response(200, json={"data": {"issues": {"nodes": list(linear_issues.values())}}})
        if "issueCreate" in q:
            node = {"id": "lin_1", "url": "https://linear.app/issue/lin_1", "state": {"type": "unstarted"}}
            linear_issues["lin_1"] = node
            return httpx.Response(200, json={"data": {"issueCreate": {"success": True, "issue": node}}})
        if "issueUpdate" in q:
            node = linear_issues["lin_1"]
            return httpx.Response(200, json={"data": {"issueUpdate": {"success": True, "issue": node}}})
        return httpx.Response(404)

    ledger = PublishLedger(tmp_path / "asta.db")
    card = _card()
    assert len(bug_fingerprint("proj_1", card)) == 16

    with build_http_client(transport=httpx.MockTransport(jira_handler)) as jc:
        j1 = sync_bug_cards(
            provider="jira",
            project_id="proj_1",
            target="ASTA",
            run_id="run_1",
            bug_cards=[card],
            ledger=ledger,
            client=jc,
            api_base="https://jira.example",
            token="jira_tok",
        )
        j2 = sync_bug_cards(
            provider="jira",
            project_id="proj_1",
            target="ASTA",
            run_id="run_2",
            bug_cards=[card],
            ledger=ledger,
            client=jc,
            api_base="https://jira.example",
            token="jira_tok",
        )
        assert j1.results[0].action == "created"
        assert j2.results[0].action == "updated"
        assert len(jira_issues) == 1

    with build_http_client(transport=httpx.MockTransport(linear_handler)) as lc:
        l1 = sync_bug_cards(
            provider="linear",
            project_id="proj_1",
            target="team_1",
            run_id="run_1",
            bug_cards=[card],
            ledger=ledger,
            client=lc,
            token="lin_tok",
        )
        l2 = sync_bug_cards(
            provider="linear",
            project_id="proj_1",
            target="team_1",
            run_id="run_2",
            bug_cards=[card],
            ledger=ledger,
            client=lc,
            token="lin_tok",
        )
        assert l1.results[0].action == "created"
        assert l2.results[0].action == "updated"
        assert len(linear_issues) == 1


def test_cross_run_fingerprint_jql_injection_and_linear_graphql_errors(tmp_path: Path) -> None:
    # Same underlying signature across different run_id-derived bug_id/cluster_id MUST match.
    c1 = {"bug_id": "bug_run1", "cluster_id": "rc_run1", "signature": "sig_checkout_500", "severity": "info", "title": "Info"}
    c2 = {"bug_id": "bug_run2", "cluster_id": "rc_run2", "signature": "sig_checkout_500", "severity": "unknown", "title": "Unknown"}
    assert bug_fingerprint("proj_1", c1) == bug_fingerprint("proj_1", c2)

    ledger = PublishLedger(tmp_path / "asta.db")
    # info/unknown severities must be skipped when min_severity='medium'.
    sev_res = sync_bug_cards(
        provider="github",
        project_id="proj_1",
        target="o/r",
        run_id="run_1",
        bug_cards=[c1, c2],
        ledger=ledger,
        min_severity="medium",
        dry_run=True,
    )
    assert all(r.action == "skipped_severity" for r in sev_res.results)

    # Jira JQL injection rejected before any HTTP call.
    import pytest

    from asta.integrations.policy import PublishPolicyError

    with build_http_client(transport=httpx.MockTransport(lambda _r: httpx.Response(500))) as jc:
        with pytest.raises(PublishPolicyError, match="Invalid Jira project key"):
            sync_bug_cards(
                provider="jira",
                project_id="proj_1",
                target='PROJ" OR project = "OTHER',
                run_id="run_1",
                bug_cards=[_card()],
                ledger=ledger,
                client=jc,
                api_base="https://jira.example",
                token="tok",
            )

    # Linear HTTP 200 with GraphQL errors MUST fail cleanly (never insert empty remote_id).
    def err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errors": [{"message": "boom"}], "data": None})

    with build_http_client(transport=httpx.MockTransport(err_handler)) as lc:
        l_err = sync_bug_cards(
            provider="linear",
            project_id="proj_1",
            target="team_1",
            run_id="run_1",
            bug_cards=[_card()],
            ledger=ledger,
            client=lc,
            token="lin_tok",
        )
        assert l_err.results[0].action == "failed"
        assert l_err.errors
