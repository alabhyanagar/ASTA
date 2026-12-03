#!/usr/bin/env python3
"""ASTA M1 Inspect Command."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import EXIT_BLOCKED_OR_INVALID, EXIT_SUCCESS, AstaCliError, finish_command
from asta.inspection import inspect_project


@click.command("inspect", help="Inspect project profile")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_inspect(path: str | None, json_mode: bool) -> None:
    """Inspect project profile without executing project modules.

    \b
    Examples:
        asta inspect /path/to/project
        asta inspect /path/to/project --json
    """
    if path is None:
        if json_mode:
            raise AstaCliError(
                "Project path is required when --json is enabled.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_argument",
                command="inspect",
            )
        path = click.prompt("Project path", type=str)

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
    data = {
        "project_path": result.project_path,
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

    if not json_mode:
        click.echo("--- Project Profile ---")
        click.echo(f"Path: {result.project_path}")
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
