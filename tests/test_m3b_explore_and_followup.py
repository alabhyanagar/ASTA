"""M3b verification tests: bounded exploratory Playwright agent (ASTA-303) & follow-up loop (ASTA-304)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from asta.ai.explorer import (
    ExploratoryBrowserAgent,
    ExploreConfig,
    ExploreOutcome,
    load_latest_exploration_report,
    parse_explore_result_bytes,
)
from asta.draft_manifest import load_and_verify_draft_dir
from asta.models import Project
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.sandbox import ExecutionResult


def test_explorer_parse_redacts_canaries_and_rejects_off_origin() -> None:
    raw_payload = json.dumps(
        {
            "steps_executed": 2,
            "visited_urls": [
                "http://127.0.0.1:4100/",
                "https://evil.attacker.example/phish",
            ],
            "discovered_routes": [
                "http://127.0.0.1:4100/",
                "http://127.0.0.1:4100/login",
                "https://evil.attacker.example/steal",
            ],
            "skipped_off_origin": ["https://evil.attacker.example"],
            "steps": [
                {"step": 1, "action": "navigate", "url": "http://127.0.0.1:4100/", "status_code": 200},
                {"step": 2, "action": "navigate", "url": "https://evil.attacker.example/x", "status_code": 200},
            ],
            "findings": [
                {
                    "category": "console_error",
                    "severity": "medium",
                    "url": "http://127.0.0.1:4100/login",
                    "step_index": 2,
                    "detail": "Token leak token_secret_canary_99 in console",
                    "screenshot_path": "explore_step_2.png",
                },
                {
                    "category": "http_5xx",
                    "severity": "high",
                    "url": "http://127.0.0.1:4100/api/crash",
                    "step_index": 2,
                    "status_code": 500,
                    "detail": "HTTP 500 on POST /api/crash",
                },
            ],
            "screenshots": ["explore_step_2.png"],
            "trace_file": "explore_trace.zip",
        }
    ).encode("utf-8")

    parsed = parse_explore_result_bytes(
        raw_payload,
        expected_origin="http://127.0.0.1:4100",
        extra_canaries=["token_secret_canary_99"],
    )
    assert parsed["visited_urls"] == ["http://127.0.0.1:4100/"]
    assert all(u.startswith("http://127.0.0.1:4100") for u in parsed["discovered_routes"])
    assert len(parsed["steps"]) == 1
    assert "token_secret_canary_99" not in parsed["findings"][0].detail
    assert "[REDACTED]" in parsed["findings"][0].detail
    assert parsed["findings"][1].category == "http_5xx"
    assert parsed["findings"][1].status_code == 500


def test_exploratory_agent_fails_closed_without_docker_and_never_writes_runs(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = Project.create("http://127.0.0.1:4101", ws, black_box=True, scope_types=["ui"])

    class _UnavailableSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, **_kw: Any) -> None:
            super().__init__(docker_client=MagicMock(), artifact_dir=tmp_path / "art", labels={"run": run_id})

        @property
        def is_available(self) -> bool:
            return False

        def cleanup(self) -> None:
            pass

    agent = ExploratoryBrowserAgent(ws, sandbox_factory=_UnavailableSandbox)
    report = agent.explore(
        project=proj,
        config=ExploreConfig(
            target_url="http://127.0.0.1:4101",
            max_steps=5,
            allow_loopback_targets=True,
        ),
    )
    assert report.outcome == ExploreOutcome.DOCKER_UNAVAILABLE
    assert report.verdict == "Inconclusive"
    assert report.draft_dir is None
    assert list(ws.rglob("run_*.json")) == []


def test_exploratory_agent_sandbox_capture_and_signed_playwright_drafts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = Project.create(
        "http://127.0.0.1:4102",
        ws,
        black_box=True,
        scope_types=["ui"],
        name="bb-shop",
    )

    recorded_configs: list[dict[str, Any]] = []
    recorded_reqs: list[Any] = []
    cleaned: list[bool] = []

    class _FakeExploreSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, extra_allowed_env_keys=None, **_kw: Any) -> None:
            super().__init__(
                docker_client=MagicMock(),
                artifact_dir=tmp_path / "art",
                labels={"run": run_id},
                extra_allowed_env_keys=extra_allowed_env_keys,
            )
            self._scratch_dir = tmp_path / "scratch" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req: Any) -> None:
            assert self._scratch_dir is not None
            self._scratch_dir.mkdir(parents=True, exist_ok=True)
            recorded_reqs.append(req)

        def execute(self, req: Any) -> ExecutionResult:
            assert self._scratch_dir is not None
            cfg = json.loads((self._scratch_dir / "explore_config.json").read_text(encoding="utf-8"))
            recorded_configs.append(cfg)
            (self._scratch_dir / "explore_step_2.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
            (self._scratch_dir / "explore_trace.zip").write_bytes(b"PK\x03\x04faketrace")
            (self._scratch_dir / "explore_result.json").write_text(
                json.dumps(
                    {
                        "steps_executed": 3,
                        "visited_urls": [
                            "http://127.0.0.1:4102/",
                            "http://127.0.0.1:4102/checkout",
                        ],
                        "discovered_routes": [
                            "http://127.0.0.1:4102/",
                            "http://127.0.0.1:4102/checkout",
                        ],
                        "skipped_off_origin": ["https://external.invalid"],
                        "steps": [
                            {"step": 1, "action": "navigate", "url": "http://127.0.0.1:4102/", "status_code": 200},
                            {"step": 2, "action": "navigate", "url": "http://127.0.0.1:4102/checkout", "status_code": 500},
                            {"step": 3, "action": "click:Submit", "url": "http://127.0.0.1:4102/checkout", "status_code": 500},
                        ],
                        "findings": [
                            {
                                "category": "http_5xx",
                                "severity": "high",
                                "url": "http://127.0.0.1:4102/checkout",
                                "step_index": 2,
                                "status_code": 500,
                                "detail": "HTTP 500 from /checkout",
                                "screenshot_path": "explore_step_2.png",
                            },
                            {
                                "category": "a11y_violation",
                                "severity": "high",
                                "url": "http://127.0.0.1:4102/",
                                "step_index": 1,
                                "detail": "image-alt: Image missing alt attribute",
                            },
                        ],
                        "screenshots": ["explore_step_2.png"],
                        "trace_file": "explore_trace.zip",
                    }
                ),
                encoding="utf-8",
            )
            return ExecutionResult(
                exit_code=0, stdout="done", stderr="", timed_out=False, killed=False,
                duration_seconds=0.2, resource_usage={}, artifacts=["explore_result.json"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024) -> bytes:
            assert self._scratch_dir is not None
            p = self._scratch_dir / rel
            return p.read_bytes()

        def cleanup(self) -> None:
            cleaned.append(True)

    # AI-assisted guidance + Playwright draft synthesis (with off-origin hint filtered)
    class _FakeLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, model="mock-vision")

        def generate_structured(self, *, task, response_model, **kwargs: Any) -> Any:
            self.tokens_used += 40
            if task.value == "explore_vision":
                from asta.ai.prompts import ExploreGuidancePayload

                return SimpleNamespace(
                    parsed=ExploreGuidancePayload(
                        priority_paths=["/checkout", "https://evil.invalid/hijack"],
                        focus_notes="Inspect checkout",
                    )
                )
            from asta.ai.prompts import SynthesizedDraftPayload, SynthesizedTestFile

            return SimpleNamespace(
                parsed=SynthesizedDraftPayload(
                    files=[
                        SynthesizedTestFile(
                            filename="tests/e2e/test_explore_checkout.spec.ts",
                            stack="playwright",
                            test_type="ui",
                            content=(
                                "import { test, expect } from '@playwright/test';\n"
                                "test('checkout renders without 5xx', async ({ page }) => {\n"
                                "  const r = await page.goto('http://127.0.0.1:4102/checkout');\n"
                                "  expect(r && r.status()).toBeLessThan(500);\n"
                                "});\n"
                            ),
                        )
                    ]
                )
            )

    agent = ExploratoryBrowserAgent(ws, sandbox_factory=_FakeExploreSandbox)
    report = agent.explore(
        project=proj,
        config=ExploreConfig(
            target_url="http://127.0.0.1:4102",
            max_steps=6,
            focus="checkout",
            allow_loopback_targets=True,
        ),
        llm_client=_FakeLLM(),
        ai_enabled=True,
    )

    assert cleaned
    assert report.outcome == ExploreOutcome.COMPLETED
    assert report.verdict == "Inconclusive"
    assert report.steps_executed == 3
    assert report.tokens_used == 80
    assert recorded_configs[0]["max_steps"] == 6
    assert recorded_configs[0]["priority_paths"] == ["http://127.0.0.1:4102/checkout"]
    assert recorded_reqs[0].network_policy.scoped_api_egress is True
    assert recorded_reqs[0].mounts == []
    assert len(report.screenshots) == 1 and Path(report.screenshots[0]).is_file()
    assert report.trace_file and Path(report.trace_file).is_file()
    assert report.draft_dir and report.draft_bundle_sha256
    verified = load_and_verify_draft_dir(Path(report.draft_dir), expected_bundle_sha256=report.draft_bundle_sha256)
    assert verified.files[0].path == "tests/e2e/test_explore_checkout.spec.ts"
    assert verified.files[0].stack == "playwright"
    latest = load_latest_exploration_report(ws, proj.id)
    assert latest is not None and latest.explore_id == report.explore_id
    assert list(ws.rglob("run_*.json")) == []

    # Deterministic mode (ai_enabled=False) also produces valid signed Playwright drafts cleanly
    det_report = agent.explore(
        project=proj,
        config=ExploreConfig(
            target_url="http://127.0.0.1:4102",
            max_steps=4,
            allow_loopback_targets=True,
        ),
        ai_enabled=False,
    )
    assert det_report.outcome == ExploreOutcome.COMPLETED
    assert det_report.tokens_used == 0
    assert det_report.draft_dir and det_report.draft_bundle_sha256
    det_manifest = load_and_verify_draft_dir(
        Path(det_report.draft_dir), expected_bundle_sha256=det_report.draft_bundle_sha256
    )
    assert det_manifest.generator_mode == "deterministic_fallback"
    assert det_manifest.files[0].path.endswith(".spec.ts")


def test_cli_shell_and_mcp_explore_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from click.testing import CliRunner

    from asta.ai.explorer import ExplorationReport, ExploreFinding
    from asta.cli import cli
    from asta.mcp_server import create_mcp_server
    from asta.ui.shell import _VALUE_OPTIONS, SLASH_COMMANDS, AstaInteractiveShell

    ws = tmp_path / "ws"
    ws.mkdir()
    local_repo = tmp_path / "local_repo"
    local_repo.mkdir()
    (local_repo / "pyproject.toml").write_text('[project]\nname="demo"\nversion="0.1.0"\n', encoding="utf-8")

    monkeypatch.chdir(ws)
    runner = CliRunner()
    assert runner.invoke(cli, ["project", "add", str(local_repo), "--confirm-ownership", "--json"]).exit_code == 0

    # 1) Missing target URL on local project fails closed cleanly
    no_target = runner.invoke(cli, ["explore", str(local_repo), "--json"])
    assert no_target.exit_code == 2
    assert json.loads(no_target.output)["error"]["code"] == "invalid_explore_target"

    # 2) Explicit --target-url + Docker unavailable fails closed cleanly (exit code 2)
    monkeypatch.setattr(
        "asta.ai.explorer.ExploratoryBrowserAgent.explore",
        lambda self, **kw: ExplorationReport(
            explore_id="explore_nodocker",
            project_id=kw["project"].id,
            target_url=kw["config"].target_url,
            origin="http://127.0.0.1:4199",
            outcome=ExploreOutcome.DOCKER_UNAVAILABLE,
            max_steps=kw["config"].max_steps,
            message="Docker Playwright worker unavailable",
        ),
    )
    res_nodock = runner.invoke(
        cli, ["explore", str(local_repo), "--target-url", "http://127.0.0.1:4199", "--max-steps", "4", "--json"]
    )
    assert res_nodock.exit_code == 2
    assert json.loads(res_nodock.output)["error"]["code"] == "docker_unavailable"

    # 3) Completed CLI explore + MCP explore + Interactive Shell parity
    monkeypatch.setattr(
        "asta.ai.explorer.ExploratoryBrowserAgent.explore",
        lambda self, **kw: ExplorationReport(
            explore_id="explore_ok123",
            project_id=kw["project"].id,
            target_url=kw["config"].target_url,
            origin="http://127.0.0.1:4199",
            outcome=ExploreOutcome.COMPLETED,
            max_steps=kw["config"].max_steps,
            steps_executed=4,
            visited_urls=["http://127.0.0.1:4199/"],
            findings=[
                ExploreFinding(
                    finding_id="expf_001",
                    category="console_error",
                    severity="medium",
                    url="http://127.0.0.1:4199/",
                    detail="TypeError in bundle.js",
                )
            ],
            draft_dir=str(local_repo / ".asta" / "drafts" / "explore_ok123"),
            draft_files=["tests/e2e/test_explore_ok.spec.ts"],
            message="Explored 1 route(s)",
        ),
    )
    res_ok = runner.invoke(
        cli,
        ["explore", str(local_repo), "--target-url", "http://127.0.0.1:4199", "--max-steps", "4", "--focus", "auth", "--json"],
    )
    assert res_ok.exit_code == 0, res_ok.output
    data = json.loads(res_ok.output)["data"]
    assert data["verdict"] == "Inconclusive"
    assert data["steps_executed"] == 4
    assert data["findings"][0]["category"] == "console_error"

    assert any(cmd == "/explore" for cmd, _, _ in SLASH_COMMANDS)
    assert "explore" in _VALUE_OPTIONS and "--max-steps" in _VALUE_OPTIONS["explore"]
    invoked: list[list[str]] = []
    shell = AstaInteractiveShell(workspace_path=ws)
    monkeypatch.setattr(shell, "_invoke_cli", lambda argv: invoked.append(argv) or 0)
    shell.active_project_id = Project.load(str(local_repo), ws).id
    assert shell.process_input("/explore --max-steps 5 --focus nav") is True
    assert invoked[-1] == ["explore", str(Path(local_repo).resolve()), "--max-steps", "5", "--focus", "nav"]

    srv = create_mcp_server(workspace_path=ws)
    tool_names = {t.name for t in asyncio.run(srv.list_tools())}
    assert "asta_explore" in tool_names
    mcp_res = dict(
        asyncio.run(
            srv.call_tool(
                "asta_explore",
                {"path_or_url": str(local_repo), "target_url": "http://127.0.0.1:4199", "max_steps": 4, "no_ai": True},
            )
        ).structured_content
        or {}
    )
    assert mcp_res["ok"] is True
    assert mcp_res["verdict"] == "Inconclusive"


def test_observe_and_propose_next_plan_stays_pending_until_explicitly_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asta.ai.explorer import ExplorationReport, ExploreFinding, save_exploration_report
    from asta.ai.prompts import FollowUpProposalItem, FollowUpProposalPayload
    from asta.draft_manifest import DraftFileEntry, DraftManifest, compute_draft_dir_hashes
    from asta.planner import observe_and_propose_next_plan
    from asta.recommendation import approve_command

    ws = tmp_path / "ws"
    ws.mkdir()
    repo = tmp_path / "app"
    (repo / "tests" / "integration").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname="app"\nversion="0.1.0"\ndependencies=["pytest"]\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / "tests" / "integration" / "test_api_follow.py").write_text(
        "def test_api_follow():\n    assert 2 + 2 == 4\n", encoding="utf-8"
    )

    proj = Project.create(str(repo), ws, scope_types=["unit"], risk_approval="high", name="followup-app")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.target_url = "http://127.0.0.1:4500"
    proj.save(ws)

    # Seed a completed run with a failed unit check + 500 error hint
    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(
            {
                "run_id": "run_fail500",
                "project_id": proj.id,
                "project_name": proj.name,
                "plan_revision": 1,
                "status": "completed",
                "verdict": "Failures found",
                "checks": [
                    {
                        "capability_id": "pytest_unit",
                        "check_id": "pytest_unit",
                        "status": "Failed",
                        "reason": "HTTP 500 returned on /api/orders",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # Seed signed Playwright exploratory draft + exploration report with 5xx + a11y findings
    draft_dir = repo / ".asta" / "drafts" / "explore_seed"
    (draft_dir / "tests" / "e2e").mkdir(parents=True)
    spec_txt = (
        "import { test, expect } from '@playwright/test';\n"
        "test('orders loads', async ({ page }) => {\n"
        "  const r = await page.goto('http://127.0.0.1:4500/orders');\n"
        "  expect(r && r.status()).toBeLessThan(500);\n"
        "});\n"
    )
    (draft_dir / "tests" / "e2e" / "test_explore_orders.spec.ts").write_text(spec_txt, encoding="utf-8")
    all_h, bundle_sha = compute_draft_dir_hashes(draft_dir)
    (draft_dir / "draft_manifest.json").write_text(
        DraftManifest(
            project_id=proj.id,
            plan_hash="explore_seed",
            generator_mode="deterministic_fallback",
            files=[
                DraftFileEntry(
                    path="tests/e2e/test_explore_orders.spec.ts",
                    sha256=all_h["tests/e2e/test_explore_orders.spec.ts"],
                    size_bytes=len(spec_txt.encode("utf-8")),
                    stack="playwright",
                    test_type="ui",
                    assertion_count=1,
                    validated=True,
                )
            ],
            all_file_hashes=all_h,
            bundle_sha256=bundle_sha,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )

    save_exploration_report(
        ws,
        proj.id,
        ExplorationReport(
            explore_id="explore_seed",
            project_id=proj.id,
            target_url="http://127.0.0.1:4500",
            origin="http://127.0.0.1:4500",
            outcome=ExploreOutcome.COMPLETED,
            max_steps=5,
            steps_executed=2,
            visited_urls=["http://127.0.0.1:4500/", "http://127.0.0.1:4500/orders"],
            discovered_routes=["http://127.0.0.1:4500/", "http://127.0.0.1:4500/orders"],
            findings=[
                ExploreFinding(
                    finding_id="expf_001",
                    category="http_5xx",
                    severity="high",
                    url="http://127.0.0.1:4500/orders",
                    status_code=500,
                    detail="HTTP 500 on /orders",
                ),
                ExploreFinding(
                    finding_id="expf_002",
                    category="a11y_violation",
                    severity="high",
                    url="http://127.0.0.1:4500/",
                    detail="image-alt: Missing alt",
                ),
            ],
            draft_dir=str(draft_dir),
            draft_bundle_sha256=bundle_sha,
            draft_files=["tests/e2e/test_explore_orders.spec.ts"],
        ),
    )

    class _FollowUpLLM:
        config = SimpleNamespace(enabled=True, model="mock-plan")

        def generate_structured(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                parsed=FollowUpProposalPayload(
                    summary="Prioritize security and API follow-ups",
                    proposals=[
                        FollowUpProposalItem(
                            capability_id="security_sast",
                            title="Semgrep SAST",
                            rationale="Verify source code alongside 5xx endpoint hardening.",
                            risk_level="low",
                            test_types=["security"],
                        )
                    ],
                )
            )

    from asta.inspection import inspect_project

    inspection = inspect_project(str(repo))
    facts = list(inspection.to_dict()["facts"])
    plan, proposed, obs = observe_and_propose_next_plan(
        workspace_path=ws,
        project=proj,
        inspection_facts=facts,
        project_scope=proj.scope,
        authorization_manifest={"allowed_targets": ["http://127.0.0.1:4500"], "authorized_risks": []},
        plan_revision=2,
        plan_name="next-loop",
        llm_client=_FollowUpLLM(),
        ai_enabled=True,
    )
    proj.selected_plan_revision = 2
    proj.save(ws)
    plan.save(ws, proj.id)

    assert obs["run_id"] == "run_fail500"
    assert obs["explore_id"] == "explore_seed"
    pending_caps = {c.capability_id for c in plan.get_pending_recommendation_checks()}
    included_caps = {c.capability_id for c in plan.get_included_checks()}
    assert "pytest_unit" in included_caps
    # Pending recommendations NEVER auto-enter included checks or gain execution_specs
    assert {"httpx_api_assert", "playwright_accessibility", "playwright_ui", "pytest_integration", "security_sast"} <= pending_caps
    assert not (pending_caps & included_caps)
    for chk in plan.get_pending_recommendation_checks():
        assert chk.execution_spec == {}
        assert chk.evidence

    # Plain --confirm-all approves ONLY already-included checks; pending recommendations stay untouched!
    app_plain = approve_command(
        path=str(repo),
        confirm_all=True,
        workspace_path=ws,
        non_interactive=True,
        quiet=True,
    )
    assert app_plain["exit_code"] == 0, app_plain
    assert app_plain["data"]["included_checks"] == ["pytest_unit"]
    assert "pytest_integration" in app_plain["data"]["pending_recommendations"]

    # Explicit promotion via --approve-recommendation promotes pytest_integration & declines security_sast
    app_promo = approve_command(
        path=str(repo),
        confirm_all=True,
        workspace_path=ws,
        approve_recommendations=["pytest_integration"],
        decline_recommendations=["security_sast"],
        non_interactive=True,
        quiet=True,
    )
    assert app_promo["exit_code"] == 0, app_promo
    assert "pytest_integration" in app_promo["data"]["approved_checks"]
    assert "security_sast" in app_promo["data"]["excluded_checks"]
    assert "security_sast" not in app_promo["data"]["pending_recommendations"]
    reloaded_plan = proj.get_plan(ws, 2)
    promo_chk = next(c for c in reloaded_plan.checks if c.capability_id == "pytest_integration")
    assert promo_chk.state == "included"
    assert promo_chk.execution_spec.get("adapter_id") == "pytest_adapter"


def test_cli_shell_and_mcp_propose_next_and_approve_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from asta.ai.explorer import ExplorationReport, ExploreFinding, save_exploration_report
    from asta.cli import cli
    from asta.draft_manifest import DraftFileEntry, DraftManifest, compute_draft_dir_hashes
    from asta.mcp_server import create_mcp_server
    from asta.ui.shell import _VALUE_OPTIONS, SLASH_COMMANDS

    ws = tmp_path / "ws"
    ws.mkdir()
    repo = tmp_path / "app"
    (repo / "tests" / "integration").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname="app"\nversion="0.1.0"\ndependencies=["pytest"]\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / "tests" / "integration" / "test_api_follow.py").write_text(
        "def test_api_follow():\n    assert 2 + 2 == 4\n", encoding="utf-8"
    )

    monkeypatch.chdir(ws)
    runner = CliRunner()

    add_res = runner.invoke(
        cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output

    plan1_res = runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--json"])
    assert plan1_res.exit_code == 0, plan1_res.output
    plan1_json = json.loads(plan1_res.output)
    assert plan1_json["data"]["included_checks"] == ["pytest_unit"]

    proj = Project.load(str(repo), ws)
    assert proj is not None
    proj.target_url = "http://127.0.0.1:4600"
    proj.save(ws)

    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(
            {
                "run_id": "run_cli",
                "project_id": proj.id,
                "project_name": proj.name,
                "plan_revision": 1,
                "status": "completed",
                "verdict": "Failures found",
                "checks": [
                    {
                        "capability_id": "pytest_unit",
                        "check_id": "pytest_unit",
                        "status": "Failed",
                        "reason": "HTTP 500 returned on /api/checkout",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    draft_dir = repo / ".asta" / "drafts" / "explore_cli"
    (draft_dir / "tests" / "e2e").mkdir(parents=True)
    spec_txt = (
        "import { test, expect } from '@playwright/test';\n"
        "test('checkout loads', async ({ page }) => {\n"
        "  const r = await page.goto('http://127.0.0.1:4600/checkout');\n"
        "  expect(r && r.status()).toBeLessThan(500);\n"
        "});\n"
    )
    (draft_dir / "tests" / "e2e" / "test_explore_checkout.spec.ts").write_text(
        spec_txt, encoding="utf-8"
    )
    all_h, bundle_sha = compute_draft_dir_hashes(draft_dir)
    (draft_dir / "draft_manifest.json").write_text(
        DraftManifest(
            project_id=proj.id,
            plan_hash="explore_cli",
            generator_mode="deterministic_fallback",
            files=[
                DraftFileEntry(
                    path="tests/e2e/test_explore_checkout.spec.ts",
                    sha256=all_h["tests/e2e/test_explore_checkout.spec.ts"],
                    size_bytes=len(spec_txt.encode("utf-8")),
                    stack="playwright",
                    test_type="ui",
                    assertion_count=1,
                    validated=True,
                )
            ],
            all_file_hashes=all_h,
            bundle_sha256=bundle_sha,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )

    save_exploration_report(
        ws,
        proj.id,
        ExplorationReport(
            explore_id="explore_cli",
            project_id=proj.id,
            target_url="http://127.0.0.1:4600",
            origin="http://127.0.0.1:4600",
            outcome=ExploreOutcome.COMPLETED,
            max_steps=5,
            steps_executed=2,
            visited_urls=["http://127.0.0.1:4600/", "http://127.0.0.1:4600/checkout"],
            discovered_routes=["http://127.0.0.1:4600/", "http://127.0.0.1:4600/checkout"],
            findings=[
                ExploreFinding(
                    finding_id="expf_c1",
                    category="http_5xx",
                    severity="high",
                    url="http://127.0.0.1:4600/checkout",
                    status_code=500,
                    detail="HTTP 500 on /checkout",
                ),
                ExploreFinding(
                    finding_id="expf_c2",
                    category="a11y_violation",
                    severity="high",
                    url="http://127.0.0.1:4600/",
                    detail="image-alt: Missing alt",
                ),
            ],
            draft_dir=str(draft_dir),
            draft_bundle_sha256=bundle_sha,
            draft_files=["tests/e2e/test_explore_checkout.spec.ts"],
        ),
    )

    # --from-run without --propose-next fails cleanly
    bad_plan_res = runner.invoke(
        cli, ["plan", str(repo), "--from-run", "run_cli", "--json"]
    )
    assert bad_plan_res.exit_code == 2

    next_plan_res = runner.invoke(
        cli, ["plan", str(repo), "--propose-next", "--from-run", "run_cli", "--no-ai", "--json"]
    )
    assert next_plan_res.exit_code == 0, next_plan_res.output
    next_plan_json = json.loads(next_plan_res.output)
    assert next_plan_json["data"]["included_checks"] == ["pytest_unit"]
    assert {
        "pytest_integration",
        "playwright_accessibility",
        "playwright_ui",
        "httpx_api_assert",
    } <= set(next_plan_json["data"]["pending_recommendations"])

    # Confirming all without --approve-recommendation preserves pending recommendations
    app_plain_res = runner.invoke(cli, ["approve", str(repo), "--confirm-all", "--json"])
    assert app_plain_res.exit_code == 0, app_plain_res.output
    app_plain_json = json.loads(app_plain_res.output)
    assert app_plain_json["data"]["approved_checks"] == ["pytest_unit"]
    assert "pytest_integration" in app_plain_json["data"]["pending_recommendations"]

    # Explicit recommendation promotion + decline via CLI
    app_promo_res = runner.invoke(
        cli,
        [
            "approve",
            str(repo),
            "--confirm-all",
            "--approve-recommendation",
            "pytest_integration",
            "--decline-recommendation",
            "httpx_api_assert",
            "--json",
        ],
    )
    assert app_promo_res.exit_code == 0, app_promo_res.output
    app_promo_json = json.loads(app_promo_res.output)
    assert "pytest_integration" in app_promo_json["data"]["approved_checks"]
    assert "httpx_api_assert" in app_promo_json["data"]["excluded_checks"]
    assert "httpx_api_assert" not in app_promo_json["data"]["pending_recommendations"]

    # MCP parity: propose_next + from_run_id + approve_recommendations (auto-binds exploratory draft)
    mcp = create_mcp_server(ws)
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", {})
    assert "asta_plan" in tools and "asta_approve" in tools
    mcp_bad = tools["asta_plan"].fn(path_or_url=str(repo), from_run_id="run_cli", no_ai=True)
    assert mcp_bad["ok"] is False and mcp_bad["status"] == "invalid_usage"

    mcp_next = tools["asta_plan"].fn(
        path_or_url=str(repo),
        propose_next=True,
        from_run_id="run_cli",
        no_ai=True,
    )
    assert mcp_next["ok"] is True, mcp_next
    assert "playwright_ui" in mcp_next["pending_recommendations"]

    mcp_app = tools["asta_approve"].fn(
        path_or_url=str(repo),
        plan_hash=mcp_next["content_hash"],
        confirm_human_approval=True,
        approve_recommendations=["playwright_ui"],
    )
    assert mcp_app["ok"] is True, mcp_app
    assert "playwright_ui" in mcp_app["data"]["approved_checks"]

    # Shell registry & value-option parity
    assert any(cmd == "/explore" for cmd, _, _ in SLASH_COMMANDS)
    assert "--from-run" in _VALUE_OPTIONS["plan"]
    assert {"--approve-recommendation", "--decline-recommendation"} <= _VALUE_OPTIONS["approve"]


def test_live_docker_playwright_explore_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from click.testing import CliRunner

    from asta.cli import cli
    from asta.worker.docker_sandbox import DockerSandbox

    probe = DockerSandbox(
        image="asta-worker-playwright:1.1",
        pull_policy="never",
        artifact_dir=tmp_path / "probe-scratch",
    )
    try:
        if not probe.is_available:
            pytest.skip("M3b Docker explore skipped: start Docker + build 'asta-worker-playwright:1.1'.")
    finally:
        probe.cleanup()

    class _ExploreHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/broken":
                body = b"<html><body><h1>Broken 500</h1></body></html>"
                self.send_response(500)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = (
                b"<html><head><title>Home</title></head><body>"
                b"<h1>Shop</h1><a href='/broken'>Go Broken</a>"
                b"<img src='/ok.png'>"
                b"</body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ExploreHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        monkeypatch.chdir(ws)
        runner = CliRunner()
        url = f"http://127.0.0.1:{port}"
        add_res = runner.invoke(
            cli, ["project", "add", url, "--black-box", "--confirm-ownership", "--json"]
        )
        assert add_res.exit_code == 0, add_res.output

        exp_res = runner.invoke(
            cli,
            [
                "explore",
                url,
                "--max-steps",
                "4",
                "--max-wall-clock",
                "90",
                "--max-files",
                "2",
                "--allow-loopback",
                "--no-ai",
                "--yes",
                "--json",
            ],
        )
        assert exp_res.exit_code == 0, exp_res.output
        payload = json.loads(exp_res.output)
        assert payload["status"] == "completed"
        data = payload["data"]
        assert data["verdict"] == "Inconclusive"
        assert data["steps_executed"] >= 1
        assert data["draft_files"]
        assert not list(ws.rglob("run_*.json"))
    finally:
        server.shutdown()
        server.server_close()


def test_wave1_explore_security_bounds(tmp_path: Path) -> None:
    """Verify Wave 1.3 explore auth/origin/loopback/sidecar/focus/priority_paths hardening."""
    from asta.ai.explorer import _build_deterministic_playwright_drafts
    from asta.commands.explore import build_explore_config
    from asta.mcp_server import create_mcp_server

    ws = tmp_path / "ws"
    ws.mkdir()
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "asta.toml").write_text(
        'schema_version = 1\n'
        '[project]\nname = "app"\nsource = "."\n'
        '[scope]\ntypes = ["ui"]\nrisk_approval = "low"\n'
        '[execution]\ntimeout_seconds = 120\nmax_workers = 1\n'
        '[api]\ntarget_url = "https://app.example.com"\n'
        '[auth]\nmode = "storage_state"\nstorage_state_ref = "env:ASTA_TEST_SS"\n',
        encoding="utf-8",
    )
    proj = Project.create(str(repo), ws, scope_types=["ui"], name="sec-app")
    proj.ownership_confirmed = True
    proj.save(ws)

    # 1) Cross-origin storage_state_ref binding fails closed
    with pytest.raises(ValueError, match="unauthorized origin"):
        build_explore_config(
            project=proj,
            resolved_path=repo,
            target_url="https://attacker.example.com",
        )

    # 2) HTTPS -> HTTP downgrade for storage_state_ref fails closed
    with pytest.raises(ValueError, match="HTTPS->HTTP downgrade"):
        build_explore_config(
            project=proj,
            resolved_path=repo,
            target_url="http://app.example.com",
        )

    # 3) Loopback is NOT auto-enabled merely from caller --target-url
    no_auth_repo = tmp_path / "no_auth"
    no_auth_repo.mkdir()
    p_local = Project.create(str(no_auth_repo), ws, scope_types=["ui"], name="local-app")
    cfg_default = build_explore_config(
        project=p_local,
        resolved_path=no_auth_repo,
        target_url="http://127.0.0.1:8080",
    )
    assert cfg_default.allow_loopback_targets is False
    cfg_explicit = build_explore_config(
        project=p_local,
        resolved_path=no_auth_repo,
        target_url="http://127.0.0.1:8080",
        allow_loopback=True,
    )
    assert cfg_explicit.allow_loopback_targets is True

    # 4) --sidecar only flips allow_private_targets for the sidecar origin itself
    cfg_sidecar_other = build_explore_config(
        project=p_local,
        resolved_path=no_auth_repo,
        target_url="http://10.0.0.5:9000",
        sidecar=True,
        start_cmd="python -m http.server 8000",
        sidecar_port=8000,
    )
    assert cfg_sidecar_other.allow_private_targets is False
    cfg_sidecar_self = build_explore_config(
        project=p_local,
        resolved_path=no_auth_repo,
        sidecar=True,
        start_cmd="python -m http.server 8000",
        sidecar_port=8000,
    )
    assert cfg_sidecar_self.allow_private_targets is True

    # 5) Focus comment injection neutralized in deterministic Playwright draft
    drafts = _build_deterministic_playwright_drafts(
        target_url="https://app.example.com",
        focus="login\nprocess.exit(1);//",
        visited_urls=["https://app.example.com/login"],
        findings=[],
        max_files=1,
    )
    assert len(drafts) == 1
    first_comment_line = drafts[0].content.splitlines()[2]
    assert "\nprocess.exit" not in drafts[0].content
    assert "process.exit(1);//" in first_comment_line

    # 6) MCP asta_explore refuses unconfirmed arbitrary start_cmd
    mcp = create_mcp_server(ws)
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", {})
    mcp_res = tools["asta_explore"].fn(
        path_or_url=str(no_auth_repo),
        sidecar=True,
        start_cmd="echo pwned",
    )
    assert mcp_res["ok"] is False
    assert mcp_res["status"] == "confirmation_required"
    assert mcp_res["error_code"] == "sidecar_cmd_confirmation_required"

    # 7) Archived project rejected by MCP asta_explore
    p_local.status = "archived"
    p_local.save(ws)
    arch_res = tools["asta_explore"].fn(
        path_or_url=str(no_auth_repo), target_url="https://app.example.com"
    )
    assert arch_res["ok"] is False
    assert arch_res["error_code"] == "project_archived"

    # 8) priority_paths rejects protocol-relative '//evil.example'
    seen_cfgs: list[dict[str, Any]] = []

    class _CaptureSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, **_kw: Any) -> None:
            super().__init__(
                docker_client=MagicMock(),
                artifact_dir=tmp_path / "cap_art",
                labels={"run": run_id},
            )
            self._scratch_dir = tmp_path / "cap_scratch" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req: Any) -> None:
            assert self._scratch_dir is not None
            self._scratch_dir.mkdir(parents=True, exist_ok=True)

        def execute(self, req: Any) -> ExecutionResult:
            assert self._scratch_dir is not None
            seen_cfgs.append(
                json.loads((self._scratch_dir / "explore_config.json").read_text(encoding="utf-8"))
            )
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="leak_canary_xyz",
                timed_out=False,
                killed=False,
                duration_seconds=0.1,
                resource_usage={},
                artifacts=[],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024) -> bytes | None:
            return None

        def cleanup(self) -> None:
            pass

    class _EvilHintLLM:
        tokens_used = 0

        def generate_structured(self, **_kw: Any) -> Any:
            from asta.ai.prompts import ExploreGuidancePayload

            return SimpleNamespace(
                parsed=ExploreGuidancePayload(
                    priority_paths=["//evil.example/pwn", "/\\evil.example", "/safe"]
                )
            )

    p_active = Project.create("https://app.example.com", ws, black_box=True, scope_types=["ui"])
    agent = ExploratoryBrowserAgent(ws, sandbox_factory=_CaptureSandbox)
    rep = agent.explore(
        project=p_active,
        config=ExploreConfig(target_url="https://app.example.com", max_steps=3),
        llm_client=_EvilHintLLM(),
        ai_enabled=True,
    )
    assert rep.outcome == ExploreOutcome.BLOCKED
    assert seen_cfgs
    assert seen_cfgs[0]["priority_paths"] == ["https://app.example.com/safe"]



