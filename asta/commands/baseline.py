"""CLI handlers for managing approved visual regression baselines (`asta baseline`)."""

from __future__ import annotations

import hashlib
import io
import sys
from typing import Any

import click

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    AstaGroup,
    ensure_project_mutable,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path
from asta.persistence import PersistenceManager, _is_sha256_hex
from asta.reporting import ReportComposer, ReportError
from asta.visual_diff import make_snapshot_key, validate_png_bytes
from asta.worker.layout_audit import (
    parse_browsers_list,
    parse_themes_list,
    parse_viewport_spec,
)

_VISUAL_ARTIFACT_TYPES = frozenset({"screenshot", "visual_baseline"})


def _normalize_filters(
    *,
    browser: str | None,
    viewport: str | None,
    theme: str | None,
    command: str,
) -> tuple[str | None, str | None, str | None]:
    norm_browser: str | None = None
    norm_viewport: str | None = None
    norm_theme: str | None = None
    try:
        if browser is not None:
            norm_browser = parse_browsers_list([browser])[0]
        if viewport is not None:
            norm_viewport = parse_viewport_spec(viewport)[0]
        if theme is not None:
            norm_theme = parse_themes_list([theme])[0]
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_filter",
            command=command,
        ) from exc
    return norm_browser, norm_viewport, norm_theme


def _is_visual_candidate(entry: dict[str, Any], ref_key: str = "") -> bool:
    art_type = str(entry.get("artifact_type") or "").strip().lower()
    if art_type:
        return art_type in _VISUAL_ARTIFACT_TYPES
    return ref_key == "screenshot" or ref_key.startswith("screenshot_")


def _build_candidate(
    entry: dict[str, Any],
    *,
    attempt: dict[str, Any],
    check: dict[str, Any],
) -> dict[str, Any] | None:
    artifact_id = str(entry.get("artifact_id") or "").strip() or None
    raw_snapshot_key = str(entry.get("snapshot_key") or "").strip()
    raw_url_or_route = str(entry.get("url") or entry.get("route") or "").strip()
    if raw_snapshot_key:
        snapshot_key = raw_snapshot_key
        has_explicit_key = True
    elif raw_url_or_route:
        snapshot_key = make_snapshot_key(raw_url_or_route)
        has_explicit_key = True
    elif artifact_id:
        snapshot_key = artifact_id
        has_explicit_key = False
    else:
        return None

    # No invented defaults: a candidate without explicit browser/viewport/
    # theme identity is invalid and will be rejected at verification,
    # never silently approved as chromium/1280x720/light.
    browser = str(
        entry.get("browser") or attempt.get("browser") or check.get("browser") or ""
    ).strip().lower()
    viewport = str(
        entry.get("viewport") or attempt.get("viewport") or check.get("viewport") or ""
    ).strip().lower()
    theme = str(
        entry.get("theme") or attempt.get("theme") or check.get("theme") or ""
    ).strip().lower()
    dom_fp_raw = entry.get("dom_fingerprint")
    dom_fingerprint = dom_fp_raw if isinstance(dom_fp_raw, list) else None
    content_hash = str(entry.get("content_hash") or entry.get("sha256") or "").strip() or None
    redaction_state = str(entry.get("redaction_state") or "").strip() or None

    return {
        "capability": str(check.get("capability_id") or check.get("capability") or ""),
        "test_type": str(check.get("test_type") or check.get("test_level") or ""),
        "snapshot_key": snapshot_key,
        "browser": browser,
        "viewport": viewport,
        "theme": theme,
        "artifact_id": artifact_id,
        "content_hash": content_hash,
        "dom_fingerprint": dom_fingerprint,
        "redaction_state": redaction_state,
        "has_explicit_key": has_explicit_key,
    }


