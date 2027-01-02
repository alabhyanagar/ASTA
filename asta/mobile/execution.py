"""Android emulator execution (M6a step 4) + iOS host gate (step 5).

Transport/environment failures (emulator boot, adb, install, missing
tools/KVM) are Error, never Failed. Assertion failures reported by
Maestro are Failed. Inferred expectations cannot pass/fail. The
emulator is always killed and cleanup verified; screenshots and a
redacted logcat tail are evidence. Fake-faithful tests inject a command
runner + emulator process; live emulator execution is NOT verified
until the user manual test (no Docker/KVM in the build environment).
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from asta.mobile.maestro import CREDENTIAL_ENV, flow_segments, render_flow_yaml
from asta.mobile.models import (
    ANDROID_API_LEVEL,
    MobileCheckSpec,
    finalize_result,
    ios_host_gate,
)

CommandRunner = Callable[..., tuple[int, str, str]]
_SECRET_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*\S+",
    re.I)
# In-image tool locations (Dockerfile.android). The Docker sandbox
# allowlist env replaces the image PATH with /usr/local/bin:/usr/bin:/bin,
# so bare names (adb/emulator/maestro/avdmanager) do not resolve even
# though sdkmanager installed them under /opt/android-sdk. Resolve by
# absolute path as a fallback; the runner also sets the Android env.
ANDROID_SDK_ROOT = "/opt/android-sdk"
_TOOL_RELATIVE_PATHS = {
    "adb": "platform-tools/adb",
    "emulator": "emulator/emulator",
    "avdmanager": "cmdline-tools/latest/bin/avdmanager",
    "sdkmanager": "cmdline-tools/latest/bin/sdkmanager",
}
_MAESTRO_PATH = "/opt/maestro/bin/maestro"


def resolve_mobile_tools(
    probe: Callable[[str], str | None],
    sdk_root: str | Path | None = None,
    maestro_path: str | Path | None = None,
) -> dict[str, str]:
    """Map tool name -> argv[0]. PATH hit keeps the bare name (fake
    runners/tests see stable argv); otherwise fall back to the known
    in-image absolute path; missing everywhere raises RuntimeError."""
    root = Path(sdk_root or os.environ.get("ANDROID_HOME")
                or os.environ.get("ANDROID_SDK_ROOT") or ANDROID_SDK_ROOT)
    tools: dict[str, str] = {}
    for tool in ("adb", "emulator", "maestro", "avdmanager"):
        if probe(tool):
            tools[tool] = tool
            continue
        candidate = (Path(maestro_path or _MAESTRO_PATH) if tool == "maestro"
                     else root / _TOOL_RELATIVE_PATHS[tool])
        if candidate.is_file():
            tools[tool] = str(candidate)
            continue
        raise RuntimeError(
            f"mobile tool {tool!r} not found in runner image "
            f"(not on PATH and {candidate} missing); "
            "rebuild asta-worker-android:1.0 "
            "(docker build -t asta-worker-android:1.0 "
            "-f asta/worker/Dockerfile.android .)")
    return tools


_ASSERTION_HINTS = (
    "assertion is false", "element not found", "assertvisible",
    "assertnotvisible", "no element found", "is false",
)


def _redact(text: str, credential: str | None) -> str:
    out = _SECRET_RE.sub(r"\1=REDACTED", text or "")
    if credential:
        out = out.replace(credential, "REDACTED")
    return out


def _default_runner(argv: list[str], *, timeout: float,
                    env: dict[str, str] | None = None,
                    cwd: Path | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=env, cwd=cwd,
                              stdin=subprocess.DEVNULL, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        return 124, exc.stdout or "", f"timeout after {timeout}s: {argv[0]}"
    except OSError as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_mobile_check(
    check: MobileCheckSpec, *, spec: dict[str, Any],
    source_root: Path | None = None, output_root: Path | None = None,
    credential: str | None = None,
    runner: CommandRunner | None = None,
    popen: Callable[..., Any] | None = None,
    tool_probe: Callable[[str], str | None] | None = None,
    host_platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    kvm_available: bool | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    if check.platform == "ios":
        return finalize_result(
            check, assertions=[], duration=time.monotonic() - started,
            unsupported=ios_host_gate(host_platform),
            evidence={"host_gate": True, "live_verified": False,
                      "host_platform": host_platform or sys.platform,
                      "cleanup_verified": True})
    run = runner or _default_runner
    probe = tool_probe or shutil.which
    source = (source_root or Path("/workspace/source")).resolve()
    outputs = (output_root or Path("/workspace/outputs")).resolve()
    artifact_dir = outputs / "mobile_artifacts" / check.id
    evidence: dict[str, Any] = {
        "platform": "android", "app_id": check.app_id,
        "device_profile": check.device.model_dump(),
        "live_verified": False,
        "verification_label": "not-live-verified (emulator manual test pending)",
        "screenshots": [], "cleanup_verified": False,
    }
    assertions: list[dict[str, Any]] = []
    emulator_proc: Any = None
    tools: dict[str, str] = {"adb": "adb"}
    serial = "emulator-5554"
    deadline = started + check.timeout_seconds

    def remaining(cap: float) -> float:
        return max(1.0, min(cap, deadline - time.monotonic()))

    try:
        if check.app_path and check.app_path.lower().endswith(".aab"):
            return finalize_result(
                check, assertions=[], duration=time.monotonic() - started,
                unsupported="AAB artifacts unsupported in v1 (bundletool "
                            "deferred); provide an APK",
                evidence=evidence)
        if check.device.api_level != ANDROID_API_LEVEL:
            return finalize_result(
                check, assertions=[], duration=time.monotonic() - started,
                unsupported=f"runner image contains Android API "
                            f"{ANDROID_API_LEVEL} system image only; spec "
                            f"requests API {check.device.api_level}",
                evidence=evidence)
        apk = (source / Path(*str(check.app_path).split("/"))).resolve()
        if source not in apk.parents or not apk.is_file():
            raise RuntimeError(f"app artifact missing in source mount: {check.app_path!r}")
        bound = (spec.get("bound_files") or {}).get(check.app_path)
        actual_hash = _sha256_file(apk)
        evidence["app_sha256"] = actual_hash
        if bound and bound != actual_hash:
            raise RuntimeError(
                "app artifact changed after approval (hash mismatch); "
                "regenerate the plan and re-approve")
        tools = resolve_mobile_tools(probe)
        evidence["kvm_available"] = (Path("/dev/kvm").exists()
                                     if kvm_available is None
                                     else kvm_available)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        avd_name = f"asta-{check.id}"
        # avdmanager NPEs ('Path.getFileSystem() because path is null')
        # when it cannot derive the SDK/user/AVD locations from the
        # environment: the sandbox allowlist strips the image ENV, and
        # this call previously ran with no explicit env at all, before
        # ANDROID_AVD_HOME existed on disk. Build the full env first,
        # create the dirs, explicit AVD path/device. No --sdk_root
        # flag: this avdmanager rejects it as a global flag; the
        # ANDROID_HOME/ANDROID_SDK_ROOT env below carries the SDK root.
        sdk_root = (os.environ.get("ANDROID_HOME")
                    or os.environ.get("ANDROID_SDK_ROOT")
                    or ANDROID_SDK_ROOT)
        android_user_home = outputs / ".android"
        avd_home = android_user_home / "avd"
        avd_home.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "ANDROID_SERIAL": serial}
        env["HOME"] = str(outputs)
        env["ANDROID_HOME"] = sdk_root
        env["ANDROID_SDK_ROOT"] = sdk_root
        env["ANDROID_USER_HOME"] = str(android_user_home)
        env["ANDROID_AVD_HOME"] = str(avd_home)
        env["JAVA_HOME"] = "/usr/lib/jvm/java-17-openjdk-amd64"
        if credential:
            env[CREDENTIAL_ENV] = credential
        code, out, err = run(
            [tools["avdmanager"],
             "create", "avd", "-n", avd_name, "-k",
             f"system-images;android-{ANDROID_API_LEVEL};google_apis;x86_64",
             "-d", "pixel_6",
             "-p", str(avd_home / f"{avd_name}.avd"),
             "--force"],
            timeout=remaining(120), env=env)
        if code != 0:
            raise RuntimeError(f"avdmanager create avd failed: {_redact(err or out, credential)[-500:]}")
        spawn = popen or subprocess.Popen
        # Capture emulator output to a log file: discarding it made boot
        # failures undiagnosable ("exited during boot" with no reason).
        emulator_log = artifact_dir / "emulator.log"
        evidence["emulator_log"] = f"mobile_artifacts/{check.id}/emulator.log"
        accel = "on" if evidence["kvm_available"] else "off"
        evidence["emulator_accel"] = accel
        # No KVM (Docker Desktop/WSL2 without nested virtualization):
        # the emulator refuses `-accel off` outright ("Software CPU
        # emulation (-accel off) is not supported ... set
        # ANDROID_I_WANT_MY_TCG=yes to force TCG software emulation",
        # manual run m6a-run-8). Force TCG and trim resources so the
        # unaccelerated boot has a chance inside the check deadline:
        # 2 cores, RAM capped at 2 GiB, 2 GiB userdata partition, no
        # snapshots/cameras. KVM path unchanged.
        emulator_env = dict(env)
        tcg = accel == "off"
        evidence["emulator_tcg"] = tcg
        if tcg:
            emulator_env["ANDROID_I_WANT_MY_TCG"] = "yes"
        # -no-metrics/-no-sim: sandbox has no network, and
        # metrics/modem/update-check only add boot noise + stalls under
        # TCG (m6a-run-10: modem chardev '::1' resolution failure,
        # UpdateCheck failure). Both flags are in emulator help.
        # NOTE: there is no -no-netsim flag (m6a-run-11: emulator 37
        # exited 'unknown option: -no-netsim'); netsim/modem noise is
        # acceptable and the runner's localhost extra_host helps the
        # modem chardev resolve.
        emulator_argv = [
            tools["emulator"], "-avd", avd_name, "-no-window", "-no-audio",
            "-no-boot-anim", "-no-metrics", "-no-sim",
            "-gpu", "swiftshader_indirect",
            "-accel", accel,
            "-memory", str(min(check.device.ram_mb, 2048) if tcg
                           else check.device.ram_mb),
            "-cores", "2",
            "-no-snapshot-save", "-no-snapshot-load", "-wipe-data"]
        if tcg:
            emulator_argv += ["-no-snapshot", "-partition-size", "2048",
                              "-camera-back", "none",
                              "-camera-front", "none"]
        log_fh = emulator_log.open("wb")
        try:
            emulator_proc = spawn(
                emulator_argv,
                stdout=log_fh, stderr=subprocess.STDOUT, env=emulator_env)
        finally:
            log_fh.close()

        def emulator_tail() -> str:
            try:
                text = emulator_log.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                return ""
            return _redact(text.strip(), credential)[-800:]

        # Wait for boot completion (environment error on timeout).
        # TCG first boot is very slow: give boot everything except a
        # 120s reserve for install + Maestro + logcat, within the
        # check deadline (900s default spec timeout; cap 1200s).
        boot_deadline = min(deadline,
                            max(time.monotonic() + 60, deadline - 120))
        booted = False
        while time.monotonic() < boot_deadline:
            if emulator_proc.poll() is not None:
                raise RuntimeError(
                    "emulator exited during boot "
                    f"(accel={accel}, kvm={evidence['kvm_available']}): "
                    f"{emulator_tail() or 'no emulator output captured'}")
            code, out, _ = run(
                [tools["adb"], "-s", serial, "shell", "getprop", "sys.boot_completed"],
                timeout=remaining(15), env=env)
            if code == 0 and out.strip() == "1":
                booted = True
                break
            sleep(2)
        if not booted:
            raise RuntimeError(
                "emulator boot timeout (environment; check KVM/nested "
                "virtualization and Docker Desktop resources): "
                f"{emulator_tail() or 'no emulator output captured'}")
        evidence["emulator_booted"] = True
        code, out, err = run(
            [tools["adb"], "-s", serial, "install", "-r", str(apk)],
            timeout=remaining(180), env=env)
        if code != 0 or "Success" not in (out + err):
            raise RuntimeError(
                f"adb install failed: {_redact(err or out, credential)[-500:]}")
        assertions.append({"name": "app_installs", "passed": True,
                           "message": f"APK installed ({check.app_id})"})
        # Ordered segments: Maestro flows interleaved with adb steps.
        for index, segment in enumerate(flow_segments(check)):
            if time.monotonic() > deadline:
                raise RuntimeError("mobile check timeout exceeded")
            if segment["kind"] == "adb":
                step = segment["step"]
                if step["action"] == "permission":
                    verb = "grant" if step["grant"] else "revoke"
                    argv = [tools["adb"], "-s", serial, "shell", "pm", verb,
                            check.app_id, step["permission"]]
                    label = f"permission {verb} {step['permission']}"
                else:
                    verb = "enable" if step["enabled"] else "disable"
                    argv = [tools["adb"], "-s", serial, "shell", "cmd", "connectivity",
                            "airplane-mode", verb]
                    label = f"airplane_mode {verb}"
                code, out, err = run(argv, timeout=remaining(30), env=env)
                if code != 0:
                    raise RuntimeError(
                        f"{label} failed (environment): "
                        f"{_redact(err or out, credential)[-300:]}")
                assertions.append({"name": label.replace(" ", "_"),
                                   "passed": True, "message": label})
                continue
            flow_path = artifact_dir / f"flow-{index}.yaml"
            flow_path.write_text(
                render_flow_yaml(check, segment["commands"]), encoding="utf-8")
            code, out, err = run(
                [tools["maestro"], "test", str(flow_path)],
                timeout=remaining(check.timeout_seconds), env=env,
                cwd=artifact_dir)
            tail = _redact((out + "\n" + err).strip(), credential)[-2000:]
            if code == 0:
                assertions.append({
                    "name": f"maestro_segment_{index}", "passed": True,
                    "message": f"Maestro segment {index} passed"})
            elif any(hint in tail.lower() for hint in _ASSERTION_HINTS):
                assertions.append({
                    "name": f"maestro_segment_{index}", "passed": False,
                    "message": f"Maestro assertion failed in segment "
                               f"{index}: {tail[-500:]}"})
                break
            else:
                raise RuntimeError(
                    f"Maestro execution error (environment/transport) in "
                    f"segment {index}: {tail[-500:]}")
        # Evidence: screenshots (capped) + redacted logcat tail.
        shots = sorted(artifact_dir.rglob("*.png"))[: check.max_screenshots]
        evidence["screenshots"] = [
            {"file": f"mobile_artifacts/{check.id}/{p.relative_to(artifact_dir).as_posix()}",
             "bytes": p.stat().st_size, "sha256": _sha256_file(p)}
            for p in shots]
        code, out, _ = run(
            [tools["adb"], "-s", serial, "logcat", "-d", "-t", "200"],
            timeout=remaining(30), env=env)
        evidence["logcat_tail"] = _redact(out, credential)[-8000:]
        return finalize_result(
            check, assertions=assertions,
            duration=time.monotonic() - started, evidence=evidence)
    except Exception as exc:  # environment/transport => Error, never Failed
        return finalize_result(
            check, assertions=assertions,
            duration=time.monotonic() - started,
            error=f"{type(exc).__name__}: {_redact(str(exc), credential)}",
            evidence=evidence)
    finally:
        # Cleanup always: kill emulator, verify the process is gone.
        try:
            run([tools["adb"], "-s", serial, "emu", "kill"], timeout=15)
        except Exception:
            pass
        if emulator_proc is not None:
            try:
                emulator_proc.wait(timeout=20)
            except Exception:
                try:
                    emulator_proc.terminate()
                    emulator_proc.wait(timeout=10)
                except Exception:
                    pass
            evidence["cleanup_verified"] = emulator_proc.poll() is not None
        else:
            evidence["cleanup_verified"] = True
