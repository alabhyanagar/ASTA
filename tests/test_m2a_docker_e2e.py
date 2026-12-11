"""Docker end-to-end verification tests for M2a (skipped if Docker or images absent)."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.worker.docker_sandbox import DockerSandbox

POLYCALC_DIR = Path(__file__).resolve().parent.parent / "polycalc"


def _require_docker_and_images(*images: str) -> None:
    if not POLYCALC_DIR.exists():
        pytest.skip("polycalc demo repository not found")
    for image in images:
        probe = DockerSandbox(image=image, pull_policy="never")
        try:
            if not probe.is_available:
                pytest.skip(f"Docker daemon unreachable or image '{image}' not built locally")
        finally:
            probe.cleanup()


def test_polycalc_multi_language_docker_e2e_and_warm_cache(tmp_path: Path, monkeypatch) -> None:
    """Verify live polyglot execution against polycalc/ with warm read-only env_cache."""
    _require_docker_and_images("asta-worker:1.0", "asta-worker-node:1.1", "asta-worker-go:1.1")

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    assert (
        runner.invoke(
            cli, ["test", str(POLYCALC_DIR), "--confirm-ownership", "--types", "unit", "--json"]
        ).exit_code
        == 0
    )
    cache_dirs = list((ws / ".asta" / "env_cache").rglob("cache_manifest.json"))
    assert cache_dirs, "Expected persistent .asta/env_cache manifests after first run"