def _extract_visual_candidates(summary: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str | None]] = set()

    def _add(entry: Any, *, ref_key: str, attempt: dict[str, Any], check: dict[str, Any]) -> None:
        if not isinstance(entry, dict) or not _is_visual_candidate(entry, ref_key):
            return
        cand = _build_candidate(entry, attempt=attempt, check=check)
        if cand is None:
            return
        dedupe_key = (
            cand["snapshot_key"],
            cand["browser"],
            cand["viewport"],
            cand["theme"],
            cand["artifact_id"],
        )
        if dedupe_key in seen:
            return
        seen.add(dedupe_key)
        candidates.append(cand)

    for check in summary.get("checks") or []:
        if not isinstance(check, dict):
            continue
        for attempt in check.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            artifacts = attempt.get("artifacts")
            if isinstance(artifacts, dict):
                for ref_key, entry in artifacts.items():
                    key_str = str(ref_key)
                    if key_str == "visual_baseline" or key_str.startswith("visual_baseline_"):
                        continue
                    _add(entry, ref_key=key_str, attempt=attempt, check=check)
            evidence = attempt.get("evidence")
            if isinstance(evidence, list):
                for entry in evidence:
                    _add(entry, ref_key="", attempt=attempt, check=check)

    return candidates


def _matches_snapshot_filter(candidate_key: str, snapshot_filter: str) -> bool:
    if candidate_key == snapshot_filter:
        return True
    if snapshot_filter.startswith(("http://", "https://", "/")):
        return candidate_key == make_snapshot_key(snapshot_filter)
    return False


def _viewport_dims(raw: str) -> tuple[int, int] | None:
    try:
        _name, width, height = parse_viewport_spec(raw)
        return (width, height)
    except ValueError:
        return None


def _matches_viewport_filter(candidate_viewport: str, filter_viewport: str) -> bool:
    if candidate_viewport.strip().lower() == filter_viewport.strip().lower():
        return True
    cand_dims = _viewport_dims(candidate_viewport)
    filter_dims = _viewport_dims(filter_viewport)
    return cand_dims is not None and filter_dims is not None and cand_dims == filter_dims


