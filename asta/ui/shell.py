"""Interactive terminal UI shell for ASTA built on Rich and prompt_toolkit."""

from __future__ import annotations

import contextlib
import html
import io
import os
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.shortcuts import CompleteStyle, PromptSession
from rich import box
from rich.console import Console
from rich.markup import escape as escape_markup
from rich.panel import Panel
from rich.table import Table

from asta import __version__
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_CANCELLED,
    EXIT_INTERNAL_ERROR,
    KNOWN_TOP_LEVEL_COMMANDS,
    AstaCliError,
)
from asta.commands.plan import summarize_project_plans
from asta.models import Project, resolve_workspace_path, validate_run_name_available
from asta.reporting import ReportComposer
from asta.scope import propose_scope_from_nl

SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/projects", "[name|id]", "List projects and switch the active project"),
    ("/add", "<path|url> [opts]", "Register a local project folder or --black-box URL"),
    ("/inspect", "[path] [opts]", "Inspect project structure or crawl URL (read-only)"),
    ("/plans", "[rev|name]", "Inspect saved plan revisions and switch active plan"),
    ("/plan", "[opts]", "Create a new plan (--name, --types, --list, --select)"),
    ("/approve", "[opts]", "Review and approve checks (--plan, --exclude, --confirm-all)"),
    ("/run", "[opts]", "Run approved checks in Docker (--name, --plan, --types)"),
    ("/rerun", "[opts]", "Rerun checks preserving prior attempts (--name, --flake-check)"),
    ("/test", "[opts]", "All-in-one inspect, plan, approve, and run workflow"),
    ("/runs", "[all]", "List saved runs with Run Name, Run ID, Verdict, and Coverage"),
    ("/status", "[opts]", "Show latest run status or --list all runs"),
    ("/diff", "[run_a] [run_b]", "Compare two runs by Run Name or Run ID"),
    ("/report", "[opts]", "Generate/replay run reports (--run-id, --format bug-cards)"),
    ("/cancel", "[path]", "Cancel active run and clean up sandbox containers"),
    ("/suggest", "[path]", "Suggest uncovered test capabilities"),
    ("/understand", "[path] [opts]", "Index codebase and extract use cases"),
    ("/usecases", "[path] [opts]", "List/review extracted use cases"),
    ("/cases", "[path] [opts]", "Design/review structured test cases"),
    ("/codegen", "[path] [opts]", "Generate/review/apply test code from approved cases"),
    ("/defects", "[path] [opts]", "List/show/export defects; close/confirm severity"),
    ("/retest", "[path] [opts]", "Rerun failed/error cases; update defects (--run-id, --defect)"),
    ("/mutation", "[path]", "Show latest mutation score and survivors (read-only)"),
    ("/protocol", "[path]", "Show latest protocol results (read-only)"),
    ("/async", "[path]", "Show latest async results (read-only)"),
    ("/authz", "[path]", "Show latest AuthZ/IDOR results (read-only)"),
    ("/load", "[path]", "Show latest bounded load results (read-only)"),
    ("/iac", "[path]", "Show latest IaC findings (read-only)"),
    ("/mobile", "[path]", "Show latest mobile results (read-only)"),
    ("/mocks", "<generate|list|show|approve|reject|edit> [path] [opts]", "Review/approve sandbox mock stubs"),
    ("/draft", "[path]", "Draft test scaffolding safely inside .asta/"),
    ("/explore", "[path|url] [opts]", "Run bounded exploratory Playwright agent in Docker"),
    ("/fix", "[path] --allow-source-fix", "Draft & Docker-verify isolated APP_BUG patch (opt-in)"),
    ("/heal", "[path] [opts]", "Heal broken imports/syntax/fixtures in .asta/drafts/"),
    ("/ai", "[setup|status|disable] [opts]", "Configure or inspect single-API AI integration"),
    ("/init", "[path] [opts]", "Generate schema-v1 asta.toml from inspection"),
    ("/mcp", "", "Launch ASTA MCP stdio server"),
    ("/clear", "", "Clear screen and reprint the ASTA header"),
    ("/help", "", "Show interactive slash commands and examples"),
    ("/exit", "", "Exit the interactive ASTA shell"),
)

