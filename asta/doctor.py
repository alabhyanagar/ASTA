"""`asta doctor`: first-run environment checks with exact fix commands.

Read-only: never installs, pulls, or builds unless --wheel is given
(wheel build smoke into a temp dir). Every failing/warning check names
the exact command that fixes it.
"""
from __future__ import annotations

import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

WORKER_IMAGES = (
    ("asta-worker:1.0", "docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."),
    ("asta-worker-node:1.1", "docker build -t asta-worker-node:1.1 -f asta/worker/Dockerfile.node ."),
    ("asta-worker-go:1.1", "docker build -t asta-worker-go:1.1 -f asta/worker/Dockerfile.go ."),
    ("asta-worker-playwright:1.1",
     "docker build -t asta-worker-playwright:1.1 -f asta/worker/Dockerfile.playwright ."),
    ("asta-worker-security:1.1",
     "docker build -t asta-worker-security:1.1 -f asta/worker/Dockerfile.security ."),
    ("asta-worker-java:1.1", "docker build -t asta-worker-java:1.1 -f asta/worker/Dockerfile.java ."),
    ("asta-worker-dotnet:1.1",
     "docker build -t asta-worker-dotnet:1.1 -f asta/worker/Dockerfile.dotnet ."),
    ("asta-worker-android:1.0",
     "docker build -t asta-worker-android:1.0 -f asta/worker/Dockerfile.android ."),
)
# Align with the Android adapter scratch cap (ANDROID_DISK_MB = 16 GiB):
# a mobile run may write up to that much AVD/APK data under outputs, so
# warn below it. Kept as a literal to avoid importing mobile models here;
# tests/test_m6a_mobile_disk_limit.py pins the two together.
MIN_DISK_FREE_BYTES = 16 * 1024**3
Runner = Callable[..., tuple[int, str, str]]