def _verify_candidate_artifact(
    pm: PersistenceManager,
    candidate: dict[str, Any],
    *,
    project_id: str,
    run_id: str,
) -> dict[str, Any]:
    artifact_id = candidate.get("artifact_id")
    snapshot_key = str(candidate.get("snapshot_key") or "").strip()
    browser = str(candidate.get("browser") or "").strip().lower()
    viewport = str(candidate.get("viewport") or "").strip().lower()
    theme = str(candidate.get("theme") or "").strip().lower()
    # Validate + canonicalize claimed identity against allowlists.
    try:
        from asta.persistence import _canonical_baseline_identity

        snapshot_key, browser, viewport, theme = _canonical_baseline_identity(
            snapshot_key, browser, viewport, theme
        )
    except ValueError as exc:
        raise AstaCliError(
            f"Candidate has invalid visual identity: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="baseline_validation_failed",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        ) from exc
    if not snapshot_key or not browser or not viewport or not theme:
        raise AstaCliError(
            "Candidate is missing required non-empty snapshot_key, browser, viewport, or theme.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="baseline_validation_failed",
            data={
                "artifact_id": artifact_id,
                "snapshot_key": snapshot_key,
                "browser": browser,
                "viewport": viewport,
                "theme": theme,
            },
            command="baseline.approve",
        )
    if not artifact_id:
        raise AstaCliError(
            f"Candidate '{snapshot_key}' is missing artifact_id and cannot be verified.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_unverified",
            data={"snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    if candidate.get("redaction_state") and candidate["redaction_state"] != "checked_clean":
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) is not checked_clean "
            f"(state={candidate['redaction_state']}).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_quarantined",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    meta = pm.artifact_manager.get_artifact_metadata(artifact_id, include_file_path=False)
    if meta is None:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) could not be verified in persistence metadata.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_unverified",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    if str(meta.get("run_id") or "") != run_id:
        raise AstaCliError(
            f"Artifact '{artifact_id}' does not belong to run '{run_id}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_run_mismatch",
            data={"artifact_id": artifact_id, "run_id": run_id},
            command="baseline.approve",
        )

    if str(meta.get("project_id") or "") != project_id:
        raise AstaCliError(
            f"Artifact '{artifact_id}' does not belong to project '{project_id}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_project_mismatch",
            data={"artifact_id": artifact_id, "project_id": project_id},
            command="baseline.approve",
        )

    meta_artifact_type = str(meta.get("artifact_type") or "").strip().lower()
    if meta_artifact_type not in _VISUAL_ARTIFACT_TYPES:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) has non-visual artifact_type "
            f"'{meta_artifact_type or 'unknown'}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_type_invalid",
            data={
                "artifact_id": artifact_id,
                "snapshot_key": snapshot_key,
                "artifact_type": meta_artifact_type,
            },
            command="baseline.approve",
        )

    redaction_state = str(meta.get("redaction_state") or "")
    if redaction_state != "checked_clean":
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) is not checked_clean "
            f"(state={redaction_state or 'unknown'}).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_quarantined",
            data={
                "artifact_id": artifact_id,
                "snapshot_key": snapshot_key,
                "redaction_state": redaction_state,
            },
            command="baseline.approve",
        )

    content_hash = str(meta.get("content_hash") or "")
    summary_hash = candidate.get("content_hash")
    if summary_hash and summary_hash != content_hash:
        raise AstaCliError(
            f"Artifact '{artifact_id}' hash mismatch between run summary and database metadata.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_hash_mismatch",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    try:
        content = pm.artifact_manager.get_artifact(artifact_id)
    except (OSError, ValueError) as exc:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) failed integrity verification: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_integrity_failed",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        ) from exc

    if content is None:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) content is missing.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_missing",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    try:
        validate_png_bytes(content)
    except ValueError as exc:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) is not a valid PNG: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_not_png",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        ) from exc
    actual_hash = hashlib.sha256(content).hexdigest()
    if actual_hash != content_hash:
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) SHA-256 mismatch on disk.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_integrity_failed",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    if not _is_sha256_hex(content_hash):
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) has invalid content_hash '{content_hash}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_integrity_failed",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )
    hash_path = (
        pm.artifacts_dir / "by_hash" / content_hash[:2] / content_hash[2:4] / content_hash
    )
    artifacts_root = pm.artifacts_dir.resolve()
    if (
        hash_path.is_symlink()
        or not hash_path.is_file()
        or not hash_path.resolve().is_relative_to(artifacts_root)
    ):
        raise AstaCliError(
            f"Artifact '{artifact_id}' ({snapshot_key}) failed canonical blob path verification.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="artifact_integrity_failed",
            data={"artifact_id": artifact_id, "snapshot_key": snapshot_key},
            command="baseline.approve",
        )

    return {
        "snapshot_key": snapshot_key,
        "browser": browser,
        "viewport": viewport,
        "theme": theme,
        "content_hash": content_hash,
        "artifact_id": artifact_id,
        "dom_fingerprint": candidate["dom_fingerprint"],
        "capability": candidate.get("capability", ""),
        "test_type": candidate.get("test_type", ""),
    }


