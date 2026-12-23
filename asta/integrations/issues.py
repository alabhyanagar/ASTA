"""Deduplicated Jira, GitHub Issues, and Linear ticket sync from ASTA-306 BugCards (M4c, ASTA-406)."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from asta.integrations.ledger import PublishLedger
from asta.integrations.policy import (
    PublishPolicyError,
    request_with_retry,
    validate_api_base_url,
    validate_jira_project_key,
    validate_repo_slug,
    validate_report_base_url,
)
from asta.integrations.redaction import redact_outbound_text

IssueProvider = Literal["github", "jira", "linear"]

_SEVERITY_RANK = {"unknown": 0, "info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_MAX_JIRA_ADF_CHARS = 32_000
_NORM_WS_RE = re.compile(r"\s+")


class IssueSyncItemResult(BaseModel):
    """Sync result for a single BugCard."""

    bug_id: str
    fingerprint: str
    action: Literal["created", "updated", "skipped_closed", "skipped_severity", "dry_run", "failed"]
    remote_id: str | None = None
    remote_url: str | None = None
    detail: str = ""


class IssueSyncSummary(BaseModel):
    """Aggregate sync summary returned by ``sync_bug_cards``."""

    provider: IssueProvider
    target: str
    run_id: str
    dry_run: bool
    results: list[IssueSyncItemResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def bug_fingerprint(project_id: str, card: dict[str, Any]) -> str:
    """Run-independent deterministic fingerprint deduplicating the same bug across CI runs."""
    sig = str(card.get("signature") or "").strip()
    if not sig:
        parts = [
            str(card.get("category") or ""),
            str(card.get("rule_id") or ""),
            str(card.get("advisory_id") or ""),
            str(card.get("package_name") or ""),
            str(card.get("file_path") or ""),
            str(card.get("line") or ""),
            _NORM_WS_RE.sub(" ", str(card.get("title") or "").strip().lower()),
        ]
        sig = "|".join(parts)
    return hashlib.sha256(f"{project_id}:{sig}".encode()).hexdigest()[:16]


def _encode_github_repo(repo: str) -> str:
    safe = validate_repo_slug(repo)
    return "/".join(quote(part, safe="") for part in safe.split("/"))


def build_issue_payload_text(
    *,
    card: dict[str, Any],
    fingerprint: str,
    run_id: str,
    report_base_url: str | None = None,
    allow_loopback_http: bool = False,
    extra_canaries: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Build redacted ``(title, markdown_body)`` distinguishing deterministic evidence vs AI notes."""
    sev = redact_outbound_text(str(card.get("severity") or "unknown"), extra_canaries).upper()
    raw_title = redact_outbound_text(str(card.get("title") or "ASTA Bug"), extra_canaries)
    title = f"[ASTA][{sev}] {raw_title}"[:240]

    lines = [
        f"<!-- asta-bug:{fingerprint} -->",
        f"**Severity:** {sev} | **Category:** `{redact_outbound_text(str(card.get('category') or ''), extra_canaries)}` | **Run:** `{run_id}`",
        f"**Bug ID:** `{redact_outbound_text(str(card.get('bug_id') or ''), extra_canaries)}` | **Cluster:** `{redact_outbound_text(str(card.get('cluster_id') or ''), extra_canaries)}`",
    ]
    if card.get("file_path"):
        loc = str(card["file_path"])
        if card.get("line"):
            loc = f"{loc}:{card['line']}"
        lines.append(f"**Location:** `{redact_outbound_text(loc, extra_canaries)}`")
    if card.get("expected") is not None or card.get("actual") is not None:
        lines.extend(
            [
                "",
                "### Expected vs Actual",
                f"- **Expected:** {redact_outbound_text(str(card.get('expected') or 'N/A'), extra_canaries)}",
                f"- **Actual:** {redact_outbound_text(str(card.get('actual') or 'N/A'), extra_canaries)}",
            ]
        )
    steps = [
        f"{idx}. {redact_outbound_text(str(s), extra_canaries)}"
        for idx, s in enumerate(card.get("reproduction_steps") or [], start=1)
    ]
    if steps:
        lines.extend(["", "### Reproduction Steps", *steps])

    ev_refs = card.get("evidence_refs") or []
    if ev_refs:
        lines.extend(["", "### Evidence References (Deterministic)"])
        for ref in ev_refs:
            if not isinstance(ref, dict):
                continue
            aid = redact_outbound_text(str(ref.get("artifact_id") or ""), extra_canaries)
            sha = redact_outbound_text(str(ref.get("sha256") or ref.get("content_hash") or ""), extra_canaries)
            lines.append(f"- `{aid}`" + (f" (sha256: `{sha[:16]}...`)" if sha else ""))

    if report_base_url:
        safe_base = validate_report_base_url(report_base_url, allow_loopback_http=allow_loopback_http)
        lines.extend(["", f"Report Link: {safe_base}/{quote(run_id, safe='')}/report.html"])

    ai_exp = card.get("ai_explanation")
    if isinstance(ai_exp, dict) and ai_exp.get("summary"):
        lines.extend(
            [
                "",
                "### AI Explanation (Inferred — Non-Authoritative)",
                redact_outbound_text(str(ai_exp["summary"]), extra_canaries),
            ]
        )
    return title, "\n".join(lines) + "\n"


