"""Wave 1 stability regressions (v2.3.1): Linux host-damage + honesty fixes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from asta.worker.sandbox import (
    ExecutionRequest,
    MountSpec,
    NetworkPolicy,
    ResourceLimits,
)


def _req(command: list[str], **kwargs) -> ExecutionRequest:
    return ExecutionRequest(
        command=command,
        workdir="/workspace",
        env=kwargs.pop("env", {}),
        resource_limits=kwargs.pop("resource_limits", ResourceLimits()),
        network_policy=NetworkPolicy(),
        mounts=kwargs.pop("mounts", []),
        timeout_seconds=kwargs.pop("timeout_seconds", 10),
    )


@pytest.mark.skipif(sys.platform == "win32", reason="RLIMIT is Unix-only")
def test_host_rlimits_unchanged_after_subprocess_execute() -> None:
    """Regression: setrlimit must run in the child, never the host process.

    Previously _apply_resource_limits set hard RLIMIT_AS/NPROC/CPU on ASTA
    itself, permanently crippling it (SQLite disk I/O errors, hangs).
    """
    import resource

    from asta.worker import SubprocessSandbox

    before = {
        name: resource.getrlimit(getattr(resource, name))
        for name in ("RLIMIT_AS", "RLIMIT_NPROC", "RLIMIT_CPU", "RLIMIT_FSIZE")
    }
    sandbox = SubprocessSandbox()
    req = _req(
        [sys.executable, "-c", "print('ok')"],
        resource_limits=ResourceLimits(memory_mb=512, max_processes=10, wall_clock_seconds=60),
    )
    sandbox.prepare(req)
    result = sandbox.execute(req)
    sandbox.cleanup()
    assert result.exit_code == 0
    after = {
        name: resource.getrlimit(getattr(resource, name))
        for name in ("RLIMIT_AS", "RLIMIT_NPROC", "RLIMIT_CPU", "RLIMIT_FSIZE")
    }
    assert after == before


def test_python_resolves_via_scrubbed_path() -> None:
    from asta.worker import SubprocessSandbox

    sandbox = SubprocessSandbox()
    req = _req(["python", "-c", "print('py-ok')"])
    sandbox.prepare(req)
    result = sandbox.execute(req)
    sandbox.cleanup()
    assert result.exit_code == 0
    assert "py-ok" in result.stdout


def test_subprocess_sandbox_honest_isolation_info() -> None:
    from asta.worker import SubprocessSandbox

    info = SubprocessSandbox().get_sandbox_info()
    assert info["isolation_level"] == "reduced"
    assert info["filesystem_isolation"] is False
    assert info["network_isolation"] is False
    assert info["privilege_isolation"] is False


def test_symlinks_not_copied_into_jail(tmp_path: Path) -> None:
    from asta.worker import SubprocessSandbox

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside-secret")
    src = tmp_path / "src"
    src.mkdir()
    (src / "real.txt").write_text("real")
    try:
        (src / "escape").symlink_to(outside)
        (src / "escape_file").symlink_to(outside / "secret.txt")
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation not supported")

    sandbox = SubprocessSandbox()
    req = _req(
        [sys.executable, "-c", "import os; print(sorted(os.listdir('safe')))"],
        mounts=[MountSpec(source=str(src), target="/workspace/safe", read_only=True)],
    )
    sandbox.prepare(req)
    result = sandbox.execute(req)
    sandbox.cleanup()
    assert result.exit_code == 0
    assert "real.txt" in result.stdout
    assert "escape" not in result.stdout
    assert "outside-secret" not in result.stdout


def test_build_http_client_ignores_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from asta.integrations.policy import build_http_client

    monkeypatch.setenv("NO_PROXY", "localhost,::1,[::1]")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    with build_http_client() as client:
        assert client.follow_redirects is False
        # No proxy mounts are configured from the environment.
        assert not getattr(client, "_mounts", {})