def _dedupe_visual_candidates(
    verified: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate candidates by matrix key, preferring UI captures.

    UI and accessibility checks capture the same page under the same
    matrix key; baseline identity is the matrix key, so duplicates must
    collapse deterministically instead of blocking approval.
    """

    def _pref(item: dict[str, Any]) -> int:
        cap = f"{item.get('capability', '')} {item.get('test_type', '')}".lower()
        return 0 if "playwright_ui" in cap or cap.strip().endswith(" ui") else 1

    deduped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    skipped = 0
    for item in sorted(verified, key=_pref):
        matrix_key = (item["snapshot_key"], item["browser"], item["viewport"], item["theme"])
        if matrix_key in deduped:
            skipped += 1
            continue
        deduped[matrix_key] = item
    return list(deduped.values()), skipped


def _render_baselines_table(rows: list[dict[str, Any]], project_name: str) -> None:
    from rich.console import Console
    from rich.table import Table

    if not rows:
        click.echo(f"No visual baselines found for project '{project_name}'.")
        return

    table = Table(
        title=f"Visual Baselines for {project_name} ({len(rows)})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Baseline ID", no_wrap=True)
    table.add_column("Snapshot Key", overflow="fold")
    table.add_column("Browser")
    table.add_column("Viewport")
    table.add_column("Theme")
    table.add_column("SHA-256")
    table.add_column("Run ID")
    table.add_column("Approved At")

    for row in rows:
        table.add_row(
            str(row.get("baseline_id") or ""),
            str(row.get("snapshot_key") or ""),
            str(row.get("browser") or ""),
            str(row.get("viewport") or ""),
            str(row.get("theme") or ""),
            str(row.get("content_hash") or "")[:12],
            str(row.get("source_run_id") or "-"),
            str(row.get("approved_at") or ""),
        )

    buf = io.StringIO()
    is_tty = sys.stdout.isatty()
    console = Console(file=buf, force_terminal=is_tty, no_color=not is_tty, width=160)
    console.print(table)
    click.echo(buf.getvalue().rstrip())


@click.group(cls=AstaGroup, name="baseline", help="Manage approved visual regression baselines")
def sta_baseline() -> None:
    """Visual regression baseline management commands."""


@sta_baseline.command("list", help="List approved visual baselines for a project")
@click.argument("path", type=str, required=False)
@click.option("--browser", type=str, default=None, help="Filter by browser engine.")
@click.option("--viewport", type=str, default=None, help="Filter by viewport preset or WxH.")
@click.option("--theme", type=str, default=None, help="Filter by color scheme theme.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def baseline_list(
    path: str | None = None,
    browser: str | None = None,
    viewport: str | None = None,
    theme: str | None = None,
    json_mode: bool = False,
) -> None:
    """List approved visual regression baselines."""
    workspace_path = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="baseline.list"
    )
    norm_browser, norm_viewport, norm_theme = _normalize_filters(
        browser=browser, viewport=viewport, theme=theme, command="baseline.list"
    )
    pm = PersistenceManager(workspace_path)
    rows = pm.list_visual_baselines(
        project.id,
        browser=norm_browser,
        viewport=None,
        theme=norm_theme,
    )
    if norm_viewport is not None:
        rows = [
            row
            for row in rows
            if _matches_viewport_filter(str(row.get("viewport") or ""), norm_viewport)
        ]
    if not json_mode:
        _render_baselines_table(rows, project.name)

    finish_command(
        json_mode=json_mode,
        command="baseline.list",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data={
            "project_id": project.id,
            "project_name": project.name,
            "count": len(rows),
            "baselines": rows,
        },
    )


@sta_baseline.command("approve", help="Approve visual baseline(s) from a completed run")
@click.argument("path", type=str, required=False)
@click.option("--run-id", "run_id", type=str, required=True, help="Source run ID, prefix, or name.")
@click.option("--snapshot-key", type=str, default=None, help="Approve matching snapshot key or URL.")
@click.option("--browser", type=str, default=None, help="Approve matching browser engine.")
@click.option("--viewport", type=str, default=None, help="Approve matching viewport preset or WxH.")
@click.option("--theme", type=str, default=None, help="Approve matching theme.")
@click.option("--all", "approve_all", is_flag=True, help="Approve all verified visual candidates.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def baseline_approve(
    path: str | None = None,
    run_id: str = "",
    snapshot_key: str | None = None,
    browser: str | None = None,
    viewport: str | None = None,
    theme: str | None = None,
    approve_all: bool = False,
    json_mode: bool = False,
) -> None:
    """Verify and promote run screenshot artifacts into approved visual baselines."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="baseline.approve"
    )
    ensure_project_mutable(project, command="baseline.approve", action="approve visual baselines")

    cleaned_snapshot_key = snapshot_key.strip() if snapshot_key is not None else None
    if cleaned_snapshot_key == "":
        cleaned_snapshot_key = None
    if (
        not approve_all
        and cleaned_snapshot_key is None
        and browser is None
        and viewport is None
        and theme is None
    ):
        raise AstaCliError(
            "Explicit selection required: pass --all or at least one filter "
            "(--snapshot-key, --browser, --viewport, --theme).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="explicit_selection_required",
            command="baseline.approve",
        )

    norm_browser, norm_viewport, norm_theme = _normalize_filters(
        browser=browser, viewport=viewport, theme=theme, command="baseline.approve"
    )

    composer = ReportComposer(workspace_path)
    try:
        selected = composer.select_run(run_id=run_id, project_path=resolved_path)
    except ReportError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous",
            error_code="ambiguous_run_reference",
            command="baseline.approve",
        ) from exc

    if selected is None:
        raise AstaCliError(
            f"Run '{run_id}' not found for project '{project.name}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="run_not_found",
            data={"project_id": project.id, "run_id": run_id},
            command="baseline.approve",
        )

    summary, _ = selected
    resolved_run_id = str(summary.get("run_id") or run_id)
    summary_project_id = summary.get("project_id")
    if summary_project_id and str(summary_project_id) != project.id:
        raise AstaCliError(
            f"Run '{resolved_run_id}' does not belong to project '{project.name}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="run_project_mismatch",
            data={"project_id": project.id, "run_id": resolved_run_id},
            command="baseline.approve",
        )

    candidates = _extract_visual_candidates(summary)
    matched: list[dict[str, Any]] = []
    skipped_unkeyed = 0
    for cand in candidates:
        if cleaned_snapshot_key is not None and not _matches_snapshot_filter(
            cand["snapshot_key"], cleaned_snapshot_key
        ):
            continue
        if norm_browser is not None and cand["browser"] != norm_browser:
            continue
        if norm_viewport is not None and not _matches_viewport_filter(
            cand["viewport"], norm_viewport
        ):
            continue
        if norm_theme is not None and cand["theme"] != norm_theme:
            continue
        if cleaned_snapshot_key is None and not cand.get("has_explicit_key", True):
            # Bulk filters (--all/--browser/--viewport/--theme) must never
            # approve unkeyed screenshots keyed by artifact_id: they can
            # never match a future baseline lookup.
            skipped_unkeyed += 1
            continue
        matched.append(cand)

    if not matched:
        skip_note = (
            f" ({skipped_unkeyed} unkeyed screenshot(s) skipped)"
            if skipped_unkeyed
            else ""
        )
        raise AstaCliError(
            f"No visual snapshot candidates matched selection in run '{resolved_run_id}'{skip_note}.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="no_matching_candidates",
            data={
                "project_id": project.id,
                "run_id": resolved_run_id,
                "skipped_unkeyed": skipped_unkeyed,
            },
            command="baseline.approve",
        )

    pm = PersistenceManager(workspace_path)
    # Validate every matched candidate atomically before mutating baselines.
    verified = [
        _verify_candidate_artifact(pm, cand, project_id=project.id, run_id=resolved_run_id)
        for cand in matched
    ]

    verified, duplicates_skipped = _dedupe_visual_candidates(verified)

    audit = AuditFacade(pm.db_path)
    approved_rows: list[dict[str, Any]] = []
    for item in verified:
        try:
            row = pm.upsert_visual_baseline(
                project_id=project.id,
                snapshot_key=item["snapshot_key"],
                browser=item["browser"],
                viewport=item["viewport"],
                theme=item["theme"],
                content_hash=item["content_hash"],
                artifact_id=item["artifact_id"],
                dom_fingerprint=item["dom_fingerprint"],
                source_run_id=resolved_run_id,
                approved_by="local_user",
            )
        except ValueError as exc:
            partial = (
                f" ({len(approved_rows)} baseline(s) were already approved before "
                "this failure; re-run to approve the rest)"
                if approved_rows
                else ""
            )
            raise AstaCliError(
                f"{exc}{partial}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="blocked",
                error_code="baseline_validation_failed",
                data={"approved_before_failure": len(approved_rows)},
                command="baseline.approve",
            ) from exc

        audit.logger.log_event(
            event_type=AuditEventType.VISUAL_BASELINE_APPROVED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="cli-user",
            actor_source="cli",
            entity_type="visual_baseline",
            entity_id=row["baseline_id"],
            action="approve_visual_baseline",
            reason=f"Approved visual baseline from run {resolved_run_id}.",
            metadata={
                "project_id": project.id,
                "source_run_id": resolved_run_id,
                "snapshot_key": row["snapshot_key"],
                "browser": row["browser"],
                "viewport": row["viewport"],
                "theme": row["theme"],
                "content_hash": row["content_hash"],
                "artifact_id": row["artifact_id"],
            },
        )
        approved_rows.append(row)

    if not json_mode:
        skip_note = (
            f" (skipped {skipped_unkeyed} unkeyed screenshot(s))"
            if skipped_unkeyed
            else ""
        )
        if duplicates_skipped:
            skip_note += f" (deduplicated {duplicates_skipped} duplicate matrix candidate(s))"
        click.echo(
            f"Approved {len(approved_rows)} visual baseline(s) for '{project.name}' "
            f"from run '{resolved_run_id}'{skip_note}."
        )
        for row in approved_rows:
            click.echo(
                f"  {row['baseline_id']}: {row['snapshot_key']} "
                f"({row['browser']}, {row['viewport']}, {row['theme']}) "
                f"sha256={row['content_hash'][:12]}"
            )

    finish_command(
        json_mode=json_mode,
        command="baseline.approve",
        status="approved",
        exit_code=EXIT_SUCCESS,
        data={
            "project_id": project.id,
            "project_name": project.name,
            "run_id": resolved_run_id,
            "count": len(approved_rows),
            "skipped_unkeyed": skipped_unkeyed,
            "duplicates_skipped": duplicates_skipped,
            "baselines": approved_rows,
        },
    )