def _github_sync_one(
    *,
    client: httpx.Client,
    api_base: str,
    token: str,
    repo: str,
    project_id: str,
    run_id: str,
    bug_id: str,
    fp: str,
    title: str,
    body: str,
    ledger: PublishLedger,
    reopen: bool,
) -> IssueSyncItemResult:
    repo_path = _encode_github_repo(repo)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    label = f"asta-bug-{fp}"
    rec = ledger.get_record(
        project_id=project_id,
        kind="issue",
        provider="github",
        target_ref=repo,
        fingerprint=fp,
    )
    remote_num = rec.remote_id if rec else None
    remote_state = rec.remote_state if rec else None
    remote_url = rec.remote_url if rec else None

    if remote_num is not None:
        # Refresh remote state so externally closed tickets aren't overwritten silently.
        check_resp = request_with_retry(
            client,
            "GET",
            f"{api_base}/repos/{repo_path}/issues/{quote(remote_num, safe='')}",
            headers=headers,
        )
        if check_resp.status_code == 404:
            remote_num = None
        elif check_resp.status_code < 300:
            data = check_resp.json() or {}
            remote_state = str(data.get("state") or remote_state or "open")
            remote_url = data.get("html_url") or remote_url

    if remote_num is None:
        search_resp = request_with_retry(
            client,
            "GET",
            f"{api_base}/repos/{repo_path}/issues",
            headers=headers,
            params={"state": "all", "labels": label, "per_page": 20},
        )
        if search_resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"GitHub issue lookup returned HTTP {search_resp.status_code}.",
            )
        for item in search_resp.json() or []:
            if isinstance(item, dict) and not item.get("pull_request"):
                remote_num = str(item.get("number"))
                remote_state = str(item.get("state") or "open")
                remote_url = item.get("html_url")
                break

    if remote_num is not None:
        if (remote_state or "").lower() == "closed" and not reopen:
            ledger.upsert_record(
                project_id=project_id,
                kind="issue",
                provider="github",
                target_ref=repo,
                fingerprint=fp,
                remote_id=remote_num,
                remote_url=remote_url,
                remote_state="closed",
                last_run_id=run_id,
            )
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="skipped_closed",
                remote_id=remote_num,
                remote_url=remote_url,
                detail="Existing issue is closed; pass --reopen to reopen.",
            )
        patch_payload: dict[str, Any] = {"title": title, "body": body}
        if reopen:
            patch_payload["state"] = "open"
        resp = request_with_retry(
            client,
            "PATCH",
            f"{api_base}/repos/{repo_path}/issues/{quote(remote_num, safe='')}",
            headers=headers,
            json=patch_payload,
        )
        if resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"GitHub issue update returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        new_state = str(data.get("state") or "open")
        ledger.upsert_record(
            project_id=project_id,
            kind="issue",
            provider="github",
            target_ref=repo,
            fingerprint=fp,
            remote_id=remote_num,
            remote_url=data.get("html_url") or remote_url,
            remote_state=new_state,
            last_run_id=run_id,
        )
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="updated",
            remote_id=remote_num,
            remote_url=data.get("html_url") or remote_url,
        )

    resp = request_with_retry(
        client,
        "POST",
        f"{api_base}/repos/{repo_path}/issues",
        headers=headers,
        json={"title": title, "body": body, "labels": ["asta", label]},
    )
    if resp.status_code >= 300:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail=f"GitHub issue create returned HTTP {resp.status_code}.",
        )
    data = resp.json()
    num = str(data.get("number", ""))
    if not num:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail="GitHub issue create returned no issue number.",
        )
    ledger.upsert_record(
        project_id=project_id,
        kind="issue",
        provider="github",
        target_ref=repo,
        fingerprint=fp,
        remote_id=num,
        remote_url=data.get("html_url"),
        remote_state=str(data.get("state") or "open"),
        last_run_id=run_id,
    )
    return IssueSyncItemResult(
        bug_id=bug_id,
        fingerprint=fp,
        action="created",
        remote_id=num,
        remote_url=data.get("html_url"),
    )