def _default_runner(argv: list[str], *, timeout: float = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"


def _check(name: str, status: str, detail: str, fix: str = "") -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def wheel_build_smoke(source_root: Path | None = None, *,
                      runner: Runner | None = None,
                      which: Callable[[str], str | None] | None = None,
                      ) -> dict[str, Any]:
    """Build the wheel into a temp dir and verify its contents.

    Builder fallback chain: `uv build` first (uv-managed venvs ship no
    pip), then `python -m build`, then `python -m pip wheel`
    (--no-build-isolation first, build isolation if setuptools is
    missing). Documented manual equivalent:
      uv build --wheel --out-dir dist
      python -m venv .venv-clean; .venv-clean/Scripts/python -m pip install dist/*.whl
      .venv-clean/Scripts/asta --help
    """
    run = runner or _default_runner
    find = which or shutil.which
    root = (source_root or Path.cwd()).resolve()
    if not (root / "pyproject.toml").is_file():
        return _check("wheel_build", "warn",
                      f"no pyproject.toml in {root}; run from the ASTA repo root",
                      "cd <asta-repo> then re-run: asta doctor --wheel")
    with tempfile.TemporaryDirectory(prefix="asta-wheel-") as tmp:
        attempts: list[tuple[str, list[str]]] = []
        uv = find("uv")
        if uv:
            attempts.append(("uv build",
                             [uv, "build", "--wheel", "--out-dir", tmp,
                              str(root)]))
        attempts.append(("python -m build",
                         [sys.executable, "-m", "build", "--wheel",
                          "--outdir", tmp, str(root)]))
        attempts.append(("python -m pip wheel",
                         [sys.executable, "-m", "pip", "wheel", str(root),
                          "--no-deps", "--no-build-isolation", "-w", tmp]))
        builder = ""
        failures: list[str] = []
        wheels: list[Path] = []
        for label, argv in attempts:
            code, out, err = run(argv, timeout=300)
            if (label == "python -m pip wheel" and code != 0
                    and "setuptools" in (err + out)):
                # Build isolation fetches setuptools/wheel (needs network).
                code, out, err = run(
                    [sys.executable, "-m", "pip", "wheel", str(root),
                     "--no-deps", "-w", tmp], timeout=300)
            wheels = sorted(Path(tmp).glob("*.whl"))
            if code == 0 and wheels:
                builder = label
                break
            detail = (err or out).strip().splitlines()
            failures.append(f"{label}: {detail[-1] if detail else 'no output'}")
            wheels = []
        if not builder or not wheels:
            return _check(
                "wheel_build", "fail",
                "wheel build failed via every builder ("
                + "; ".join(failures)[-400:] + ")",
                "uv-managed venvs have no pip: install uv, then "
                "uv build --wheel --out-dir dist; or add a builder to "
                "the venv (uv pip install build) and re-run: "
                "asta doctor --wheel")
        with zipfile.ZipFile(wheels[0]) as zf:
            names = set(zf.namelist())
        missing = [n for n in ("asta/cli.py", "asta/mobile/models.py",
                               "asta/doctor.py") if n not in names]
        entry = [n for n in names if n.endswith("entry_points.txt")]
        if missing or not entry:
            return _check("wheel_build", "fail",
                          f"wheel {wheels[0].name} missing {missing or 'entry_points'}",
                          "check [tool.setuptools.packages.find] in pyproject.toml")
        return _check("wheel_build", "ok",
                      f"built {wheels[0].name} via {builder} "
                      f"({wheels[0].stat().st_size} bytes, "
                      f"{len(names)} files, entry point present)")


def run_doctor(*, workspace: Path | None = None, port: int = 8000,
               check_wheel: bool = False,
               runner: Runner | None = None,
               which: Callable[[str], str | None] | None = None,
               disk_free: int | None = None,
               port_free: bool | None = None) -> dict[str, Any]:
    run = runner or _default_runner
    find = which or shutil.which
    checks: list[dict[str, Any]] = []

    from asta import __version__

    py_ok = sys.version_info >= (3, 12)
    checks.append(_check(
        "python", "ok" if py_ok else "fail",
        f"Python {platform.python_version()} ({sys.executable}); ASTA {__version__}",
        "" if py_ok else "install Python 3.12+ and recreate .venv: "
                          "python -m venv .venv"))

    docker_cli = find("docker")
    daemon_ok = False
    if not docker_cli:
        checks.append(_check(
            "docker_cli", "fail", "docker CLI not found on PATH",
            "install/start Docker Desktop (WSL2 backend on Windows), "
            "then re-run: asta doctor"))
    else:
        code, out, err = run(["docker", "info", "--format", "{{.ServerVersion}}"],
                             timeout=20)
        daemon_ok = code == 0
        checks.append(_check(
            "docker_daemon", "ok" if daemon_ok else "fail",
            f"Docker daemon {out.strip()}" if daemon_ok
            else f"Docker daemon unreachable: {(err or out).strip()[-300:]}",
            "" if daemon_ok else "start Docker Desktop and wait for the "
                                  "Linux engine, then: docker info"))
    if daemon_ok:
        for image, fix in WORKER_IMAGES:
            code, _, _ = run(["docker", "image", "inspect", image], timeout=20)
            required = image == "asta-worker:1.0"
            checks.append(_check(
                f"image:{image}",
                "ok" if code == 0 else ("fail" if required else "warn"),
                "present" if code == 0 else "missing (checks using it will error)",
                "" if code == 0 else fix))
    else:
        checks.append(_check(
            "worker_images", "warn",
            "not checked (Docker daemon unreachable)",
            "fix Docker first, then build images; base: "
            "docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."))

    if port_free is None:
        with socket.socket() as sock:
            sock.settimeout(1)
            port_free = sock.connect_ex(("127.0.0.1", port)) != 0
    checks.append(_check(
        f"port:{port}", "ok" if port_free else "warn",
        f"port {port} free for `asta serve`" if port_free
        else f"port {port} already in use (asta serve will fail to bind)",
        "" if port_free else f"stop the process on {port} or use: "
                              f"asta serve --port {port + 1}"))

    root = (workspace or Path.cwd()).resolve()
    free = disk_free if disk_free is not None else shutil.disk_usage(root).free
    checks.append(_check(
        "disk", "ok" if free >= MIN_DISK_FREE_BYTES else "warn",
        f"{free / 1024**3:.1f} GiB free at {root} "
        f"(worker images + Android SDK + up to 16 GiB emulator "
        f"scratch per mobile run)",
        "" if free >= MIN_DISK_FREE_BYTES else
        "free disk space; inspect Docker usage: docker system df"))

    from asta.mobile.models import ios_host_gate

    kvm = Path("/dev/kvm").exists()
    checks.append(_check(
        "android_emulator", "ok" if kvm else "warn",
        "/dev/kvm present (emulator acceleration available)" if kvm
        else "no /dev/kvm visible here; Android emulator needs KVM/nested "
             "virtualization (Docker Desktop/WSL2) or it boots very slowly "
             "and mobile runs label Error (environment)",
        "" if kvm else "enable nested virtualization for WSL2/Docker "
                        "Desktop, restart Docker, re-run: asta doctor"))
    checks.append(_check(
        "ios_host_gate", "warn", ios_host_gate(),
        "use a Mac with Xcode for iOS; on Windows/Linux iOS checks "
        "report unsupported (never fake-passed)"))

    if check_wheel:
        checks.append(wheel_build_smoke(runner=run, which=find))

    failed = [c for c in checks if c["status"] == "fail"]
    warned = [c for c in checks if c["status"] == "warn"]
    return {
        "ok": not failed,
        "status": "fail" if failed else ("warn" if warned else "ok"),
        "checks": checks,
        "summary": (f"{len(checks) - len(failed) - len(warned)} ok, "
                    f"{len(warned)} warning(s), {len(failed)} failure(s)"),
    }
