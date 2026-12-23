"""Offline MockTransport contract tests for GitHub/GitLab PR publishing (ASTA-405)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from asta.integrations.git_pr import publish_pr_feedback
from asta.integrations.ledger import PublishLedger
from asta.integrations.policy import build_http_client


def test_github_pr_comment_dedup_annotations_status_and_429_retry(tmp_path: Path) -> None:
    calls: list[tuple[str, str, str]] = []
    comments: list[dict] = []
    attempt_429 = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8") if request.content else ""
        calls.append((request.method, str(request.url), body))
        if request.method == "GET" and request.url.path.endswith("/issues/7/comments"):
            return httpx.Response(200, json=comments)
        if request.method == "POST" and request.url.path.endswith("/issues/7/comments"):
            attempt_429["count"] += 1
            if attempt_429["count"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            payload = json.loads(body)
            item = {"id": 101, "body": payload["body"], "html_url": "https://github.com/o/r/pull/7#c101"}
            comments.append(item)
            return httpx.Response(201, json=item)
        if request.method == "PATCH" and request.url.path.endswith("/issues/comments/101"):
            payload = json.loads(body)
            comments[0]["body"] = payload["body"]
            return httpx.Response(200, json=comments[0])
        if request.method == "POST" and request.url.path.endswith("/pulls/7/comments"):
            return httpx.Response(201, json={"id": 202, "html_url": "https://github.com/o/r/pull/7#r202"})
        if request.method == "POST" and "/statuses/" in request.url.path:
            return httpx.Response(201, json={"id": 303, "url": "https://api.github.com/statuses/303"})
        return httpx.Response(404)

    ledger = PublishLedger(tmp_path / "asta.db")
    cards = [
        {"bug_id": "bug_1", "title": "Boom", "severity": "high", "file_path": "src/a.py", "line": 12, "reproduction_steps": ["Run pytest"]},
        {"bug_id": "bug_2", "title": "Escape", "severity": "low", "file_path": "../secret.py", "line": 1},
    ]

    with build_http_client(transport=httpx.MockTransport(handler)) as client:
        first = publish_pr_feedback(
            provider="github",
            project_id="proj_1",
            repo="o/r",
            pr_number=7,
            run_id="run_1",
            verdict="Failures found",
            summary_markdown="## Summary\nBearer secret_tok_999 failed",
            ledger=ledger,
            client=client,
            token="ghp_test",
            commit_sha="abc1234",
            bug_cards=cards,
            post_annotations=True,
            post_status_gate=True,
        )
        assert not first.errors
        assert first.results[0].action == "created"
        assert "secret_tok_999" not in comments[0]["body"]
        assert "[REDACTED]" in comments[0]["body"]
        assert any(r.kind == "inline_annotation" and r.action == "created" for r in first.results)
        assert any(r.kind == "inline_annotation" and r.action == "skipped" for r in first.results)
        assert any(r.kind == "commit_status" and r.detail == "failure" for r in first.results)

        # Second run updates existing comment instead of creating duplicate.
        second = publish_pr_feedback(
            provider="github",
            project_id="proj_1",
            repo="o/r",
            pr_number=7,
            run_id="run_2",
            verdict="Passed in tested scope",
            summary_markdown="## Summary\nAll good",
            ledger=ledger,
            client=client,
            token="ghp_test",
            commit_sha="def4567",
            post_status_gate=True,
        )
        assert second.results[0].action == "updated"
        assert len(comments) == 1
        assert any(r.kind == "commit_status" and r.detail == "success" for r in second.results)


def test_gitlab_mr_note_dedup_and_redirect_not_followed(tmp_path: Path) -> None:
    notes: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/notes"):
            return httpx.Response(200, json=notes)
        if request.method == "POST" and request.url.path.endswith("/notes"):
            payload = json.loads(request.content.decode("utf-8"))
            note = {"id": 55, "body": payload["body"]}
            notes.append(note)
            return httpx.Response(201, json=note)
        if request.method == "PUT" and request.url.path.endswith("/notes/55"):
            payload = json.loads(request.content.decode("utf-8"))
            notes[0]["body"] = payload["body"]
            return httpx.Response(200, json=notes[0])
        if request.method == "POST" and "/statuses/" in request.url.path:
            return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        return httpx.Response(404)

    ledger = PublishLedger(tmp_path / "asta.db")
    with build_http_client(transport=httpx.MockTransport(handler)) as client:
        r1 = publish_pr_feedback(
            provider="gitlab",
            project_id="proj_gl",
            repo="group/proj",
            pr_number=9,
            run_id="run_1",
            verdict="Failures found",
            summary_markdown="MR failed",
            ledger=ledger,
            client=client,
            token="gl_tok",
            commit_sha="1234567",
            post_status_gate=True,
        )
        assert r1.results[0].action == "created"
        # 302 must NOT be followed (recorded as failed instead of leaking token).
        assert any(r.kind == "commit_status" and r.action == "failed" for r in r1.results)

        r2 = publish_pr_feedback(
            provider="gitlab",
            project_id="proj_gl",
            repo="group/proj",
            pr_number=9,
            run_id="run_2",
            verdict="Passed in tested scope",
            summary_markdown="MR passed",
            ledger=ledger,
            client=client,
            token="gl_tok",
        )
        assert r2.results[0].action == "updated"
        assert len(notes) == 1


def test_github_pagination_404_fallback_and_inline_annotation_dedup(tmp_path: Path) -> None:
    from asta.integrations.git_pr import pr_summary_marker

    marker = pr_summary_marker("proj_pg", "o/r#42")
    page1_comments = [{"id": i, "body": f"noise {i}"} for i in range(1, 101)]
    page2_comments = [{"id": 500, "body": f"{marker}\nold body"}]
    post_calls: list[str] = []
    inline_posts: list[str] = []
    deleted_500 = {"flag": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/issues/42/comments"):
            page = request.url.params.get("page")
            if page == "2":
                if deleted_500["flag"]:
                    return httpx.Response(200, json=[])
                return httpx.Response(200, json=page2_comments)
            return httpx.Response(
                200,
                json=page1_comments,
                headers={
                    "Link": '<https://api.github.com/repos/o/r/issues/42/comments?page=2>; rel="next"'
                },
            )
        if request.method == "PATCH" and request.url.path.endswith("/issues/comments/500"):
            if deleted_500["flag"]:
                return httpx.Response(404)
            return httpx.Response(200, json={"id": 500, "html_url": "https://github.com/o/r/pull/42#c500"})
        if request.method == "POST" and request.url.path.endswith("/issues/42/comments"):
            post_calls.append(str(request.url))
            return httpx.Response(201, json={"id": 600, "html_url": "https://github.com/o/r/pull/42#c600"})
        if request.method == "POST" and request.url.path.endswith("/pulls/42/comments"):
            inline_posts.append(request.content.decode("utf-8"))
            return httpx.Response(201, json={"id": 700 + len(inline_posts), "html_url": "https://github.com/o/r/pull/42#r700"})
        return httpx.Response(404)

    ledger = PublishLedger(tmp_path / "asta.db")
    cards = [
        {"bug_id": "b1", "title": "Null deref", "severity": "high", "file_path": "src/mod.py", "line": 10},
    ]

    with build_http_client(transport=httpx.MockTransport(handler)) as client:
        # First call finds marker on page 2 (>100 comments), updates comment 500, posts inline annotation.
        r1 = publish_pr_feedback(
            provider="github",
            project_id="proj_pg",
            repo="o/r",
            pr_number=42,
            run_id="run_1",
            verdict="Failures found",
            summary_markdown="Summary 1",
            ledger=ledger,
            client=client,
            token="ghp_test",
            commit_sha="abc1234",
            bug_cards=cards,
            post_annotations=True,
        )
        assert r1.results[0].action == "updated"
        assert r1.results[0].remote_id == "500"
        assert len(post_calls) == 0
        assert len(inline_posts) == 1

        # Simulate remote deletion of comment 500 + re-run: PATCH 404 -> re-scan -> POST new comment 600;
        # inline annotation is deduplicated via ledger and NOT re-POSTed.
        deleted_500["flag"] = True
        r2 = publish_pr_feedback(
            provider="github",
            project_id="proj_pg",
            repo="o/r",
            pr_number=42,
            run_id="run_2",
            verdict="Failures found",
            summary_markdown="Summary 2",
            ledger=ledger,
            client=client,
            token="ghp_test",
            commit_sha="abc1234",
            bug_cards=cards,
            post_annotations=True,
        )
        assert r2.results[0].action == "created"
        assert r2.results[0].remote_id == "600"
        assert len(post_calls) == 1
        assert len(inline_posts) == 1
        ann_res = [r for r in r2.results if r.kind == "inline_annotation"]
        assert len(ann_res) == 1 and ann_res[0].action == "skipped"
