"""Hygiene and dependency tests for M5a Task 1."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from asta.adapters.manifest import ManifestValidationError
from asta.adapters.playwright_adapter import PLAYWRIGHT_ADAPTER_MANIFEST, PlaywrightAdapter
from asta.models import (
    Project,
    ProjectConfig,
    ProjectCredentials,
    ProjectDependencies,
    ProjectProfile,
    ProjectScope,
    ProjectType,
)
from asta.planner import PlanCheck
from asta.planner_specs import bind_execution_specs
from asta.worker import entrypoint
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.preflight import check_target_prerequisites
from asta.worker.runner import WorkerRunner


def _make_project(
    *,
    project_id: str,
    name: str,
    source_path: Path,
    timeout_seconds: int = 300,
    intake_mode: str = "local",
) -> Project:
    return Project(
        id=project_id,
        name=name,
        source_path=str(source_path),
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        profile=ProjectProfile(detected_type=ProjectType.PYTHON, language="python"),
        scope=ProjectScope(),
        config=ProjectConfig(timeout_seconds=timeout_seconds),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
        intake_mode=intake_mode,
    )


def test_pillow_dependency_available() -> None:
    import PIL
    import PIL.Image

    assert hasattr(PIL.Image, "open")
    assert getattr(PIL, "__version__", "")


def test_playwright_manifest_tool_name_and_deduplicated_flags() -> None:
    assert PLAYWRIGHT_ADAPTER_MANIFEST.tool_name == "playwright"
    assert (
        PLAYWRIGHT_ADAPTER_MANIFEST.output_schema["properties"]["tool_name"]["const"]
        == "playwright"
    )
    allowed_flags = PLAYWRIGHT_ADAPTER_MANIFEST.command_template.allowed_flags
    assert len(allowed_flags) == len(set(allowed_flags))


def test_playwright_build_command_non_accessibility_and_viewport() -> None:
    adapter = PlaywrightAdapter()
    cmd = adapter.build_command(
        selectors=["tests/a.spec.ts"],
        accessibility=False,
        viewport=[390, 844],
    )
    assert "--grep=@accessibility" not in cmd
    assert cmd[:3] == ["npx", "playwright", "test"]
    assert "tests/a.spec.ts" in cmd

    with pytest.raises(ManifestValidationError):
        adapter.build_command(
            selectors=["tests/a.spec.ts"],
            accessibility=False,
            viewport=["invalid"],  # type: ignore[list-item]
        )


def test_check_target_prerequisites_verifies_black_box_workspace_specs(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    proj = _make_project(
        project_id="proj_bb_1",
        name="bb-proj",
        source_path=src,
        intake_mode="black_box",
    )
    check = PlanCheck(
        key="ui:playwright",
        title="Playwright UI",
        description="Run Playwright UI tests",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
        execution_spec={
            "execution_mode": "black_box_web",
            "target_url": "http://127.0.0.1:3000",
            "workspace_specs": ["missing_flow.spec.ts"],
            "workspace_specs_sha256": "0" * 64,
        },
    )

    err = check_target_prerequisites(proj, [check], workspace_path=tmp_path)
    assert err is not None
    assert "missing_flow.spec.ts" in err

    specs_dir = tmp_path / ".asta" / "projects" / proj.id / "specs"
    specs_dir.mkdir(parents=True)
    (specs_dir / "missing_flow.spec.ts").write_text("// ok\n", encoding="utf-8")
    assert check_target_prerequisites(proj, [check], workspace_path=tmp_path) is None


def test_bind_execution_specs_respects_playwright_600s_timeout(tmp_path: Path) -> None:
    src = tmp_path / "repo"
    src.mkdir()
    (src / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    proj = _make_project(
        project_id="proj_pw_timeout",
        name="pw-timeout",
        source_path=src,
        timeout_seconds=600,
    )
    check = PlanCheck(
        key="ui:playwright",
        title="Playwright UI",
        description="Run Playwright UI tests",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
    )
    bound = bind_execution_specs(
        project=proj,
        checks=[check],
        authorization_manifest={
            "api_execution": {
                "target_url": "https://example.test",
                "allowed_targets": ["https://example.test"],
            }
        },
    )
    assert bound[0].limits["timeout_seconds"] == 600
    assert bound[0].execution_spec["limits"]["timeout_seconds"] == 600


def test_entrypoint_records_sorted_playwright_browsers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ms_pw = tmp_path / "ms-playwright"
    ms_pw.mkdir()
    (ms_pw / "webkit-2104").mkdir()
    (ms_pw / "chromium-1148").mkdir()
    (ms_pw / "firefox-1466").mkdir()
    (ms_pw / "ffmpeg-1010").mkdir()
    (ms_pw / "chromium-not-a-dir").write_text("file", encoding="utf-8")

    outputs_dir = tmp_path / "outputs"
    monkeypatch.setattr(entrypoint, "_MS_PLAYWRIGHT_DIR", ms_pw)
    entrypoint._write_worker_metadata(outputs_dir)

    meta = json.loads((outputs_dir / "worker_meta.json").read_text(encoding="utf-8"))
    assert meta["playwright_browsers"] == [
        "chromium-1148",
        "firefox-1466",
        "webkit-2104",
    ]


def test_playwright_egress_proxy_uses_full_attempt_id(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    mock_client = MagicMock()
    shared_net_obj = MagicMock()
    egress_net_obj = MagicMock()
    mock_client.networks.get.return_value = shared_net_obj
    mock_client.networks.create.return_value = egress_net_obj
    mock_client.images.get.return_value = MagicMock(id="sha256:pw", attrs={"RepoDigests": []})
    mock_client.api.create_container.return_value = {"Id": "proxy_full_id"}
    proxy_ctr = MagicMock()
    proxy_ctr.exec_run.return_value = MagicMock(exit_code=0)
    mock_client.containers.get.return_value = proxy_ctr

    def _fake_factory(**_kwargs: object) -> DockerSandbox:
        sb = DockerSandbox(docker_client=mock_client, artifact_dir=tmp_path / "art")
        sb._scratch_dir = tmp_path / "pw_scratch"
        sb._scratch_dir.mkdir(exist_ok=True)
        return sb

    wr = WorkerRunner(ws, sandbox_factory=_fake_factory)
    full_attempt_id = "att_0123456789abcd"
    _p_ctr, _net_name, _inet, _enet, p_url, _psb = wr._start_playwright_egress_proxy(
        run_id="run_pw_full",
        attempt_id=full_attempt_id,
        network_cfg={"allowed_targets": ["https://example.com"]},
        shared_network_name="asta-sidecar-shared",
    )
    assert p_url == f"http://egress-proxy-{full_attempt_id}:8888"