@sta_baseline.command("delete", help="Delete an approved visual baseline record")
@click.argument("target_args", nargs=-1, metavar="[PATH] BASELINE_ID")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def baseline_delete(
    target_args: tuple[str, ...],
    json_mode: bool = False,
) -> None:
    """Delete a visual baseline by ID without deleting shared content-addressed blobs."""
    if len(target_args) == 1:
        path: str | None = None
        baseline_id = target_args[0]
    elif len(target_args) == 2:
        path = target_args[0]
        baseline_id = target_args[1]
    else:
        raise AstaCliError(
            "Expected arguments: [PATH] <baseline_id>.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_usage",
            command="baseline.delete",
        )

    workspace_path = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="baseline.delete"
    )
    ensure_project_mutable(project, command="baseline.delete", action="delete visual baselines")

    pm = PersistenceManager(workspace_path)
    deleted = pm.delete_visual_baseline(project.id, baseline_id)
    if not deleted:
        raise AstaCliError(
            f"Visual baseline '{baseline_id}' not found for project '{project.name}'.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="baseline_not_found",
            data={"project_id": project.id, "baseline_id": baseline_id},
            command="baseline.delete",
        )

    AuditFacade(pm.db_path).logger.log_event(
        event_type=AuditEventType.VISUAL_BASELINE_DELETED,
        severity=AuditSeverity.WARNING,
        actor_type=AuditActorType.USER,
        actor_id="cli-user",
        actor_source="cli",
        entity_type="visual_baseline",
        entity_id=baseline_id,
        action="delete_visual_baseline",
        reason="Deleted visual baseline record.",
        metadata={
            "project_id": project.id,
            "project_name": project.name,
            "baseline_id": baseline_id,
        },
    )

    if not json_mode:
        click.echo(f"Deleted visual baseline '{baseline_id}' from project '{project.name}'.")

    finish_command(
        json_mode=json_mode,
        command="baseline.delete",
        status="deleted",
        exit_code=EXIT_SUCCESS,
        data={
            "project_id": project.id,
            "project_name": project.name,
            "baseline_id": baseline_id,
            "deleted": True,
        },
    )
