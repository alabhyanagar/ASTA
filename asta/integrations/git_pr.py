"""GitHub & GitLab PR comments, inline annotations, and status gates (M4c, ASTA-405)."""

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
    validate_commit_sha,
    validate_repo_slug,
    validate_report_base_url,
)
from asta.integrations.redaction import redact_outbound_text, sanitize_repo_rel_path

PrProvider = Literal["github", "gitlab"]
_MAX_SCAN_PAGES = 10
_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class InlineAnnotation(BaseModel):
    """One file/line PR annotation generated from a BugCard or finding."""

    file_path: str
    line: int = Field(ge=1)
    title: str
    body: str
    severity: str = "unknown"


class PrActionResult(BaseModel):
    """Outcome for one PR publish sub-action (comment, annotation, or status gate)."""

    kind: Literal["pr_comment", "inline_annotation", "commit_status"]
    action: Literal["created", "updated", "dry_run", "skipped", "failed"]
    remote_id: str | None = None
    remote_url: str | None = None
    detail: str = ""


class PrPublishSummary(BaseModel):
    """Aggregate outcome returned by ``publish_pr_feedback``."""

    provider: PrProvider
    target: str
    pr_number: int
    run_id: str
    dry_run: bool
    marker: str
    results: list[PrActionResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def pr_summary_marker(project_id: str, target_ref: str) -> str:
    """Return a deterministic hidden HTML comment marker for PR comment deduplication."""
    digest = hashlib.sha256(f"{project_id}:{target_ref}".encode()).hexdigest()[:12]
    return f"<!-- asta-pr-summary:project={project_id}:target={digest} -->"


def _annotation_fingerprint(repo: str, pr_number: int, ann: InlineAnnotation) -> str:
    return hashlib.sha256(f"{repo}#{pr_number}:{ann.file_path}:{ann.line}:{ann.title}".encode()).hexdigest()[:16]


def _encode_github_repo(repo: str) -> str:
    safe = validate_repo_slug(repo)
    return "/".join(quote(part, safe="") for part in safe.split("/"))


def verdict_to_status_state(verdict: str, *, provider: PrProvider) -> str:
    """Map deterministic ASTA verdicts onto GitHub or GitLab commit status states."""
    v = (verdict or "").strip()
    if provider == "github":
        if v == "Passed in tested scope":
            return "success"
        if v == "Failures found":
            return "failure"
        if v == "Unreliable results":
            return "pending"
        return "error"
    if v == "Passed in tested scope":
        return "success"
    if v == "Failures found":
        return "failed"
    if v == "Unreliable results":
        return "pending"
    return "canceled"


def build_pr_comment_markdown(
    *,
    summary_markdown: str,
    marker: str,
    report_base_url: str | None = None,
    run_id: str,
    allow_loopback_http: bool = False,
    extra_canaries: tuple[str, ...] = (),
) -> str:
    """Build a redacted, marker-tagged PR comment body."""
    body = redact_outbound_text(summary_markdown, extra_canaries=extra_canaries).strip()
    lines = [marker, body]
    if report_base_url:
        safe_url = validate_report_base_url(report_base_url, allow_loopback_http=allow_loopback_http)
        lines.extend(["", f"Report: {safe_url}/{quote(run_id, safe='')}/report.html"])
    return "\n".join(lines) + "\n"


def extract_inline_annotations(
    bug_cards: list[dict[str, Any]],
    *,
    extra_canaries: tuple[str, ...] = (),
    max_annotations: int = 20,
) -> tuple[list[InlineAnnotation], int]:
    """Extract safe repo-relative file/line annotations from BugCards; count skipped."""
    annotations: list[InlineAnnotation] = []
    skipped = 0
    for card in bug_cards:
        if not isinstance(card, dict):
            skipped += 1
            continue
        safe_path = sanitize_repo_rel_path(card.get("file_path"))
        line = card.get("line")
        if safe_path is None or not isinstance(line, int) or isinstance(line, bool) or line < 1:
            skipped += 1
            continue
        if len(annotations) >= max_annotations:
            skipped += 1
            continue
        title = redact_outbound_text(str(card.get("title") or "ASTA Finding"), extra_canaries)
        severity = redact_outbound_text(str(card.get("severity") or "unknown"), extra_canaries)
        steps = [
            f"- {redact_outbound_text(str(s), extra_canaries)}"
            for s in (card.get("reproduction_steps") or [])[:5]
        ]
        parts = [f"**[{severity.upper()}] {title}** (`{card.get('bug_id', '')}`)"]
        if card.get("expected") is not None or card.get("actual") is not None:
            parts.append(
                f"Expected: `{redact_outbound_text(str(card.get('expected') or ''), extra_canaries)}` | "
                f"Actual: `{redact_outbound_text(str(card.get('actual') or ''), extra_canaries)}`"
            )
        if steps:
            parts.append("Repro:\n" + "\n".join(steps))
        ai_exp = card.get("ai_explanation")
        if isinstance(ai_exp, dict) and ai_exp.get("summary"):
            parts.append(
                "_AI Explanation (Inferred — Non-Authoritative):_ "
                + redact_outbound_text(str(ai_exp["summary"]), extra_canaries)
            )
        annotations.append(
            InlineAnnotation(
                file_path=safe_path,
                line=line,
                title=title,
                body="\n\n".join(parts),
                severity=severity,
            )
        )
    return annotations, skipped


class GitHubPrPublisher:
    """Publishes deduplicated comments, annotations, and commit statuses to GitHub REST API."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        api_base: str,
        token: str,
        ledger: PublishLedger,
        allow_loopback_http: bool = False,
    ) -> None:
        self.client = client
        self.api_base = validate_api_base_url(api_base, allow_loopback_http=allow_loopback_http)
        self.token = token
        self.ledger = ledger

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _find_comment_by_marker(self, repo_path: str, pr_number: int, marker: str) -> tuple[str | None, str | None]:
        next_url: str | None = f"{self.api_base}/repos/{repo_path}/issues/{pr_number}/comments"
        params: dict[str, Any] | None = {"per_page": 100}
        for _ in range(_MAX_SCAN_PAGES):
            if not next_url:
                break
            if not next_url.startswith(f"{self.api_base}/"):
                break
            resp = request_with_retry(self.client, "GET", next_url, headers=self._headers(), params=params)
            params = None
            if resp.status_code >= 300:
                return None, f"GitHub list comments returned HTTP {resp.status_code}."
            for item in resp.json() or []:
                if isinstance(item, dict) and marker in str(item.get("body") or ""):
                    return str(item.get("id")), None
            link_hdr = resp.headers.get("Link") or ""
            match = _NEXT_LINK_RE.search(link_hdr)
            next_url = match.group(1) if match else None
        return None, None

    def upsert_pr_comment(
        self,
        *,
        project_id: str,
        repo: str,
        pr_number: int,
        markdown: str,
        marker: str,
        run_id: str,
    ) -> PrActionResult:
        repo_path = _encode_github_repo(repo)
        target_ref = f"{repo}#{pr_number}"
        existing = self.ledger.get_record(
            project_id=project_id,
            kind="pr_comment",
            provider="github",
            target_ref=target_ref,
            fingerprint=marker,
        )
        remote_comment_id: str | None = existing.remote_id if existing else None

        if remote_comment_id is None:
            remote_comment_id, err = self._find_comment_by_marker(repo_path, pr_number, marker)
            if err:
                return PrActionResult(kind="pr_comment", action="failed", detail=err)

        if remote_comment_id:
            resp = request_with_retry(
                self.client,
                "PATCH",
                f"{self.api_base}/repos/{repo_path}/issues/comments/{quote(remote_comment_id, safe='')}",
                headers=self._headers(),
                json={"body": markdown},
            )
            if resp.status_code == 404:
                # Comment deleted remotely: re-scan marker or fall through to POST.
                remote_comment_id, err = self._find_comment_by_marker(repo_path, pr_number, marker)
                if err:
                    return PrActionResult(kind="pr_comment", action="failed", detail=err)
                if remote_comment_id:
                    resp = request_with_retry(
                        self.client,
                        "PATCH",
                        f"{self.api_base}/repos/{repo_path}/issues/comments/{quote(remote_comment_id, safe='')}",
                        headers=self._headers(),
                        json={"body": markdown},
                    )
            if remote_comment_id and resp.status_code < 300:
                data = resp.json()
                cid = str(data.get("id", remote_comment_id))
                self.ledger.upsert_record(
                    project_id=project_id,
                    kind="pr_comment",
                    provider="github",
                    target_ref=target_ref,
                    fingerprint=marker,
                    remote_id=cid,
                    remote_url=data.get("html_url"),
                    remote_state="open",
                    last_run_id=run_id,
                )
                return PrActionResult(
                    kind="pr_comment",
                    action="updated",
                    remote_id=cid,
                    remote_url=data.get("html_url"),
                )
            if remote_comment_id and resp.status_code != 404:
                return PrActionResult(
                    kind="pr_comment",
                    action="failed",
                    detail=f"GitHub update comment returned HTTP {resp.status_code}.",
                )

        resp = request_with_retry(
            self.client,
            "POST",
            f"{self.api_base}/repos/{repo_path}/issues/{pr_number}/comments",
            headers=self._headers(),
            json={"body": markdown},
        )
        if resp.status_code >= 300:
            return PrActionResult(
                kind="pr_comment",
                action="failed",
                detail=f"GitHub create comment returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        cid = str(data.get("id", ""))
        self.ledger.upsert_record(
            project_id=project_id,
            kind="pr_comment",
            provider="github",
            target_ref=target_ref,
            fingerprint=marker,
            remote_id=cid,
            remote_url=data.get("html_url"),
            remote_state="open",
            last_run_id=run_id,
        )
        return PrActionResult(
            kind="pr_comment",
            action="created",
            remote_id=cid,
            remote_url=data.get("html_url"),
        )

    def post_inline_annotations(
        self,
        *,
        project_id: str = "",
        repo: str,
        pr_number: int,
        commit_sha: str,
        run_id: str = "",
        annotations: list[InlineAnnotation],
    ) -> list[PrActionResult]:
        repo_path = _encode_github_repo(repo)
        safe_sha = validate_commit_sha(commit_sha)
        target_ref = f"{repo}#{pr_number}"
        results: list[PrActionResult] = []
        for ann in annotations:
            fp = _annotation_fingerprint(repo, pr_number, ann)
            if project_id:
                existing = self.ledger.get_record(
                    project_id=project_id,
                    kind="inline_annotation",
                    provider="github",
                    target_ref=target_ref,
                    fingerprint=fp,
                )
                if existing is not None:
                    results.append(
                        PrActionResult(
                            kind="inline_annotation",
                            action="skipped",
                            remote_id=existing.remote_id,
                            remote_url=existing.remote_url,
                            detail=f"{ann.file_path}:{ann.line} already posted.",
                        )
                    )
                    continue
            resp = request_with_retry(
                self.client,
                "POST",
                f"{self.api_base}/repos/{repo_path}/pulls/{pr_number}/comments",
                headers=self._headers(),
                json={
                    "body": ann.body,
                    "commit_id": safe_sha,
                    "path": ann.file_path,
                    "line": ann.line,
                    "side": "RIGHT",
                },
            )
            if resp.status_code == 422:
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="skipped",
                        detail=f"Line {ann.file_path}:{ann.line} outside PR diff.",
                    )
                )
            elif resp.status_code >= 300:
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="failed",
                        detail=f"GitHub inline comment returned HTTP {resp.status_code}.",
                    )
                )
            else:
                data = resp.json()
                aid = str(data.get("id", ""))
                if project_id and aid:
                    self.ledger.upsert_record(
                        project_id=project_id,
                        kind="inline_annotation",
                        provider="github",
                        target_ref=target_ref,
                        fingerprint=fp,
                        remote_id=aid,
                        remote_url=data.get("html_url"),
                        remote_state="open",
                        last_run_id=run_id,
                    )
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="created",
                        remote_id=aid,
                        remote_url=data.get("html_url"),
                        detail=f"{ann.file_path}:{ann.line}",
                    )
                )
        return results

    def set_commit_status(
        self,
        *,
        project_id: str,
        repo: str,
        commit_sha: str,
        verdict: str,
        run_id: str,
        context: str = "asta/deterministic-tests",
        target_url: str | None = None,
    ) -> PrActionResult:
        repo_path = _encode_github_repo(repo)
        safe_sha = validate_commit_sha(commit_sha)
        state = verdict_to_status_state(verdict, provider="github")
        description = redact_outbound_text(f"ASTA ({run_id}): {verdict}")[:140]
        payload: dict[str, Any] = {
            "state": state,
            "context": context,
            "description": description,
        }
        if target_url:
            payload["target_url"] = target_url
        resp = request_with_retry(
            self.client,
            "POST",
            f"{self.api_base}/repos/{repo_path}/statuses/{quote(safe_sha, safe='')}",
            headers=self._headers(),
            json=payload,
        )
        if resp.status_code >= 300:
            return PrActionResult(
                kind="commit_status",
                action="failed",
                detail=f"GitHub commit status returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        self.ledger.upsert_record(
            project_id=project_id,
            kind="commit_status",
            provider="github",
            target_ref=f"{repo}@{safe_sha}",
            fingerprint=context,
            remote_id=str(data.get("id", safe_sha)),
            remote_url=data.get("url"),
            remote_state=state,
            last_run_id=run_id,
        )
        return PrActionResult(
            kind="commit_status",
            action="created",
            remote_id=str(data.get("id", safe_sha)),
            remote_url=data.get("url"),
            detail=state,
        )


class GitLabPrPublisher:
    """Publishes deduplicated notes, discussions, and commit statuses to GitLab REST API v4."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        api_base: str,
        token: str,
        ledger: PublishLedger,
        allow_loopback_http: bool = False,
    ) -> None:
        self.client = client
        self.api_base = validate_api_base_url(api_base, allow_loopback_http=allow_loopback_http)
        self.token = token
        self.ledger = ledger

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.token}

    def _find_note_by_marker(self, encoded_repo: str, pr_number: int, marker: str) -> tuple[str | None, str | None]:
        page = 1
        for _ in range(_MAX_SCAN_PAGES):
            resp = request_with_retry(
                self.client,
                "GET",
                f"{self.api_base}/projects/{encoded_repo}/merge_requests/{pr_number}/notes",
                headers=self._headers(),
                params={"per_page": 100, "page": page},
            )
            if resp.status_code >= 300:
                return None, f"GitLab list notes returned HTTP {resp.status_code}."
            for item in resp.json() or []:
                if isinstance(item, dict) and marker in str(item.get("body") or ""):
                    return str(item.get("id")), None
            next_page = (resp.headers.get("X-Next-Page") or "").strip()
            if not next_page or not next_page.isdigit():
                break
            page = int(next_page)
        return None, None

    def upsert_pr_comment(
        self,
        *,
        project_id: str,
        repo: str,
        pr_number: int,
        markdown: str,
        marker: str,
        run_id: str,
    ) -> PrActionResult:
        safe_repo = validate_repo_slug(repo)
        encoded = quote(safe_repo, safe="")
        target_ref = f"{safe_repo}!{pr_number}"
        existing = self.ledger.get_record(
            project_id=project_id,
            kind="pr_comment",
            provider="gitlab",
            target_ref=target_ref,
            fingerprint=marker,
        )
        note_id: str | None = existing.remote_id if existing else None

        if note_id is None:
            note_id, err = self._find_note_by_marker(encoded, pr_number, marker)
            if err:
                return PrActionResult(kind="pr_comment", action="failed", detail=err)

        if note_id:
            resp = request_with_retry(
                self.client,
                "PUT",
                f"{self.api_base}/projects/{encoded}/merge_requests/{pr_number}/notes/{quote(note_id, safe='')}",
                headers=self._headers(),
                json={"body": markdown},
            )
            if resp.status_code == 404:
                note_id, err = self._find_note_by_marker(encoded, pr_number, marker)
                if err:
                    return PrActionResult(kind="pr_comment", action="failed", detail=err)
                if note_id:
                    resp = request_with_retry(
                        self.client,
                        "PUT",
                        f"{self.api_base}/projects/{encoded}/merge_requests/{pr_number}/notes/{quote(note_id, safe='')}",
                        headers=self._headers(),
                        json={"body": markdown},
                    )
            if note_id and resp.status_code < 300:
                data = resp.json()
                nid = str(data.get("id", note_id))
                self.ledger.upsert_record(
                    project_id=project_id,
                    kind="pr_comment",
                    provider="gitlab",
                    target_ref=target_ref,
                    fingerprint=marker,
                    remote_id=nid,
                    remote_url=None,
                    remote_state="open",
                    last_run_id=run_id,
                )
                return PrActionResult(kind="pr_comment", action="updated", remote_id=nid)
            if note_id and resp.status_code != 404:
                return PrActionResult(
                    kind="pr_comment",
                    action="failed",
                    detail=f"GitLab update note returned HTTP {resp.status_code}.",
                )

        resp = request_with_retry(
            self.client,
            "POST",
            f"{self.api_base}/projects/{encoded}/merge_requests/{pr_number}/notes",
            headers=self._headers(),
            json={"body": markdown},
        )
        if resp.status_code >= 300:
            return PrActionResult(
                kind="pr_comment",
                action="failed",
                detail=f"GitLab create note returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        nid = str(data.get("id", ""))
        self.ledger.upsert_record(
            project_id=project_id,
            kind="pr_comment",
            provider="gitlab",
            target_ref=target_ref,
            fingerprint=marker,
            remote_id=nid,
            remote_url=None,
            remote_state="open",
            last_run_id=run_id,
        )
        return PrActionResult(kind="pr_comment", action="created", remote_id=nid)

    def post_inline_annotations(
        self,
        *,
        project_id: str = "",
        repo: str,
        pr_number: int,
        commit_sha: str,
        run_id: str = "",
        annotations: list[InlineAnnotation],
    ) -> list[PrActionResult]:
        safe_repo = validate_repo_slug(repo)
        safe_sha = validate_commit_sha(commit_sha)
        encoded = quote(safe_repo, safe="")
        target_ref = f"{safe_repo}!{pr_number}"
        results: list[PrActionResult] = []
        for ann in annotations:
            fp = _annotation_fingerprint(safe_repo, pr_number, ann)
            if project_id:
                existing = self.ledger.get_record(
                    project_id=project_id,
                    kind="inline_annotation",
                    provider="gitlab",
                    target_ref=target_ref,
                    fingerprint=fp,
                )
                if existing is not None:
                    results.append(
                        PrActionResult(
                            kind="inline_annotation",
                            action="skipped",
                            remote_id=existing.remote_id,
                            detail=f"{ann.file_path}:{ann.line} already posted.",
                        )
                    )
                    continue
            resp = request_with_retry(
                self.client,
                "POST",
                f"{self.api_base}/projects/{encoded}/merge_requests/{pr_number}/discussions",
                headers=self._headers(),
                json={
                    "body": ann.body,
                    "position": {
                        "position_type": "text",
                        "head_sha": safe_sha,
                        "new_path": ann.file_path,
                        "new_line": ann.line,
                    },
                },
            )
            if resp.status_code in {400, 422}:
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="skipped",
                        detail=f"Line {ann.file_path}:{ann.line} outside MR diff.",
                    )
                )
            elif resp.status_code >= 300:
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="failed",
                        detail=f"GitLab discussion returned HTTP {resp.status_code}.",
                    )
                )
            else:
                data = resp.json()
                did = str(data.get("id", ""))
                if project_id and did:
                    self.ledger.upsert_record(
                        project_id=project_id,
                        kind="inline_annotation",
                        provider="gitlab",
                        target_ref=target_ref,
                        fingerprint=fp,
                        remote_id=did,
                        remote_url=None,
                        remote_state="open",
                        last_run_id=run_id,
                    )
                results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="created",
                        remote_id=did,
                        detail=f"{ann.file_path}:{ann.line}",
                    )
                )
        return results

    def set_commit_status(
        self,
        *,
        project_id: str,
        repo: str,
        commit_sha: str,
        verdict: str,
        run_id: str,
        context: str = "asta/deterministic-tests",
        target_url: str | None = None,
    ) -> PrActionResult:
        safe_repo = validate_repo_slug(repo)
        safe_sha = validate_commit_sha(commit_sha)
        encoded = quote(safe_repo, safe="")
        state = verdict_to_status_state(verdict, provider="gitlab")
        payload: dict[str, Any] = {
            "state": state,
            "name": context,
            "description": redact_outbound_text(f"ASTA ({run_id}): {verdict}")[:140],
        }
        if target_url:
            payload["target_url"] = target_url
        resp = request_with_retry(
            self.client,
            "POST",
            f"{self.api_base}/projects/{encoded}/statuses/{quote(safe_sha, safe='')}",
            headers=self._headers(),
            json=payload,
        )
        if resp.status_code >= 300:
            return PrActionResult(
                kind="commit_status",
                action="failed",
                detail=f"GitLab commit status returned HTTP {resp.status_code}.",
            )
        data = resp.json()
        self.ledger.upsert_record(
            project_id=project_id,
            kind="commit_status",
            provider="gitlab",
            target_ref=f"{safe_repo}@{safe_sha}",
            fingerprint=context,
            remote_id=str(data.get("id", safe_sha)),
            remote_url=None,
            remote_state=state,
            last_run_id=run_id,
        )
        return PrActionResult(
            kind="commit_status",
            action="created",
            remote_id=str(data.get("id", safe_sha)),
            detail=state,
        )