# Options that consume one following token (used so `asta <cmd> --opt val` detects missing positional PATH).
_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "project": frozenset({"--name", "--types", "--risk-approval", "--timeout-seconds", "--max-workers", "--status", "--storage-state-ref"}),
    "add": frozenset({"--types", "--risk-approval", "--storage-state-ref"}),
    "inspect": frozenset({"--spec", "--max-pages", "--max-depth", "--model"}),
    "plan": frozenset(
        {
            "--risk-approval",
            "--types",
            "--target-url",
            "--openapi-spec",
            "--start-cmd",
            "--health-url",
            "--sidecar-port",
            "--service-sidecar",
            "--changed-since",
            "--shard",
            "--nl",
            "--name",
            "--select",
            "--import-spec",
            "--include-drafts",
            "--from-run",
            "--model",
            "--techniques",
            "--mutation-paths",
            "--mutation-max-mutants",
            "--mutation-timeout-seconds",
            "--mutation-per-mutant-timeout-seconds",
            "--requires-mocks",
            "--mock-expect",
            "--mock-runtime",
            "--protocol-check",
            "--async-check",
            "--mobile-check",
        }
    ),
    "approve": frozenset(
        {
            "--exclude",
            "--plan",
            "--include-drafts",
            "--approve-recommendation",
            "--decline-recommendation",
        }
    ),
    "run": frozenset({"--types", "--timeout", "--max-workers", "--plan", "--name", "--run-name"}),
    "rerun": frozenset({"--types", "--plan", "--name", "--run-name", "--timeout", "--max-workers"}),
    "test": frozenset(
        {
            "--types",
            "--level",
            "--changed-since",
            "--shard",
            "--start-cmd",
            "--health-url",
            "--sidecar-port",
            "--service-sidecar",
            "--timeout",
            "--max-workers",
            "--name",
            "--run-name",
            "--model",
            "--focus",
            "--max-files",
            "--include-drafts",
        }
    ),
    "report": frozenset({"--run-id", "--format", "--output-dir", "--model"}),
    "diff": frozenset({"--project"}),
    "suggest": frozenset({"--model"}),
    "understand": frozenset({"--spec", "--model"}),
    "usecases": frozenset({"--show", "--approve", "--reject", "--edit", "--title", "--goal", "--status"}),
    "cases": frozenset({"--types", "--level", "--techniques", "--show", "--approve", "--reject", "--edit", "--title", "--expected", "--status", "--type", "--technique", "--execution", "--export", "--model"}),
    "codegen": frozenset({"--show", "--approve", "--reject", "--export", "--model", "--pr-provider", "--pr-target", "--pr-base", "--credential-ref", "--api-base", "--remote", "--run-timeout"}),
    "defects": frozenset({"--show", "--export", "--output-dir", "--close", "--severity", "--status", "--run-id"}),
    "retest": frozenset({"--run-id", "--defect", "--name", "--run-name"}),
    "mocks": frozenset({"--service", "--openapi", "--method", "--path-pattern", "--status-code", "--body-json", "--delay-ms", "--fault"}),
    "draft": frozenset(
        {
            "--output-dir",
            "-o",
            "--spec",
            "--import-spec",
            "--model",
            "--focus",
            "--max-files",
            "--max-heal-attempts",
        }
    ),
    "explore": frozenset(
        {
            "--target-url",
            "--max-steps",
            "--max-wall-clock",
            "--max-files",
            "--focus",
            "--output-dir",
            "-o",
            "--start-cmd",
            "--health-url",
            "--sidecar-port",
            "--model",
        }
    ),
    "fix": frozenset(
        {
            "--run-id",
            "--bug-id",
            "--selector",
            "--export",
            "--max-wall-clock",
            "--model",
        }
    ),
    "heal": frozenset(
        {
            "--draft-dir",
            "--output-dir",
            "-o",
            "--max-attempts",
            "--max-wall-clock",
            "--max-tokens",
            "--model",
        }
    ),
    "ai": frozenset({"--endpoint", "--model", "--provider", "--api-key-env", "--workspace", "--path"}),
    "init": frozenset({"--output", "-o", "--format"}),
    "mcp": frozenset({"--workspace"}),
    "cancel": frozenset({"--run-id"}),
    "status": frozenset({"--run-id"}),
}


def _split_shell_tokens(raw: str) -> list[str]:
    """Tokenize interactive input while preserving Windows backslash paths."""
    tokens = shlex.split(raw, posix=(os.name != "nt"))
    if os.name == "nt":
        cleaned: list[str] = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                tok = tok[1:-1]
            cleaned.append(tok)
        return cleaned
    return tokens


def _args_have_positional(cmd: str, args: list[str]) -> bool:
    """Return True if argv already contains a non-option positional argument."""
    value_opts = _VALUE_OPTIONS.get(cmd, frozenset())
    skip_next = False
    for token in args:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            return True
        if token.startswith("-"):
            opt_name = token.split("=", 1)[0]
            if "=" not in token and opt_name in value_opts:
                skip_next = True
            continue
        return True
    return False


def _extract_first_positional(cmd: str, args: list[str]) -> str | None:
    """Return the first non-option positional argument after skipping flag values."""
    value_opts = _VALUE_OPTIONS.get(cmd, frozenset())
    skip_next = False
    for token in args:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            return None
        if token.startswith("-"):
            opt_name = token.split("=", 1)[0]
            if "=" not in token and opt_name in value_opts:
                skip_next = True
            continue
        return token
    return None