def _jira_sync_one(
    *,
    client: httpx.Client,
    api_base: str,
    token: str,
    target_project: str,
    project_id: str,
    run_id: str,
    bug_id: str,
    fp: str,
    title: str,
    body: str,
    ledger: PublishLedger,
    reopen: bool,
) -> IssueSyncItemResult:
    safe_project = validate_jira_project_key(target_project)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    label = f"asta-bug-{fp}"
    rec = ledger.get_record(
        project_id=project_id,
        kind="issue",
        provider="jira",
        target_ref=safe_project,
        fingerprint=fp,
    )
    issue_key = rec.remote_id if rec else None
    remote_state = rec.remote_state if rec else None
    remote_url = rec.remote_url if rec else None

    if issue_key:
        chk = request_with_retry(
            client,
            "GET",
            f"{api_base}/rest/api/3/issue/{quote(issue_key, safe='')}",
            headers=headers,
            params={"fields": "status"},
        )
        if chk.status_code == 404:
            issue_key = None
        elif chk.status_code < 300:
            remote_state = str((((chk.json() or {}).get("fields") or {}).get("status") or {}).get("name") or remote_state or "open")

    if issue_key is None:
        search_resp = request_with_retry(
            client,
            "POST",
            f"{api_base}/rest/api/3/search/jql",
            headers=headers,
            json={
                "jql": f'project = "{safe_project}" AND labels = "{label}"',
                "maxResults": 5,
                "fields": ["summary", "status"],
            },
        )
        if search_resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"Jira search returned HTTP {search_resp.status_code}.",
            )
        issues = (search_resp.json() or {}).get("issues") or []
        if issues:
            first = issues[0]
            issue_key = str(first.get("key") or "")
            status_name = str(((first.get("fields") or {}).get("status") or {}).get("name") or "open")
            remote_state = status_name
            remote_url = f"{api_base}/browse/{quote(issue_key, safe='')}"

    truncated_body = body[:_MAX_JIRA_ADF_CHARS]
    adf_doc = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": truncated_body}],
            }
        ],
    }

    if issue_key:
        is_closed = (remote_state or "").lower() in {"done", "closed", "resolved"}
        if is_closed and not reopen:
            ledger.upsert_record(
                project_id=project_id,
                kind="issue",
                provider="jira",
                target_ref=safe_project,
                fingerprint=fp,
                remote_id=issue_key,
                remote_url=remote_url,
                remote_state=remote_state,
                last_run_id=run_id,
            )
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="skipped_closed",
                remote_id=issue_key,
                remote_url=remote_url,
                detail="Existing Jira issue is closed; pass --reopen to reopen.",
            )
        resp = request_with_retry(
            client,
            "PUT",
            f"{api_base}/rest/api/3/issue/{quote(issue_key, safe='')}",
            headers=headers,
            json={"fields": {"summary": title, "description": adf_doc}},
        )
        if resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"Jira update returned HTTP {resp.status_code}.",
            )
        detail = ""
        if is_closed and reopen:
            detail = "Updated content; Jira workflow status transition must be applied in Jira."
        ledger.upsert_record(
            project_id=project_id,
            kind="issue",
            provider="jira",
            target_ref=safe_project,
            fingerprint=fp,
            remote_id=issue_key,
            remote_url=remote_url or f"{api_base}/browse/{quote(issue_key, safe='')}",
            remote_state=remote_state or "open",
            last_run_id=run_id,
        )
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="updated",
            remote_id=issue_key,
            remote_url=remote_url or f"{api_base}/browse/{quote(issue_key, safe='')}",
            detail=detail,
        )

    resp = request_with_retry(
        client,
        "POST",
        f"{api_base}/rest/api/3/issue",
        headers=headers,
        json={
            "fields": {
                "project": {"key": safe_project},
                "issuetype": {"name": "Bug"},
                "summary": title,
                "description": adf_doc,
                "labels": ["asta", label],
            }
        },
    )
    if resp.status_code >= 300:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail=f"Jira create returned HTTP {resp.status_code}.",
        )
    data = resp.json()
    key = str(data.get("key") or data.get("id") or "")
    if not key:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail="Jira create returned no issue key.",
        )
    url = f"{api_base}/browse/{quote(key, safe='')}"
    ledger.upsert_record(
        project_id=project_id,
        kind="issue",
        provider="jira",
        target_ref=safe_project,
        fingerprint=fp,
        remote_id=key,
        remote_url=url,
        remote_state="open",
        last_run_id=run_id,
    )
    return IssueSyncItemResult(
        bug_id=bug_id,
        fingerprint=fp,
        action="created",
        remote_id=key,
        remote_url=url,
    )


