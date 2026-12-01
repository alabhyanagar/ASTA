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


def _write_worker_metadata(outputs_dir: Path) -> None:
    """Record runtime metadata inside the separate writable output directory."""
    try:
        outputs_dir.mkdir(parents=True, exist_ok=True)
        (outputs_dir / "tmp").mkdir(parents=True, exist_ok=True)
        try:
            pytest_version = importlib.metadata.version("pytest")
        except importlib.metadata.PackageNotFoundError:
            pytest_version = None

        metadata = {
            "python_version": platform.python_version(),
            "pytest_version": pytest_version,
            "platform": platform.platform(),
            "uid": os.getuid() if hasattr(os, "getuid") else None,
            "gid": os.getgid() if hasattr(os, "getgid") else None,
        }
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