def publish_pr_feedback(
    *,
    provider: PrProvider,
    project_id: str,
    repo: str,
    pr_number: int,
    run_id: str,
    verdict: str,
    summary_markdown: str,
    ledger: PublishLedger,
    client: httpx.Client | None = None,
    api_base: str | None = None,
    token: str | None = None,
    commit_sha: str | None = None,
    bug_cards: list[dict[str, Any]] | None = None,
    post_annotations: bool = False,
    post_status_gate: bool = False,
    report_base_url: str | None = None,
    dry_run: bool = False,
    allow_loopback_http: bool = False,
    extra_canaries: tuple[str, ...] = (),
) -> PrPublishSummary:
    """Publish (or dry-run preview) redacted PR comments, annotations, and status gates."""
    safe_repo = validate_repo_slug(repo)
    safe_report_base = (
        validate_report_base_url(report_base_url, allow_loopback_http=allow_loopback_http)
        if report_base_url
        else None
    )
    target_ref = f"{safe_repo}#{pr_number}" if provider == "github" else f"{safe_repo}!{pr_number}"
    marker = pr_summary_marker(project_id, target_ref)
    markdown = build_pr_comment_markdown(
        summary_markdown=summary_markdown,
        marker=marker,
        report_base_url=safe_report_base,
        run_id=run_id,
        allow_loopback_http=allow_loopback_http,
        extra_canaries=extra_canaries,
    )
    annotations, skipped_count = (
        extract_inline_annotations(bug_cards or [], extra_canaries=extra_canaries)
        if post_annotations
        else ([], 0)
    )

    summary = PrPublishSummary(
        provider=provider,
        target=safe_repo,
        pr_number=pr_number,
        run_id=run_id,
        dry_run=dry_run,
        marker=marker,
    )

    if dry_run:
        summary.results.append(
            PrActionResult(kind="pr_comment", action="dry_run", detail=f"{len(markdown)} chars")
        )
        if post_annotations:
            summary.results.append(
                PrActionResult(
                    kind="inline_annotation",
                    action="dry_run",
                    detail=f"{len(annotations)} eligible, {skipped_count} skipped (no file/line)",
                )
            )
        if post_status_gate:
            summary.results.append(
                PrActionResult(
                    kind="commit_status",
                    action="dry_run",
                    detail=verdict_to_status_state(verdict, provider=provider),
                )
            )
        return summary

    if client is None or not token:
        raise PublishPolicyError("HTTP client and resolved token are required when dry_run=False.")

    default_base = (
        "https://api.github.com" if provider == "github" else "https://gitlab.com/api/v4"
    )
    publisher: GitHubPrPublisher | GitLabPrPublisher
    if provider == "github":
        publisher = GitHubPrPublisher(
            client=client,
            api_base=api_base or default_base,
            token=token,
            ledger=ledger,
            allow_loopback_http=allow_loopback_http,
        )
    else:
        publisher = GitLabPrPublisher(
            client=client,
            api_base=api_base or default_base,
            token=token,
            ledger=ledger,
            allow_loopback_http=allow_loopback_http,
        )

    comment_res = publisher.upsert_pr_comment(
        project_id=project_id,
        repo=safe_repo,
        pr_number=pr_number,
        markdown=markdown,
        marker=marker,
        run_id=run_id,
    )
    summary.results.append(comment_res)
    if comment_res.action == "failed":
        summary.errors.append(comment_res.detail)

    if post_annotations:
        if not commit_sha:
            summary.results.append(
                PrActionResult(
                    kind="inline_annotation",
                    action="skipped",
                    detail="--sha is required to post inline annotations.",
                )
            )
        else:
            for ann_res in publisher.post_inline_annotations(
                project_id=project_id,
                repo=safe_repo,
                pr_number=pr_number,
                commit_sha=commit_sha,
                run_id=run_id,
                annotations=annotations,
            ):
                summary.results.append(ann_res)
                if ann_res.action == "failed":
                    summary.errors.append(ann_res.detail)
            if skipped_count:
                summary.results.append(
                    PrActionResult(
                        kind="inline_annotation",
                        action="skipped",
                        detail=f"{skipped_count} finding(s) lacked safe file_path/line.",
                    )
                )

    if post_status_gate:
        if not commit_sha:
            summary.results.append(
                PrActionResult(
                    kind="commit_status",
                    action="skipped",
                    detail="--sha is required to post a commit status gate.",
                )
            )
        else:
            target_url = f"{safe_report_base}/{quote(run_id, safe='')}/report.html" if safe_report_base else None
            st_res = publisher.set_commit_status(
                project_id=project_id,
                repo=safe_repo,
                commit_sha=commit_sha,
                verdict=verdict,
                run_id=run_id,
                target_url=target_url,
            )
            summary.results.append(st_res)
            if st_res.action == "failed":
                summary.errors.append(st_res.detail)

    return summary