def _linear_sync_one(
    *,
    client: httpx.Client,
    api_base: str,
    token: str,
    team_id: str,
    project_id: str,
    run_id: str,
    bug_id: str,
    fp: str,
    title: str,
    body: str,
    ledger: PublishLedger,
    reopen: bool,
) -> IssueSyncItemResult:
    headers = {"Authorization": token, "Content-Type": "application/json"}
    marker = f"asta-bug:{fp}"
    rec = ledger.get_record(
        project_id=project_id,
        kind="issue",
        provider="linear",
        target_ref=team_id,
        fingerprint=fp,
    )
    remote_id = rec.remote_id if rec else None
    remote_state = rec.remote_state if rec else None
    remote_url = rec.remote_url if rec else None

    if remote_id:
        chk_query = "query($id: String!) { issue(id: $id) { id url state { type } } }"
        chk_resp = request_with_retry(
            client,
            "POST",
            api_base,
            headers=headers,
            json={"query": chk_query, "variables": {"id": remote_id}},
        )
        if chk_resp.status_code < 300:
            chk_json = chk_resp.json() or {}
            if not chk_json.get("errors"):
                chk_issue = (chk_json.get("data") or {}).get("issue")
                if chk_issue is None:
                    remote_id = None
                else:
                    remote_url = chk_issue.get("url") or remote_url
                    remote_state = str(((chk_issue.get("state") or {}).get("type")) or remote_state or "open")

    if remote_id is None:
        query = (
            "query($teamId: ID!, $marker: String!) { "
            "issues(filter: { team: { id: { eq: $teamId } }, description: { contains: $marker } }, first: 5) { "
            "nodes { id url state { type name } } } }"
        )
        search_resp = request_with_retry(
            client,
            "POST",
            api_base,
            headers=headers,
            json={"query": query, "variables": {"teamId": team_id, "marker": marker}},
        )
        if search_resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"Linear lookup returned HTTP {search_resp.status_code}.",
            )
        search_json = search_resp.json() or {}
        if search_json.get("errors"):
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail="Linear lookup returned GraphQL errors.",
            )
        nodes = ((search_json.get("data") or {}).get("issues") or {}).get("nodes") or []
        if nodes:
            node = nodes[0]
            remote_id = str(node.get("id") or "")
            remote_url = node.get("url")
            remote_state = str(((node.get("state") or {}).get("type")) or "open")

    if remote_id:
        is_closed = (remote_state or "").lower() in {"completed", "canceled", "closed"}
        if is_closed and not reopen:
            ledger.upsert_record(
                project_id=project_id,
                kind="issue",
                provider="linear",
                target_ref=team_id,
                fingerprint=fp,
                remote_id=remote_id,
                remote_url=remote_url,
                remote_state=remote_state,
                last_run_id=run_id,
            )
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="skipped_closed",
                remote_id=remote_id,
                remote_url=remote_url,
                detail="Existing Linear issue is closed; pass --reopen to reopen.",
            )
        mutation = (
            "mutation($id: String!, $title: String!, $desc: String!) { "
            "issueUpdate(id: $id, input: { title: $title, description: $desc }) { "
            "success issue { id url state { type } } } }"
        )
        resp = request_with_retry(
            client,
            "POST",
            api_base,
            headers=headers,
            json={"query": mutation, "variables": {"id": remote_id, "title": title, "desc": body}},
        )
        if resp.status_code >= 300:
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail=f"Linear update returned HTTP {resp.status_code}.",
            )
        resp_json = resp.json() or {}
        upd = (resp_json.get("data") or {}).get("issueUpdate") or {}
        issue = upd.get("issue") or {}
        if resp_json.get("errors") or upd.get("success") is False or not issue.get("id"):
            return IssueSyncItemResult(
                bug_id=bug_id,
                fingerprint=fp,
                action="failed",
                detail="Linear update failed or returned GraphQL errors.",
            )
        detail = "Updated content; Linear workflow state transition must be applied in Linear." if is_closed and reopen else ""
        ledger.upsert_record(
            project_id=project_id,
            kind="issue",
            provider="linear",
            target_ref=team_id,
            fingerprint=fp,
            remote_id=str(issue["id"]),
            remote_url=issue.get("url") or remote_url,
            remote_state=str(((issue.get("state") or {}).get("type")) or remote_state or "open"),
            last_run_id=run_id,
        )
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="updated",
            remote_id=str(issue["id"]),
            remote_url=issue.get("url") or remote_url,
            detail=detail,
        )

    mutation = (
        "mutation($teamId: String!, $title: String!, $desc: String!) { "
        "issueCreate(input: { teamId: $teamId, title: $title, description: $desc }) { "
        "success issue { id url state { type } } } }"
    )
    resp = request_with_retry(
        client,
        "POST",
        api_base,
        headers=headers,
        json={"query": mutation, "variables": {"teamId": team_id, "title": title, "desc": body}},
    )
    if resp.status_code >= 300:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail=f"Linear create returned HTTP {resp.status_code}.",
        )
    resp_json = resp.json() or {}
    created = (resp_json.get("data") or {}).get("issueCreate") or {}
    issue = created.get("issue") or {}
    rid = str(issue.get("id") or "")
    if resp_json.get("errors") or created.get("success") is False or not rid:
        return IssueSyncItemResult(
            bug_id=bug_id,
            fingerprint=fp,
            action="failed",
            detail="Linear create failed or returned GraphQL errors.",
        )
    ledger.upsert_record(
        project_id=project_id,
        kind="issue",
        provider="linear",
        target_ref=team_id,
        fingerprint=fp,
        remote_id=rid,
        remote_url=issue.get("url"),
        remote_state=str(((issue.get("state") or {}).get("type")) or "unstarted"),
        last_run_id=run_id,
    )
    return IssueSyncItemResult(
        bug_id=bug_id,
        fingerprint=fp,
        action="created",
        remote_id=rid,
        remote_url=issue.get("url"),
    )


