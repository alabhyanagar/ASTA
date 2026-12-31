"""ASTA codegen command (G3): generate/review/apply generated tests.

Generation and review write only under ASTA's workspace
(``.asta/projects/<id>/codegen/``). Review actions (--list/--show/
--diff/--approve/--reject/--approve-all/--export/--run) operate on the
stored bundle — they never regenerate and never call AI. Write-back
(--apply, step 5) is the only path into the target repo, on a new
branch, bound to the approved content hash.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from asta.codegen.models import CodegenBundle
from asta.codegen.service import (
    approve_all_generated,
    bundle_diff,
    generate_codegen_bundle,
    load_review_bundle,
    set_generated_status,
)
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_FAILED,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    maybe_init_llm_client_with_consent,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path


def _print_bundle(bundle: CodegenBundle, *, show_notices: bool = False) -> None:
    if show_notices:
        for notice in bundle.notices:
            click.echo(notice)
    approved = sum(1 for t in bundle.tests if t.status == "approved")
    applied = sum(1 for t in bundle.tests if t.status == "applied")
    weak = sum(1 for t in bundle.tests if t.assertion_strength == "weak")
    concrete = sum(1 for t in bundle.tests if t.assertion_strength == "concrete")
    confirmed = sum(
        1 for t in bundle.tests if t.assertion_strength == "user_confirmed"
    )
    click.echo(
        f"Generated tests: {len(bundle.tests)} "
        f"({approved} approved, {applied} applied, "
        f"{len(bundle.declined)} declined, mode={bundle.mode})"
    )
    click.echo(
        f"Assertion strength: {concrete} concrete, {confirmed} "
        f"user-confirmed, {weak} weak (inferred)"
    )
    click.echo(f"Content hash: {bundle.content_hash()}")
    if bundle.approved_hash and bundle.approved_hash != bundle.content_hash():
        click.echo(
            "  WARNING: code changed since approval "
            f"(approved {bundle.approved_hash[:12]}...); re-approve "
            "before --apply."
        )
    if bundle.applied_branch:
        click.echo(
            f"Applied: branch {bundle.applied_branch} "
            f"commit {(bundle.applied_commit or '')[:12]}"
            + (f" PR {bundle.pr_url}" if bundle.pr_url else "")
        )
    for gen_file in bundle.files:
        click.echo(f"  {gen_file.path} (cases: {', '.join(gen_file.case_ids)})")
    for test in sorted(bundle.tests, key=lambda t: t.case_id):
        stale = " [stale: case changed, regenerate]" if test.status == "stale" else ""
        click.echo(
            f"  {test.case_id} [{test.status}/{test.type}/{test.generator}/"
            f"{test.assertion_strength}] {test.title} -> {test.node_id}{stale}"
        )
    for declined in bundle.declined:
        click.echo(f"  {declined.case_id} [declined] {declined.reason}")


def _show_test(bundle: CodegenBundle, case_id: str) -> dict[str, Any]:
    test = next((t for t in bundle.tests if t.case_id == case_id), None)
    if test is None:
        declined = next((d for d in bundle.declined if d.case_id == case_id), None)
        if declined is not None:
            click.echo(f"{case_id}: declined — {declined.reason}")
            return {"case_id": case_id, "declined": declined.reason}
        raise AstaCliError(
            f"Generated test for '{case_id}' not found.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
            error_code="codegen_not_found", command="codegen",
        )
    click.echo(f"{test.case_id}: {test.title}")
    click.echo(
        f"  Use case: {test.use_case_id} | Type: {test.type} | "
        f"Generator: {test.generator} | Status: {test.status}"
        f"{' | STALE' if test.status == 'stale' else ''}"
    )
    click.echo(
        f"  Expected source: {test.expected_source} | "
        f"Assertion strength: {test.assertion_strength}"
        + (" (weak — inferred, confirm expected to strengthen)"
           if test.assertion_strength == "weak" else "")
    )
    click.echo(f"  Node: {test.node_id}")
    click.echo(f"  Concrete inputs: {json.dumps(test.concrete_inputs, sort_keys=True)}")
    click.echo("  Assertion plan:")
    for assertion in test.assertions:
        detail = assertion.model_dump(exclude_none=True)
        click.echo(f"    - {json.dumps(detail, sort_keys=True)}")
    click.echo("  Code:")
    for line in test.code.rstrip("\n").splitlines():
        click.echo(f"    {line}")
    return {"test": test.to_dict()}


@click.command(
    "codegen",
    help="Generate/review test code from approved cases; apply on a branch",
)
@click.argument("path", type=str, required=False)
@click.option("--list", "list_only", is_flag=True,
              help="List generated tests without regenerating.")
@click.option("--show", "show_id", type=str, default=None,
              help="Show one generated test (inputs, assertions, code).")
@click.option("--diff", "show_diff", is_flag=True,
              help="Unified diff vs target repo (approved set, else proposed).")
@click.option("--approve", "approve_id", type=str, default=None,
              help="Approve one generated test by case id (hash-bound).")
@click.option("--reject", "reject_id", type=str, default=None,
              help="Reject one generated test by case id.")
@click.option("--approve-all", is_flag=True,
              help="Approve all proposed generated tests (hash-bound).")
@click.option("--export", "export_fmt", type=click.Choice(["patch"]),
              default=None, help="Export the diff as a patch (stdout).")
@click.option("--apply", "apply_flag", is_flag=True,
              help="Write approved tests into the target repo on a new "
                   "git branch (never the current branch).")
@click.option("--pr", "pr_flag", is_flag=True,
              help="With --apply: push the branch and open a PR/MR.")
@click.option("--pr-provider", type=click.Choice(["github", "gitlab"]),
              default="github", show_default=True)
@click.option("--pr-target", type=str, default=None,
              help="PR repo slug owner/repo (allowlist or --allow-target).")
@click.option("--pr-base", type=str, default=None,
              help="PR base branch (default: current branch).")
@click.option("--credential-ref", type=str, default=None,
              help="Credential ref for PR API (env:VAR, os-keyring:svc:acct, file:PATH).")
@click.option("--allow-target", is_flag=True,
              help="One-off override for [integrations].allowed_repos.")
@click.option("--api-base", type=str, default=None,
              help="Override provider REST API base URL (HTTPS).")
@click.option("--remote", type=str, default="origin", show_default=True,
              help="Git remote to push the generated-tests branch to.")
@click.option("--run", "run_preview", is_flag=True,
              help="Preview-run generated tests in the Docker sandbox "
                   "(never writes the target repo).")
@click.option("--run-timeout", type=int, default=120, show_default=True,
              help="Preview sandbox timeout in seconds.")
@click.option("--ai/--no-ai", "ai_enabled", default=None,
              help="AI generation for template-declined cases "
                   "(default: auto when .asta/ai.toml enabled).")
@click.option("--model", "model_override", type=str, default=None)
@click.option("--yes", "confirm_yes", is_flag=True,
              help="Confirm remote AI payload / apply non-interactively.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_codegen(
    path: str | None,
    list_only: bool = False,
    show_id: str | None = None,
    show_diff: bool = False,
    approve_id: str | None = None,
    reject_id: str | None = None,
    approve_all: bool = False,
    export_fmt: str | None = None,
    apply_flag: bool = False,
    pr_flag: bool = False,
    pr_provider: str = "github",
    pr_target: str | None = None,
    pr_base: str | None = None,
    credential_ref: str | None = None,
    allow_target: bool = False,
    api_base: str | None = None,
    remote: str = "origin",
    run_preview: bool = False,
    run_timeout: int = 120,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    confirm_yes: bool = False,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, resolved = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="codegen"
    )
    actions = [
        bool(list_only), bool(show_id), bool(show_diff), bool(approve_id),
        bool(reject_id), bool(approve_all), bool(export_fmt),
        bool(apply_flag), bool(run_preview),
    ]
    if sum(actions) > 1:
        raise AstaCliError(
            "Choose one codegen action: --list, --show, --diff, --approve, "
            "--reject, --approve-all, --export patch, --apply, or --run.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="codegen_invalid", command="codegen",
        )
    if pr_flag and not apply_flag:
        raise AstaCliError(
            "--pr requires --apply.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="codegen_invalid", command="codegen",
        )
    generated = False
    extra: dict[str, Any] = {}
    preview_exit: int | None = None
    try:
        if approve_all:
            ensure_project_mutable(project, command="codegen",
                                   action="approve generated tests")
            bundle = approve_all_generated(workspace, project.id)
        elif approve_id:
            ensure_project_mutable(project, command="codegen",
                                   action="approve generated tests")
            bundle = set_generated_status(
                workspace, project.id, approve_id, "approved")
        elif reject_id:
            ensure_project_mutable(project, command="codegen",
                                   action="reject generated tests")
            bundle = set_generated_status(
                workspace, project.id, reject_id, "rejected")
        elif apply_flag:
            ensure_project_mutable(project, command="codegen",
                                   action="apply generated tests")
            from asta.codegen.apply import apply_codegen_bundle

            def _confirm(diff_text: str, branch: str) -> bool:
                click.echo(diff_text, nl=False)
                return click.confirm(
                    f"Create branch {branch} in {resolved} with exactly "
                    "these files and commit?",
                    default=False,
                )

            apply_result = apply_codegen_bundle(
                workspace, project,
                yes=confirm_yes,
                confirm_cb=None if (confirm_yes or json_mode) else _confirm,
                pr=pr_flag, pr_provider=pr_provider, pr_target=pr_target,
                pr_base=pr_base, credential_ref=credential_ref,
                allow_target=allow_target, api_base=api_base, remote=remote,
            )
            extra = {"apply": apply_result.to_dict()}
            bundle = load_review_bundle(workspace, project.id)
            if not json_mode:
                click.echo(apply_result.message)
                click.echo(f"  Branch: {apply_result.branch}")
                click.echo(f"  Commit: {apply_result.commit}")
                click.echo(
                    f"  Original branch restored: {apply_result.original_branch}"
                )
                if apply_result.pr_url:
                    click.echo(f"  PR: {apply_result.pr_url}")
                click.echo("  Inspect: "
                           f"git -C {resolved} log --oneline -1 {apply_result.branch}")
                click.echo("  Diff:    "
                           f"git -C {resolved} diff {apply_result.original_branch}..."
                           f"{apply_result.branch}")
                click.echo("  Merge:   "
                           f"git -C {resolved} checkout {apply_result.original_branch} "
                           f"&& git -C {resolved} merge {apply_result.branch}")
                click.echo("  Delete:  "
                           f"git -C {resolved} branch -D {apply_result.branch}")
        elif run_preview:
            from asta.codegen.preview import run_codegen_preview

            preview = run_codegen_preview(
                workspace, project, timeout_seconds=run_timeout)
            preview_exit = preview.exit_code
            extra = {"preview": preview.to_dict()}
            bundle = load_review_bundle(workspace, project.id)
            if not json_mode:
                click.echo(preview.label)
                if preview.error:
                    click.echo(f"  {preview.error}")
                for case_id in sorted(preview.case_results):
                    entry = preview.case_results[case_id]
                    weak = (
                        " [weak assertions]"
                        if entry.get("assertion_strength") == "weak" else ""
                    )
                    click.echo(
                        f"  {case_id}: {entry['status']} "
                        f"({entry['node_id']}){weak}"
                        + (f" — {entry['message']}" if entry.get("message") else "")
                    )
                counts = ", ".join(
                    f"{k}={v}" for k, v in sorted(preview.counts.items()) if v
                )
                click.echo(f"  Counts: {counts or 'none'}")
                if preview.exit_code == 1:
                    click.echo(
                        "  Failures are possible app bugs or wrong expected "
                        "results — never auto-fixed. Review with --show."
                    )
        elif list_only or show_id or show_diff or export_fmt:
            # Review: stored bundle only, never regenerate / call AI.
            bundle = load_review_bundle(workspace, project.id)
        else:
            ensure_project_mutable(project, command="codegen",
                                   action="generate test code")
            llm_client, effective_ai, confirm_cb = (
                maybe_init_llm_client_with_consent(
                    workspace,
                    Path(resolved),
                    ai_enabled=ai_enabled,
                    json_mode=json_mode,
                    purpose="AI test-code generation",
                    model_override=model_override,
                    confirm_remote_ai=confirm_yes,
                )
            )
            bundle = generate_codegen_bundle(
                workspace, project,
                llm_client=llm_client if effective_ai else None,
                confirm_remote_cb=confirm_cb,
                project_path=Path(resolved),
            )
            generated = True
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage", error_code="codegen_invalid",
            command="codegen",
        ) from exc

    if show_diff or export_fmt:
        try:
            diff_text, files, label = bundle_diff(bundle, Path(resolved))
        except ValueError as exc:
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="codegen_invalid",
                command="codegen",
            ) from exc
        extra = {
            "diff": diff_text,
            "diff_set": label,
            "diff_files": [f.path for f in files],
        }
        if not json_mode:
            if export_fmt:
                click.echo(diff_text, nl=False)
            else:
                click.echo(
                    f"Diff ({label} set, content hash "
                    f"{bundle.content_hash()[:12]}...):"
                )
                click.echo(diff_text if diff_text else "  (no changes vs target repo)",
                           nl=bool(diff_text) is False)
                if diff_text and not diff_text.endswith("\n"):
                    click.echo()
    elif show_id and not json_mode:
        extra = _show_test(bundle, show_id)
    elif show_id:
        test = next((t for t in bundle.tests if t.case_id == show_id), None)
        declined = next((d for d in bundle.declined if d.case_id == show_id), None)
        if test is None and declined is None:
            raise AstaCliError(
                f"Generated test for '{show_id}' not found.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="codegen_not_found", command="codegen",
            )
        extra = (
            {"test": test.to_dict()} if test is not None
            else {"case_id": show_id, "declined": declined.reason}  # type: ignore[union-attr]
        )
    elif not json_mode and not apply_flag and not run_preview:
        _print_bundle(bundle, show_notices=generated)
        if approve_id or approve_all:
            click.echo(
                f"Approved content hash: {bundle.content_hash()} "
                "(apply refuses if code changes)"
            )
        elif generated or list_only:
            click.echo(
                "Review with: asta codegen <project> --show TC-001 | "
                "--diff | --approve-all"
            )

    data = {
        "project_id": project.id,
        "project_name": project.name,
        **bundle.to_dict(),
        **extra,
    }
    if preview_exit is None:
        finish_command(json_mode=json_mode, command="codegen",
                       status="completed", exit_code=EXIT_SUCCESS, data=data)
    status = (
        "completed" if preview_exit == 0
        else "failed" if preview_exit == 1 else "blocked"
    )
    finish_command(
        json_mode=json_mode, command="codegen", status=status,
        exit_code=(
            EXIT_SUCCESS if preview_exit == 0
            else EXIT_FAILED if preview_exit == 1
            else EXIT_BLOCKED_OR_INVALID
        ),
        data=data,
    )