class AstaSlashCompleter(Completer):
    """Live slash-command and argument completer for AstaInteractiveShell."""

    def __init__(self, shell: AstaInteractiveShell) -> None:
        self.shell = shell

    def get_completions(self, document, complete_event):  # type: ignore[override]
        text = document.text_before_cursor
        if not text.startswith("/"):
            return

        if " " not in text:
            word = text.lower()
            for cmd, _args, desc in SLASH_COMMANDS:
                if cmd.startswith(word):
                    yield Completion(cmd, start_position=-len(text), display_meta=desc)
            return

        cmd_part, rest = text.split(" ", 1)
        cmd = cmd_part.lower()
        current_word = rest.split()[-1] if rest and not rest.endswith(" ") else ""

        if cmd in {"/projects"}:
            for proj in Project.list_all(self.shell.workspace_path):
                if proj.name.lower().startswith(current_word.lower()) or proj.id.startswith(current_word):
                    yield Completion(
                        proj.name,
                        start_position=-len(current_word),
                        display_meta=f"{proj.id} ({proj.status})",
                    )
        elif cmd in {"/plans", "/plan", "/approve", "/run", "/rerun"}:
            proj = self.shell.get_active_project()
            if proj is not None:
                for p in proj.list_plans(self.shell.workspace_path):
                    rev_str = str(p.plan_revision)
                    if rev_str.startswith(current_word):
                        yield Completion(
                            rev_str,
                            start_position=-len(current_word),
                            display_meta=p.plan_name or ", ".join(p.scope_types),
                        )
                    if p.plan_name and p.plan_name.lower().startswith(current_word.lower()):
                        yield Completion(
                            p.plan_name,
                            start_position=-len(current_word),
                            display_meta=f"rev {p.plan_revision} ({', '.join(p.scope_types)})",
                        )
        elif cmd in {"/diff", "/report"}:
            runs = self.shell.discover_project_runs(project_only=False)
            for summary, proj in runs[:25]:
                run_name = summary.get("run_name")
                run_id = str(summary.get("run_id") or "")
                verdict = str(summary.get("verdict") or summary.get("status") or "")
                if run_name and run_name.lower().startswith(current_word.lower()):
                    yield Completion(
                        run_name,
                        start_position=-len(current_word),
                        display_meta=f"{run_id[:10]} | {proj.get('name', '')} | {verdict}",
                    )
                if run_id.startswith(current_word):
                    yield Completion(
                        run_id,
                        start_position=-len(current_word),
                        display_meta=f"{run_name or '-'} | {proj.get('name', '')} | {verdict}",
                    )