def sync_bug_cards(
    *,
    provider: IssueProvider,
    project_id: str,
    target: str,
    run_id: str,
    bug_cards: list[dict[str, Any]],
    ledger: PublishLedger,
    client: httpx.Client | None = None,
    api_base: str | None = None,
    token: str | None = None,
    min_severity: str = "low",
    reopen: bool = False,
    report_base_url: str | None = None,
    dry_run: bool = False,
    allow_loopback_http: bool = False,
    extra_canaries: tuple[str, ...] = (),
) -> IssueSyncSummary:
    """Create or update deduplicated bug tickets across GitHub Issues, Jira, or Linear."""
    safe_report_base = (
        validate_report_base_url(report_base_url, allow_loopback_http=allow_loopback_http)
        if report_base_url
        else None
    )
    summary = IssueSyncSummary(
        provider=provider,
        target=target,
        run_id=run_id,
        dry_run=dry_run,
    )
    min_rank = _SEVERITY_RANK.get(min_severity.lower(), 1)

    validated_base: str | None = None
    if not dry_run:
        if client is None or not token:
            raise PublishPolicyError("HTTP client and resolved token are required when dry_run=False.")
        defaults = {
            "github": "https://api.github.com",
            "linear": "https://api.linear.app/graphql",
        }
        raw_base = api_base or defaults.get(provider)
        if not raw_base:
            raise PublishPolicyError("Jira requires an explicit --api-base or [integrations].jira_base_url.")
        validated_base = validate_api_base_url(raw_base, allow_loopback_http=allow_loopback_http)

    for card in bug_cards:
        if not isinstance(card, dict):
            continue
        bug_id = str(card.get("bug_id") or "unknown")
        fp = bug_fingerprint(project_id, card)
        sev_rank = _SEVERITY_RANK.get(str(card.get("severity") or "unknown").lower(), 0)
        if sev_rank < min_rank:
            summary.results.append(
                IssueSyncItemResult(
                    bug_id=bug_id,
                    fingerprint=fp,
                    action="skipped_severity",
                    detail=f"Below minimum severity '{min_severity}'.",
                )
            )
            continue

        title, body = build_issue_payload_text(
            card=card,
            fingerprint=fp,
            run_id=run_id,
            report_base_url=safe_report_base,
            allow_loopback_http=allow_loopback_http,
            extra_canaries=extra_canaries,
        )
        if dry_run:
            summary.results.append(
                IssueSyncItemResult(bug_id=bug_id, fingerprint=fp, action="dry_run", detail=title)
            )
            continue

        assert client is not None and token is not None and validated_base is not None
        if provider == "github":
            res = _github_sync_one(
                client=client,
                api_base=validated_base,
                token=token,
                repo=target,
                project_id=project_id,
                run_id=run_id,
                bug_id=bug_id,
                fp=fp,
                title=title,
                body=body,
                ledger=ledger,
                reopen=reopen,
            )
        elif provider == "jira":
            res = _jira_sync_one(
                client=client,
                api_base=validated_base,
                token=token,
                target_project=target,
                project_id=project_id,
                run_id=run_id,
                bug_id=bug_id,
                fp=fp,
                title=title,
                body=body,
                ledger=ledger,
                reopen=reopen,
            )
        else:
            res = _linear_sync_one(
                client=client,
                api_base=validated_base,
                token=token,
                team_id=target,
                project_id=project_id,
                run_id=run_id,
                bug_id=bug_id,
                fp=fp,
                title=title,
                body=body,
                ledger=ledger,
                reopen=reopen,
            )
        summary.results.append(res)
        if res.action == "failed":
            summary.errors.append(res.detail)

    return summary