class PullRequestResult(BaseModel):
    """Outcome of creating a PR/MR for an ASTA generated-tests branch."""

    provider: PrProvider
    target: str
    number: int | None = None
    url: str = ""
    head_branch: str = ""
    base_branch: str = ""


def create_pull_request(
    *,
    provider: PrProvider,
    repo: str,
    head_branch: str,
    base_branch: str,
    title: str,
    body: str,
    client: httpx.Client,
    api_base: str | None = None,
    token: str = "",
    allow_loopback_http: bool = False,
) -> PullRequestResult:
    """Create a GitHub PR / GitLab MR for an already-pushed branch.

    Caller enforces the allowlist policy (``validate_publish_target``)
    and resolves the token from a credential reference; this function
    only validates the slug/base URL and performs the API call. The
    body is redacted before sending. No auto-merge, ever.
    """
    safe_repo = validate_repo_slug(repo)
    if not head_branch.strip() or not base_branch.strip():
        raise PublishPolicyError("Head and base branches are required for a PR.")
    if head_branch == base_branch:
        raise PublishPolicyError("PR head branch must differ from the base branch.")
    if not token:
        raise PublishPolicyError("Resolved integration token is required to create a PR.")
    default_base = (
        "https://api.github.com" if provider == "github" else "https://gitlab.com/api/v4"
    )
    base = validate_api_base_url(
        api_base or default_base, allow_loopback_http=allow_loopback_http
    )
    safe_body = redact_outbound_text(body)
    safe_title = redact_outbound_text(title)
    if provider == "github":
        url = f"{base}/repos/{_encode_github_repo(safe_repo)}/pulls"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        payload = {
            "title": safe_title,
            "head": head_branch,
            "base": base_branch,
            "body": safe_body,
        }
    else:
        url = f"{base}/projects/{quote(safe_repo, safe='')}/merge_requests"
        headers = {"PRIVATE-TOKEN": token}
        payload = {
            "title": safe_title,
            "source_branch": head_branch,
            "target_branch": base_branch,
            "description": safe_body,
        }
    resp = request_with_retry(client, "POST", url, headers=headers, json=payload)
    if resp.status_code >= 300:
        raise PublishPolicyError(
            f"{provider} PR creation returned HTTP {resp.status_code}: "
            f"{redact_outbound_text(resp.text[:300])}"
        )
    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        data = {}
    number = data.get("number") or data.get("iid")
    return PullRequestResult(
        provider=provider,
        target=safe_repo,
        number=int(number) if isinstance(number, int) else None,
        url=str(data.get("html_url") or data.get("web_url") or ""),
        head_branch=head_branch,
        base_branch=base_branch,
    )