class AstaInteractiveShell:
    """Antigravity / Claude Code-inspired interactive CLI experience for ASTA."""

    def __init__(
        self,
        *,
        workspace_path: Path | None = None,
        initial_project: str | None = None,
        console: Console | None = None,
        read_line: Callable[[str], str] | None = None,
        confirm_fn: Callable[[str, bool], bool] | None = None,
    ) -> None:
        self.workspace_path = (workspace_path or resolve_workspace_path()).resolve()
        self.console = console or Console(highlight=False)
        self._custom_read_line = read_line
        self._custom_confirm = confirm_fn
        self._session: PromptSession | None = None
        self.active_project_id: str | None = None
        self._init_active_project(initial_project)

    def _init_active_project(self, initial_project: str | None) -> None:
        if initial_project:
            proj = Project.load(initial_project, self.workspace_path)
            if proj is not None:
                self.active_project_id = proj.id
                return
        projects = Project.list_all(self.workspace_path)
        active_projects = [p for p in projects if p.status == "active"]
        if len(active_projects) == 1:
            self.active_project_id = active_projects[0].id
        elif len(projects) == 1:
            self.active_project_id = projects[0].id

    def get_active_project(self) -> Project | None:
        """Load the currently selected active project, if any."""
        if not self.active_project_id:
            return None
        proj = Project.load(self.active_project_id, self.workspace_path)
        if proj is None:
            self.active_project_id = None
        return proj

    def discover_project_runs(self, *, project_only: bool = True) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Discover saved runs sorted newest-first."""
        discovered = ReportComposer(self.workspace_path).discover_runs()
        active = self.get_active_project() if project_only else None
        if active is not None:
            discovered = [item for item in discovered if str(item[0].get("project_id") or "") == active.id]
        discovered.sort(
            key=lambda item: str(
                item[0].get("started_at")
                or item[0].get("started")
                or item[0].get("completed_at")
                or ""
            ),
            reverse=True,
        )
        return [(summary, proj) for summary, proj, _ in discovered]

    def status_summary_parts(self) -> dict[str, str]:
        """Build concise workspace/project/plan/run status strings."""
        proj = self.get_active_project()
        ws_label = self.workspace_path.name or str(self.workspace_path)
        if proj is None:
            all_projs = Project.list_all(self.workspace_path)
            return {
                "workspace": ws_label,
                "project": f"none ({len(all_projs)} saved)" if all_projs else "none",
                "plan": "-",
                "last_run": "-",
            }

        plan_rows = summarize_project_plans(proj, self.workspace_path)
        active_plan_row = next((r for r in plan_rows if r["active"]), None)
        if active_plan_row is not None:
            rev = active_plan_row["plan_revision"]
            pname = f" ({active_plan_row['plan_name']})" if active_plan_row.get("plan_name") else ""
            plan_text = f"rev {rev}{pname} [{active_plan_row['approval_status']}]"
        else:
            plan_text = "none"

        runs = self.discover_project_runs(project_only=True)
        if runs:
            latest = runs[0][0]
            run_label = latest.get("run_name") or str(latest.get("run_id") or "-")
            last_run_text = f"{run_label} ({latest.get('status', '?')})"
        else:
            last_run_text = "none"

        return {
            "workspace": ws_label,
            "project": f"{proj.name} ({proj.intake_mode})",
            "plan": plan_text,
            "last_run": last_run_text,
        }

    def render_header(self) -> None:
        """Render the branded ASTA welcome header panel."""
        parts = self.status_summary_parts()
        body = (
            f"[bold cyan]ASTA Interactive Shell[/bold cyan] [dim]v{__version__}[/dim]\n"
            f"[dim]Workspace:[/dim] {self.workspace_path}\n"
            f"[dim]Project:[/dim]   {parts['project']}  |  [dim]Plan:[/dim] {parts['plan']}  |  "
            f"[dim]Last Run:[/dim] {parts['last_run']}\n"
            f"[dim]Policy:[/dim]    Deterministic execution — AI assists drafting/advisory only, never pass/fail (DockerSandbox)  •  "
            f"Type [bold]/help[/bold] for slash commands or press [bold]Tab[/bold]"
        )
        self.console.print(Panel.fit(body, border_style="cyan", box=box.ROUNDED, padding=(0, 1)))

    def _bottom_toolbar(self) -> HTML:
        parts = self.status_summary_parts()
        return HTML(
            f" <b>WS:</b> {html.escape(parts['workspace'])} "
            f"| <b>Project:</b> {html.escape(parts['project'])} "
            f"| <b>Plan:</b> {html.escape(parts['plan'])} "
            f"| <b>Run:</b> {html.escape(parts['last_run'])} "
            f"| <i>/help • /projects • /plans • /diff • /exit</i> "
        )

    def _read_prompt(self, prompt_text: str) -> str:
        if self._custom_read_line is not None:
            return self._custom_read_line(prompt_text)

        if self._session is None and sys.stdin.isatty() and sys.stdout.isatty():
            try:
                self._session = PromptSession(
                    history=InMemoryHistory(),
                    auto_suggest=AutoSuggestFromHistory(),
                    completer=AstaSlashCompleter(self),
                    complete_while_typing=True,
                    complete_style=CompleteStyle.MULTI_COLUMN,
                )
            except Exception:
                self._session = None

        if self._session is not None:
            proj = self.get_active_project()
            prompt_html = (
                f"<ansicyan><b>asta</b></ansicyan> [<ansigreen>{html.escape(proj.name)}</ansigreen>] &gt; "
                if proj is not None
                else "<ansicyan><b>asta</b></ansicyan> &gt; "
            )
            return self._session.prompt(
                HTML(prompt_html) if prompt_text == "" else prompt_text,
                bottom_toolbar=self._bottom_toolbar,
            )

        return input(prompt_text or "asta > ")

    def _ask_optional(self, question: str) -> str:
        try:
            if self._custom_read_line is not None:
                return self._custom_read_line(question).strip()
            if self._session is not None:
                return self._session.prompt(question, bottom_toolbar=self._bottom_toolbar).strip()
            return input(question).strip()
        except (EOFError, KeyboardInterrupt):
            return ""

    def _confirm(self, question: str, default: bool = False) -> bool:
        if self._custom_confirm is not None:
            return self._custom_confirm(question, default)
        suffix = "[Y/n]" if default else "[y/N]"
        ans = self._ask_optional(f"{question} {suffix}: ").lower()
        if not ans:
            return default
        return ans in {"y", "yes"}

    def _invoke_cli(self, argv: list[str]) -> int:
        """Execute an ASTA Click command cleanly without terminating the REPL.

        AstaGroup.main already prints exactly one error (usage, CLI error,
        abort, or internal) before re-raising in non-standalone mode, so the
        shell must never print it again — doing so showed every error twice
        (once plain, once red). The shell only maps the exception to the
        exit-code contract and keeps the REPL alive.
        """
        from asta.cli import cli

        def _run() -> int:
            try:
                cli.main(args=argv, prog_name="asta", standalone_mode=False)
                return 0
            except SystemExit as exc:
                return int(exc.code) if isinstance(exc.code, int) else 0
            except KeyboardInterrupt:
                return EXIT_CANCELLED
            except AstaCliError as exc:
                return int(exc.exit_code)
            except click.Abort:
                return EXIT_CANCELLED
            except click.ClickException:
                return EXIT_BLOCKED_OR_INVALID
            except Exception:
                # AstaGroup already printed "Internal error: ...".
                return EXIT_INTERNAL_ERROR

        if self._custom_read_line is None and self.console.file is sys.stdout:
            return _run()

        buf = io.StringIO()
        # Capture stderr too: Click errors are written there, and letting
        # them escape while also buffering stdout printed errors twice.
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = _run()
        output = buf.getvalue().rstrip()
        if output:
            self.console.print(output, markup=False)
        return code

    def _target_for_active_project(self) -> str | None:
        proj = self.get_active_project()
        if proj is None:
            return None
        if proj.intake_mode == "black_box" and proj.target_url:
            return proj.target_url
        return proj.source_path

    def _normalize_approve_args(self, args: list[str]) -> list[str]:
        """Convert `/approve <plan_name_or_rev>` to `--plan <...>` when active project matches."""
        if any(a == "--plan" or a.startswith("--plan=") for a in args):
            return args
        proj = self.get_active_project()
        if proj is None:
            return args
        value_opts = _VALUE_OPTIONS.get("approve", frozenset())
        positional_indices: list[int] = []
        skip_next = False
        for idx, token in enumerate(args):
            if skip_next:
                skip_next = False
                continue
            if token.startswith("-"):
                opt_name = token.split("=", 1)[0]
                if "=" not in token and opt_name in value_opts:
                    skip_next = True
                continue
            positional_indices.append(idx)
        if len(positional_indices) != 1:
            return args
        pos = args[positional_indices[0]]
        if pos.startswith((".", "/", "\\", "http://", "https://")) or pos.startswith("proj_"):
            return args
        if Project.load(pos, self.workspace_path) is not None:
            return args
        if Path(pos).exists():
            return args
        rewritten = [*args[: positional_indices[0]], "--plan", pos, *args[positional_indices[0] + 1 :]]
        return rewritten

    def _inject_project_if_missing(self, cmd: str, args: list[str]) -> list[str]:
        if cmd == "approve":
            args = self._normalize_approve_args(args)
        if cmd in {"inspect", "plan", "approve", "run", "rerun", "suggest", "draft", "explore", "fix", "heal", "test", "understand", "usecases", "cases", "codegen"}:
            if not _args_have_positional(cmd, args):
                target = self._target_for_active_project()
                if target is not None:
                    return [cmd, target, *args]
        if cmd in {"report", "status", "cancel"}:
            # Don't inject project if --run-id, --list, or --all is present (allows cross-project queries)
            value_opts = _VALUE_OPTIONS.get(cmd, frozenset())
            has_special_flag = any(
                arg in ("--run-id", "--list", "--all") or arg.startswith("--run-id=")
                for arg in args
            )
            # Also check for value options
            skip_next = False
            for token in args:
                if skip_next:
                    skip_next = False
                    continue
                if token.startswith("-"):
                    opt_name = token.split("=", 1)[0]
                    if "=" not in token and opt_name in value_opts:
                        skip_next = True
                    if opt_name in {"--run-id", "--list", "--all"}:
                        has_special_flag = True
                    continue
                has_special_flag = True
            if has_special_flag:
                return [cmd, *args]
            if not _args_have_positional(cmd, args):
                target = self._target_for_active_project()
                if target is not None:
                    return [cmd, target, *args]
        return [cmd, *args]

    def _render_help(self) -> None:
        table = Table(title="ASTA Interactive Commands", show_header=True, header_style="bold cyan")
        table.add_column("Command", style="bold")
        table.add_column("Arguments")
        table.add_column("Description")
        for cmd, args_hint, desc in SLASH_COMMANDS:
            table.add_row(cmd, args_hint, desc)
        self.console.print(table)
        self.console.print(
            "[dim]Tip: You can also type raw CLI commands (e.g. 'project list', 'status --list') "
            "or a natural-language test request (e.g. 'run unit and api checks').[/dim]"
        )

    def _handle_mutation(self, args: list[str]) -> None:
        """Read-only latest mutation score/survivors for a project."""
        target = args[0] if args else self._target_for_active_project()
        proj = Project.load(target, self.workspace_path) if target else None
        if proj is None:
            self.console.print(
                "[red]No project selected. Use /mutation <path> or "
                "/projects to select one.[/red]")
            return
        from asta.api.routers.mocks import mutation_payload

        payload = mutation_payload(self.workspace_path, proj)
        if not payload.get("measured"):
            self.console.print(
                "Mutation score: not measured (plan with "
                "--types unit --techniques mutation, approve, run).")
            return
        counts = payload.get("counts") or {}
        self.console.print(
            f"Mutation score: {payload.get('mutation_score_label')} "
            f"(killed={counts.get('killed', 0)}, "
            f"survived={counts.get('survived', 0)}, "
            f"timeout={counts.get('timeout', 0)}, "
            f"no_coverage={counts.get('no_coverage', 0)})")
        for mutant in payload.get("survivors") or []:
            self.console.print(
                f"  survivor {mutant.get('file')}:{mutant.get('line')} "
                f"{mutant.get('operator')} "
                f"{mutant.get('original')} -> {mutant.get('mutated')}"
                + (f" suggested={mutant['suggested_case_id']}"
                   if mutant.get("suggested_case_id") else ""))

    def _handle_protocol_async(self, args: list[str], *, kind: str) -> None:
        """Read-only latest protocol/async results for a project."""
        target = args[0] if args else self._target_for_active_project()
        proj = Project.load(target, self.workspace_path) if target else None
        if proj is None:
            self.console.print(
                f"[red]No project selected. Use /{kind} <path> or "
                "/projects to select one.[/red]")
            return
        from asta.api.routers.protocols import (
            async_payload,
            discovery_payload,
            protocol_payload,
        )

        if kind in {"authz", "load", "iac"}:
            from asta.api.routers.protocols import m5d_payload

            payload = m5d_payload(self.workspace_path, proj, kind=kind)
        elif kind == "mobile":
            from asta.api.routers.protocols import mobile_payload

            payload = mobile_payload(self.workspace_path, proj)
        else:
            payload = (
                protocol_payload(self.workspace_path, proj)
                if kind == "protocol"
                else async_payload(self.workspace_path, proj)
            )
        if not payload.get("measured"):
            self.console.print(str(payload.get("notice")))
        else:
            for line in payload.get("summary_lines") or []:
                self.console.print(line)
            groups = (
                list((payload.get("protocols") or {}).values())
                if kind == "protocol"
                else list((payload.get("groups") or {}).values())
                if kind in {"authz", "load", "iac", "mobile"}
                else [payload.get("async") or {}]
            )
            for group in groups:
                for result in group.get("results") or []:
                    self.console.print(
                        f"  {result.get('kind')} {result.get('id')}: "
                        f"{result.get('status')}"
                        + (f" — {result['first_error']}"
                           if result.get("first_error") else "")
                        + (f" — {result['unsupported_reason']}"
                           if result.get("unsupported_reason") else ""))
        discovery = discovery_payload(self.workspace_path, proj)
        if discovery.get("total"):
            self.console.print(
                f"Discovery evidence: {discovery['total']} signal(s) "
                f"{discovery.get('by_group')}")

    def _handle_mocks(self, args: list[str]) -> None:
        """Route /mocks <subcommand> to the CLI, injecting active project."""
        subcommands = {"generate", "list", "show", "approve", "reject", "edit"}
        if not args or args[0] not in subcommands:
            self.console.print(
                "[red]Usage: /mocks <generate|list|show|approve|reject|edit> "
                "[path] [opts][/red]")
            return
        sub, rest = args[0], list(args[1:])
        # Inject active project when the next token is not a path-like
        # positional (show/approve/reject/edit take a stub id after path).
        target = self._target_for_active_project()
        first = rest[0] if rest else None
        looks_like_path = bool(first) and (
            first.startswith((".", "/", "\\")) or Path(first).exists())
        if target and not looks_like_path:
            rest = [target, *rest]
        self._invoke_cli(["mocks", sub, *rest])

    def _handle_projects(self, args: list[str]) -> None:
        projects = Project.list_all(self.workspace_path)
        if not projects:
            self.console.print(
                Panel(
                    "No registered projects in this workspace.\nRun [bold]/add <path_or_url>[/bold] to register one.",
                    title="Projects",
                    border_style="yellow",
                )
            )
            return

        if args:
            query = args[0].strip()
            match = Project.load(query, self.workspace_path)
            if match is None:
                lowered = query.lower()
                match = next(
                    (p for p in projects if p.name.lower() == lowered or p.id == query),
                    None,
                )
            if match is not None:
                self.active_project_id = match.id
                self.console.print(
                    f"[green]Active project switched to[/green] [bold]{match.name}[/bold] ({match.id})"
                )
                return
            self.console.print(f"[red]Project '{query}' not found.[/red]")
            return

        table = Table(title=f"Registered Projects ({len(projects)})", show_header=True, header_style="bold cyan")
        table.add_column("#", justify="right")
        table.add_column("Active", justify="center")
        table.add_column("Name", overflow="fold")
        table.add_column("ID", overflow="fold")
        table.add_column("Status")
        table.add_column("Scope")
        table.add_column("Target", overflow="fold")
        for idx, proj in enumerate(projects, start=1):
            marker = "*" if proj.id == self.active_project_id else ""
            target = proj.target_url if proj.intake_mode == "black_box" and proj.target_url else proj.source_path
            table.add_row(
                str(idx),
                marker,
                proj.name,
                proj.id,
                proj.status,
                ", ".join(proj.scope.types) or "-",
                target or "",
            )
        self.console.print(table)
        choice = self._ask_optional("Switch project by # or name (Enter to keep current): ")
        if not choice:
            return
        selected: Project | None = None
        if choice.isdigit():
            pos = int(choice)
            if 1 <= pos <= len(projects):
                selected = projects[pos - 1]
        if selected is None:
            selected = next(
                (p for p in projects if p.name.lower() == choice.lower() or p.id == choice),
                None,
            )
        if selected is None:
            self.console.print(f"[red]Invalid selection: {choice}[/red]")
            return
        self.active_project_id = selected.id
        self.console.print(
            f"[green]Active project:[/green] [bold]{selected.name}[/bold] ({selected.id})"
        )

    def _handle_plans(self, args: list[str]) -> None:
        proj = self.get_active_project()
        if proj is None:
            self.console.print("[yellow]No active project. Use /projects or /add <path> first.[/yellow]")
            return

        rows = summarize_project_plans(proj, self.workspace_path)
        if not rows:
            self.console.print(
                f"[yellow]No saved plans for '{proj.name}'. Run /plan --types unit,integration first.[/yellow]"
            )
            return

        target = self._target_for_active_project() or proj.source_path
        if args:
            self._invoke_cli(["plan", target, "--select", args[0]])
            return

        table = Table(
            title=f"Saved Plans for '{proj.name}' ({len(rows)})",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("#", justify="right")
        table.add_column("Active", justify="center")
        table.add_column("Rev", justify="right")
        table.add_column("Name", overflow="fold")
        table.add_column("Scope")
        table.add_column("Checks", justify="right")
        table.add_column("Approval")
        table.add_column("Hash")
        for idx, row in enumerate(rows, start=1):
            table.add_row(
                str(idx),
                "*" if row["active"] else "",
                str(row["plan_revision"]),
                row["plan_name"] or "-",
                ", ".join(row["scope_types"]) or "-",
                str(row["included_count"]),
                row["approval_status"],
                row["content_hash"][:12],
            )
        self.console.print(table)
        choice = self._ask_optional("Switch plan by # / revision / name (Enter to keep current): ")
        if not choice:
            return
        selector = choice
        if choice.isdigit():
            pos = int(choice)
            # If user entered a list index distinct from revision, still allow exact revision first
            exact_rev = next((r for r in rows if str(r["plan_revision"]) == choice), None)
            if exact_rev is None and 1 <= pos <= len(rows):
                selector = str(rows[pos - 1]["plan_revision"])
        self._invoke_cli(["plan", target, "--select", selector])

    def _handle_runs(self, args: list[str]) -> None:
        show_all = any(a.lower() in {"all", "--all"} for a in args)
        extra_flags = [a for a in args if a.lower() not in {"all", "--all"}]
        proj = self.get_active_project()
        if proj is not None and not show_all:
            target = self._target_for_active_project() or proj.source_path
            self._invoke_cli(["status", target, "--list", *extra_flags])
        else:
            self._invoke_cli(["status", "--list", *extra_flags])

    def _handle_diff(self, args: list[str]) -> None:
        proj = self.get_active_project()
        target = self._target_for_active_project()
        # Separate positionals from flags, filtering out --project (and its value) when re-injecting.
        positional: list[str] = []
        extra_opts: list[str] = []
        project_value: str | None = None
        i = 0
        while i < len(args):
            token = args[i]
            if token.startswith("--project="):
                project_value = token.split("=", 1)[1]
                i += 1
                continue
            if token == "--project":
                if i + 1 < len(args):
                    project_value = args[i + 1]
                    i += 2
                else:
                    i += 1
                continue
            if token.startswith("-"):
                extra_opts.append(token)
                i += 1
                continue
            positional.append(token)
            i += 1

        if len(positional) >= 2:
            cli_args = ["diff", positional[0], positional[1]]
            if project_value is not None:
                cli_args.extend(["--project", project_value])
            elif target is not None:
                cli_args.extend(["--project", target])
            cli_args.extend(extra_opts)
            self._invoke_cli(cli_args)
            return

        runs = self.discover_project_runs(project_only=proj is not None)
        if len(runs) < 2:
            self.console.print(
                "[yellow]At least two saved runs are needed for /diff. Run tests twice or specify IDs directly.[/yellow]"
            )
            return

        table = Table(title="Select Two Runs to Compare", show_header=True, header_style="bold cyan")
        table.add_column("#", justify="right")
        table.add_column("Run Name", overflow="fold")
        table.add_column("Run ID", overflow="fold")
        table.add_column("Plan", justify="right")
        table.add_column("Verdict", overflow="fold")
        for idx, (summary, _p) in enumerate(runs[:20], start=1):
            table.add_row(
                str(idx),
                escape_markup(str(summary.get("run_name") or "-")),
                escape_markup(str(summary.get("run_id") or "")),
                f"rev {summary['plan_revision']}" if summary.get("plan_revision") is not None else "-",
                escape_markup(str(summary.get("verdict") or summary.get("status") or "")),
            )
        self.console.print(table)

        def _resolve_pick(raw: str) -> str | None:
            if not raw:
                return None
            if raw.isdigit():
                pos = int(raw)
                if 1 <= pos <= min(len(runs), 20):
                    s = runs[pos - 1][0]
                    return str(s.get("run_name") or s.get("run_id") or "")
            return raw

        first_pick = (
            positional[0]
            if len(positional) == 1
            else _resolve_pick(self._ask_optional("Run A (# / name / id): "))
        )
        if not first_pick:
            return
        second_pick = _resolve_pick(self._ask_optional("Run B (# / name / id): "))
        if not second_pick:
            return
        cli_args = ["diff", first_pick, second_pick]
        if project_value is not None:
            cli_args.extend(["--project", project_value])
        elif target is not None:
            cli_args.extend(["--project", target])
        cli_args.extend(extra_opts)
        self._invoke_cli(cli_args)

    def _handle_run_or_rerun(self, cmd: str, args: list[str]) -> None:
        proj = self.get_active_project()
        # Skip prompting for run name when --json, --help, or -h is present
        if any(a in ("--json", "--help", "-h") for a in args):
            argv = self._inject_project_if_missing(cmd, args)
            self._invoke_cli(argv)
            return

        has_name_flag = any(
            a == "--name" or a == "--run-name" or a.startswith(("--name=", "--run-name="))
            for a in args
        )
        extra_args = list(args)
        if not has_name_flag and proj is not None:
            entered = self._ask_optional("Optional Run Name label (Enter to skip): ")
            if entered:
                try:
                    validate_run_name_available(self.workspace_path, proj, entered)
                    extra_args.extend(["--name", entered])
                except ValueError as exc:
                    self.console.print(f"[red]{escape_markup(str(exc))}[/red]")
                    retry = self._ask_optional("Enter a different Run Name (or Enter to run unnamed): ")
                    if retry:
                        try:
                            validate_run_name_available(self.workspace_path, proj, retry)
                            extra_args.extend(["--name", retry])
                        except ValueError as retry_exc:
                            self.console.print(f"[red]{escape_markup(str(retry_exc))}[/red]")
                            return

        argv = self._inject_project_if_missing(cmd, extra_args)
        self._invoke_cli(argv)

    def _handle_natural_language(self, text: str) -> None:
        proposal = propose_scope_from_nl(text)
        proposed = list(proposal.get("proposed_types") or [])
        if not proposed:
            self.console.print(
                Panel(
                    f"Could not interpret '{escape_markup(text)}' as an ASTA command or test scope.\n"
                    "Try [bold]/help[/bold] for commands or describe scope like 'run unit and integration tests'.",
                    border_style="yellow",
                    title="ASTA Assistant",
                )
            )
            return

        proj = self.get_active_project()
        if proj is None:
            self.console.print(
                Panel(
                    f"Detected scope: [bold]{escape_markup(', '.join(proposed))}[/bold].\n"
                    "No active project selected yet — run [bold]/add <path>[/bold] or [bold]/projects[/bold] first.",
                    border_style="cyan",
                    title="Scope Proposal",
                )
            )
            return

        self.console.print(
            Panel(
                f"Detected test scope: [bold green]{escape_markup(', '.join(proposed))}[/bold green] "
                f"for project [bold]{escape_markup(proj.name)}[/bold].",
                border_style="cyan",
                title="NL Scope Proposal",
            )
        )
        if self._confirm(f"Generate plan for scope [{', '.join(proposed)}]?", default=False):
            target = self._target_for_active_project() or proj.source_path
            self._invoke_cli(
                ["plan", target, "--types", ",".join(proposed)]
            )

    def process_input(self, line: str) -> bool:
        """Process one input line. Returns False when shell should exit."""
        raw = line.strip()
        if not raw:
            return True

        try:
            tokens = _split_shell_tokens(raw)
        except ValueError as exc:
            self.console.print(f"[red]Parse error: {exc}[/red]")
            return True
        if not tokens:
            return True

        head = tokens[0]
        args = tokens[1:]

        if head.startswith("/"):
            slash = head.lower()
            if slash in {"/exit", "/quit"}:
                if args:
                    self.console.print("[red]/exit takes no arguments.[/red]")
                    return True
                self.console.print("[dim]Goodbye.[/dim]")
                return False
            if slash == "/clear":
                if args:
                    self.console.print("[red]/clear takes no arguments.[/red]")
                    return True
                self.console.clear()
                self.render_header()
                return True
            if slash == "/help":
                if args:
                    self.console.print("[red]/help takes no arguments.[/red]")
                    return True
                self._render_help()
                return True
            if slash == "/ui":
                self.console.print("[dim]Already running inside ASTA interactive shell.[/dim]")
                return True
            if slash in {"/serve", "/mcp"}:
                self.console.print(
                    "[yellow]This starts a long-running server and blocks the shell; "
                    "press Ctrl+C to return.[/yellow]"
                )
            if slash == "/projects":
                self._handle_projects(args)
                return True
            if slash == "/plans":
                self._handle_plans(args)
                return True
            if slash == "/runs":
                self._handle_runs(args)
                return True
            if slash == "/diff":
                self._handle_diff(args)
                return True
            if slash == "/mutation":
                self._handle_mutation(args)
                return True
            if slash == "/mocks":
                self._handle_mocks(args)
                return True
            if slash in {"/protocol", "/async", "/authz", "/load", "/iac", "/mobile"}:
                self._handle_protocol_async(args, kind=slash[1:])
                return True
            if slash == "/add":
                code = self._invoke_cli(["project", "add", *args])
                if code == 0 and args:
                    added = _extract_first_positional("project", args)
                    if added:
                        loaded = Project.load(added, self.workspace_path)
                        if loaded is not None:
                            self.active_project_id = loaded.id
                return True
            if slash in {"/run", "/rerun"}:
                self._handle_run_or_rerun(slash[1:], args)
                return True

            cmd_name = slash[1:]
            if cmd_name in KNOWN_TOP_LEVEL_COMMANDS:
                code = self._invoke_cli(self._inject_project_if_missing(cmd_name, args))
                if cmd_name == "project" and code == 0 and args and args[0] == "add":
                    added = _extract_first_positional("project", args[1:])
                    if added:
                        loaded = Project.load(added, self.workspace_path)
                        if loaded is not None:
                            self.active_project_id = loaded.id
                return True

            self.console.print(
                f"[red]Unknown slash command '{escape_markup(head)}'. Type /help for available commands.[/red]"
            )
            return True

        # Non-slash raw CLI commands (only when syntax clearly matches CLI invocation,
        # not natural-language phrases starting with verbs like "run unit and api tests").
        if head in KNOWN_TOP_LEVEL_COMMANDS and self._looks_like_cli_command(head, args):
            if head == "ui":
                self.console.print("[dim]Already running inside ASTA interactive shell.[/dim]")
                return True
            self._invoke_cli(self._inject_project_if_missing(head, args))
            return True

        # Only route saved PLAN names (not run names) to `plan --select`.
        if len(args) == 0 and self._looks_like_saved_plan_name(head):
            self._invoke_cli(self._inject_project_if_missing("plan", ["--select", head]))
            return True

        self._handle_natural_language(raw)
        return True

    def _looks_like_saved_plan_name(self, name: str) -> bool:
        """Check if name matches a saved plan name for the active project (excluding run names)."""
        proj = self.get_active_project()
        if not proj:
            return False
        for row in summarize_project_plans(proj, self.workspace_path):
            if row.get("plan_name") == name:
                return True
        return False

    @staticmethod
    def _looks_like_cli_command(head: str, args: list[str]) -> bool:
        if head in {"project", "mcp", "ai"}:
            return True
        if not args:
            return True
        if any(tok.startswith("-") for tok in args):
            return True
        if head == "diff" and len(args) == 2:
            return True
        if len(args) == 1:
            target = args[0]
            if target.startswith((".", "/", "\\", "http://", "https://")) or Path(target).exists():
                return True
        return False

    def _looks_like_saved_name(self, name: str) -> bool:
        """Check if name matches a saved plan or run name for the active project."""
        proj = self.get_active_project()
        if not proj:
            return False
        plans = proj.list_plans(self.workspace_path)
        if any(p.plan_name == name for p in plans if p.plan_name):
            return True
        runs = self.discover_project_runs(project_only=True)
        if any(r[0].get("run_name") == name for r in runs):
            return True
        return False

    def run(self) -> int:
        """Run the interactive loop until /exit, EOF, or interrupt."""
        self.render_header()
        while True:
            try:
                line = self._read_prompt("")
            except EOFError:
                self.console.print("\n[dim]Exiting ASTA shell.[/dim]")
                break
            except KeyboardInterrupt:
                self.console.print("\n[dim]Interrupted. Type /exit to quit.[/dim]")
                continue
            if not self.process_input(line):
                break
        return 0


def launch_interactive_shell(
    *,
    workspace_path: Path | None = None,
    initial_project: str | None = None,
) -> int:
    """Entrypoint for interactive ASTA terminal UI."""
    shell = AstaInteractiveShell(workspace_path=workspace_path, initial_project=initial_project)
    return shell.run()
