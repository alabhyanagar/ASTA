#!/usr/bin/env python3
"""Disposable ASTA worker container entrypoint."""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import signal
import subprocess
import sys
from pathlib import Path

_MS_PLAYWRIGHT_DIR = Path("/ms-playwright")
_PW_BROWSER_PREFIXES = ("chromium-", "firefox-", "webkit-")


def _discover_playwright_browsers(browsers_dir: Path | None = None) -> list[str]:
    """Return sorted installed Playwright browser directories matching (chromium|firefox|webkit)-*."""
    target = browsers_dir if browsers_dir is not None else _MS_PLAYWRIGHT_DIR
    if not target.is_dir():
        return []
    return sorted(
        entry.name
        for entry in target.iterdir()
        if entry.is_dir() and entry.name.startswith(_PW_BROWSER_PREFIXES)
    )


def _write_worker_metadata(outputs_dir: Path) -> None:
    """Record runtime metadata inside the separate writable output directory."""
    try:
        outputs_dir.mkdir(parents=True, exist_ok=True)
        (outputs_dir / "tmp").mkdir(parents=True, exist_ok=True)
        try:
            pytest_version = importlib.metadata.version("pytest")
        except importlib.metadata.PackageNotFoundError:
            pytest_version = None

        def _get_version(cmd: list[str]) -> str | None:
            """Run a command and return its version output, or None if not available."""
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if result.returncode == 0:
                    return result.stdout.strip()
            except (subprocess.SubprocessError, FileNotFoundError, OSError):
                pass
            return None

        metadata = {
            "python_version": platform.python_version(),
            "pytest_version": pytest_version,
            "platform": platform.platform(),
            "uid": os.getuid() if hasattr(os, "getuid") else None,
            "gid": os.getgid() if hasattr(os, "getgid") else None,
            "node_version": _get_version(["node", "--version"]),
            "go_version": _get_version(["go", "version"]),
            "mvn_version": _get_version(["mvn", "--version"]),
            "maven_version": _get_version(["mvn", "--version"]),
            "gradle_version": _get_version(["gradle", "--version"]),
            "dotnet_version": _get_version(["dotnet", "--version"]),
            "semgrep_version": _get_version(["semgrep", "--version"]),
            "bandit_version": _get_version(["bandit", "--version"]),
            "gitleaks_version": _get_version(["gitleaks", "version"]),
            "pip_audit_version": _get_version(["pip-audit", "--version"]),
            "osv_scanner_version": _get_version(["osv-scanner", "--version"]),
        }
        pw_dir = _MS_PLAYWRIGHT_DIR
        if pw_dir.is_dir():
            metadata["playwright_browsers"] = _discover_playwright_browsers(pw_dir)
        (outputs_dir / "worker_meta.json").write_text(
            json.dumps(metadata, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    except OSError:
        # Low-level sandbox tests may run without a writable /workspace/outputs mount.
        pass


def main() -> int:
    cmd = sys.argv[1:]
    if not cmd:
        sys.stderr.write("asta-worker-entrypoint: missing command arguments\n")
        return 2

    _write_worker_metadata(Path("/workspace/outputs"))

    proc = subprocess.Popen(
        cmd,
        start_new_session=True,
    )

    def _forward_signal(signum: int, _frame: object) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    signal.signal(signal.SIGTERM, _forward_signal)
    signal.signal(signal.SIGINT, _forward_signal)

    try:
        return proc.wait()
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        raise


if __name__ == "__main__":
    raise SystemExit(main())
