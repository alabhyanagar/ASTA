#!/usr/bin/env python3
"""ASTA M1 Inspect Command."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    maybe_init_llm_client_with_consent,
)
from asta.inspection import (
    extract_project_context,
    inspect_project,
    save_project_context,
)
from asta.models import Project, resolve_workspace_path


@click.command("inspect", help="Inspect project profile, code context, spec oracles, or black-box URLs")
@click.argument("path", type=str, required=False)
@click.option(
    "--spec",
    "spec_files",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="PRD, user story, Markdown, YAML, or Jira JSON spec file(s) to ingest into RequirementOracles.",
)
@click.option(
    "--context",
    "include_context",
    is_flag=True,
    default=False,
    help="Extract bounded SymbolContextExtractor summary (functions, routes, schemas).",
)
@click.option(
    "--crawl",
    "crawl_live",
    is_flag=True,
    default=False,
    help="Crawl a registered --black-box target URL inside the isolated Playwright sandbox.",
)
@click.option(
    "--max-pages",
    type=int,
    default=15,
    show_default=True,
    help="Maximum pages to crawl when --crawl is set.",
)
@click.option(
    "--max-depth",
    type=int,
    default=2,
    show_default=True,
    help="Maximum BFS link depth when --crawl is set.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI oracle normalization (default: auto when .asta/ai.toml or [ai].enabled=true).",
)
@click.option(
    "--model",
    "model_override",
    type=str,
    default=None,
    help="Override configured AI model for this command.",
)
def sta_inspect(
    path: str | None,
    spec_files: tuple[Path, ...],
    include_context: bool,
    crawl_live: bool,
    max_pages: int,
    max_depth: int,
    json_mode: bool,
    ai_enabled: bool | None,
    model_override: str | None = None,
) -> None:
    """Inspect project profile, symbols, specs, or black-box live pages cleanly."""
    if path is not None and not path.strip():
        raise AstaCliError(
            "Project path or URL cannot be empty.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_argument",
            command="inspect",
        )
    if path is None:
        if json_mode:
            raise AstaCliError(
                "Project path or URL is required when --json is enabled.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_argument",
                command="inspect",
            )
        path = click.prompt("Project path or URL", type=str).strip()
        if len(path) >= 2 and path[0] == path[-1] and path[0] in ("'", '"'):
            path = path[1:-1].strip()

    workspace_path = resolve_workspace_path()
    registered = Project.load(path, workspace_path)

    if registered is not None and registered.intake_mode == "black_box":
        path_obj = Path(registered.source_path)
    elif path.lower().startswith(("http://", "https://")):
        parsed_req = urlsplit(path)
        registered_all = Project.list_all(workspace_path)
        candidates = [p.target_url for p in registered_all if p.intake_mode == "black_box" and p.target_url]
        hint = ""
        if parsed_req.hostname in {"localhost", "127.0.0.1", "::1"} and candidates:
            same_port = [
                u for u in candidates if urlsplit(u).port == parsed_req.port
            ]
            if same_port:
                hint = f" Registered black-box target on port {parsed_req.port}: {', '.join(same_port)}."
        raise AstaCliError(
            f"Black-box URL '{path}' is not registered in this workspace.{hint} "
            "Run 'asta project add <url> --black-box --confirm-ownership' first.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="project_not_found",
            data={"project_path": str(path)},
            command="inspect",
        )
    else:
        path_obj = Path(path)
        if not path_obj.exists() or not path_obj.is_dir():
            raise AstaCliError(
                f"Project path does not exist or is not a directory: {path}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="path_not_found",
                data={"project_path": str(path)},
                command="inspect",
            )

    # Detect project profile (deterministic, no module import)
    result = inspect_project(str(path_obj))

    lang_facts = result.get_facts_by_category("language")
    fw_facts = result.get_facts_by_category("framework")
    manifest_facts = result.get_facts_by_category("manifest")
    build_facts = result.get_facts_by_category("build_command")
    test_facts = result.get_facts_by_category("test_command")
    dep_facts = result.get_facts_by_category("dependency")

    primary_fact = next((f for f in lang_facts if f.name == "primary"), None)
    data: dict[str, object] = {
        "project_path": result.project_path,
        "intake_mode": registered.intake_mode if registered else "local",
        "target_url": registered.target_url if registered else None,
        "detected_type": primary_fact.value if primary_fact else "unknown",
        "language": primary_fact.name if primary_fact else "unknown",
        "confidence": primary_fact.confidence.value if primary_fact else "unknown",
        "frameworks": [f.name for f in fw_facts],
        "manifests": [f.name for f in manifest_facts],
        "build_commands": [f.name for f in build_facts],
        "test_commands": [f.name for f in test_facts],
        "dependencies": [f.name for f in dep_facts],
        "unknown_facts": [str(f) for f in result.unknown_facts],
    }

    if crawl_live:
        if registered is None or not registered.target_url:
            raise AstaCliError(
                "Live --crawl requires a registered --black-box project with target_url (run 'asta project add <url> --black-box --confirm-ownership' first).",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="black_box_required",
                command="inspect",
            )
        from asta.adapters.playwright_crawler import BlackBoxCrawlConfig, crawl_black_box_target
        from asta.configuration import load_project_configuration

        cfg_data = load_project_configuration(path_obj) or {}
        api_cfg = cfg_data.get("api") or {}
        auth_cfg = cfg_data.get("auth") or {}
        host = (urlsplit(registered.target_url).hostname or "").lower()
        is_loopback = host in {"localhost", "127.0.0.1", "::1"}
        try:
            pages = crawl_black_box_target(
                workspace_path=workspace_path,
                project_id=registered.id,
                config=BlackBoxCrawlConfig(
                    target_url=registered.target_url,
                    max_pages=max_pages,
                    max_depth=max_depth,
                    allow_private_targets=bool(api_cfg.get("allow_private_targets", is_loopback)),
                    allow_loopback_targets=bool(api_cfg.get("allow_loopback_targets", is_loopback)),
                    storage_state_ref=auth_cfg.get("storage_state_ref"),
                ),
            )
            data["pages"] = [p.model_dump() for p in pages]
            failed_pages = [p for p in pages if p.status_code is None or p.status_code >= 500]
            if failed_pages:
                sample = failed_pages[0]
                err_hint = (
                    f" ({sample.console_errors[0]})" if sample.console_errors else ""
                )
                data["crawl_warnings"] = [
                    f"{len(failed_pages)}/{len(pages)} crawled page(s) failed with HTTP "
                    f"{sample.status_code or 'error'}{err_hint}."
                ]
        except Exception as exc:
            raise AstaCliError(
                f"Sandboxed Playwright crawl failed: {exc}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="crawl_failed",
                error_code="crawl_failed",
                command="inspect",
            ) from exc

    if include_context:
        from asta.adapters.playwright_crawler import load_page_contexts

        stored_pages = (
            load_page_contexts(workspace_path, registered.id) if registered is not None else []
        )
        bundle = extract_project_context(
            str(path_obj),
            project_id=registered.id if registered else None,
            pages=stored_pages,
        )
        if registered is not None:
            save_project_context(workspace_path, registered.id, bundle)
        data["context_bundle"] = bundle.model_dump()

    if spec_files:
        from asta.oracle_extractor import extract_oracles_from_files, save_project_oracles

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            workspace_path,
            path_obj,
            ai_enabled=ai_enabled,
            json_mode=json_mode,
            purpose="AI normalization",
            model_override=model_override,
        )

        try:
            oracle_bundle = extract_oracles_from_files(
                list(spec_files),
                llm_client=llm_client,
                ai_enabled=effective_ai,
                project_id=registered.id if registered else None,
                confirm_remote_cb=confirm_remote_cb,
            )
            if registered is not None:
                save_project_oracles(workspace_path, registered.id, oracle_bundle)
            data["oracles"] = oracle_bundle.model_dump()
        except Exception as exc:
            raise AstaCliError(
                f"Spec oracle extraction failed: {exc}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_spec",
                command="inspect",
            ) from exc

    if not json_mode:
        click.echo("--- Project Profile ---")
        click.echo(f"Path: {result.project_path}")
        if registered and registered.target_url:
            click.echo(f"Target URL ({registered.intake_mode}): {registered.target_url}")
        for fact in lang_facts:
            if fact.name == "primary":
                click.echo(f"Detected type: {fact.value}")
                click.echo(f"Language: {fact.name}")
        if fw_facts:
            click.echo(f"Frameworks: {', '.join(f.name for f in fw_facts)}")
        if manifest_facts:
            click.echo(f"Manifests found: {', '.join(f.name for f in manifest_facts)}")
        if build_facts:
            click.echo(f"Build commands: {', '.join(f.name for f in build_facts)}")
        if test_facts:
            click.echo(f"Test commands: {', '.join(f.name for f in test_facts)}")
        if dep_facts:
            click.echo(f"Dependencies: {', '.join(f.name for f in dep_facts)}")
        if "context_bundle" in data:
            cb = data["context_bundle"]
            assert isinstance(cb, dict)
            click.echo(
                f"Symbol context: {len(cb.get('modules', []))} module(s), {cb.get('total_chars', 0)}/{cb.get('char_budget', 0)} chars"
            )
        if "oracles" in data:
            ob = data["oracles"]
            assert isinstance(ob, dict)
            click.echo(f"Requirement oracles: {len(ob.get('oracles', []))} extracted")
        if "pages" in data:
            pgs = data["pages"]
            assert isinstance(pgs, list)
            click.echo(f"Crawled pages: {len(pgs)}")
            for warning in data.get("crawl_warnings") or []:
                click.echo(f"Warning: {warning}")
        for fact in lang_facts:
            if fact.name == "primary":
                click.echo(f"Confidence: {fact.confidence.value}")
        if result.unknown_facts:
            click.echo("")
            click.echo("--- Unknown (remain unknown) ---")
            for fact in result.unknown_facts:
                click.echo(f"  - {fact}")

    finish_command(
        json_mode=json_mode,
        command="inspect",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
