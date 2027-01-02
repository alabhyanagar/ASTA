"""M6a emulator boot: /dev/kvm request, device-rejection fallback,
emulator stderr tail in Error detail (manual run m6a-run-7)."""
import hashlib
from pathlib import Path

import pytest
from docker.errors import APIError

from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.mobile_worker import run_payload
from asta.worker.sandbox import (
    ExecutionRequest,
    NetworkPolicy,
    ResourceLimits,
)

CHECK = {
    "id": "login", "name": "Login", "platform": "android",
    "app_id": "com.example.app", "app_path": "app.apk",
    "steps": [{"action": "launch"}, {"action": "assert_visible", "text": "Hi"}],
}


def test_runner_requests_kvm_without_host_path_check():
    # Windows host has no /dev/kvm path; WSL2 VM may still provide it.
    src = Path("asta/worker/runner.py").read_text(encoding="utf-8")
    mobile = src[src.index("devices=("):]
    assert 'Path("/dev/kvm").exists()' not in mobile[:400]
    assert '"/dev/kvm"' in mobile[:400]


class _FakeContainer:
    short_id = "abc123"

    def __init__(self):
        self.started = False
        self.removed = False

    def start(self):
        self.started = True

    def remove(self, force=False):
        self.removed = True


class _FakeAPI:
    def __init__(self, fail_first_with=None):
        self.calls = []
        self.fail_first_with = fail_first_with
        self.container = _FakeContainer()

    def create_host_config(self, **kwargs):
        return dict(kwargs)

    def create_container(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_first_with and len(self.calls) == 1:
            raise APIError(self.fail_first_with)
        return {"Id": "abc123"}


class _FakeContainers:
    def __init__(self, container):
        self._container = container

    def get(self, _id):
        return self._container


class _FakeClient:
    def __init__(self, api):
        self.api = api
        self.containers = _FakeContainers(api.container)


def _sandbox(api):
    sb = DockerSandbox.__new__(DockerSandbox)
    sb._docker_client = _FakeClient(api)
    sb._docker_mounts = {}
    sb._network_name = None
    return sb


def _request():
    return ExecutionRequest(
        command=["python", "-m", "asta.worker.mobile_worker"],
        workdir="/workspace/source", env={},
        resource_limits=ResourceLimits(), network_policy=NetworkPolicy(),
        mounts=[], timeout_seconds=480, devices=("/dev/kvm",))


def test_device_rejection_retries_without_kvm():
    api = _FakeAPI(fail_first_with=(
        "error gathering device information while adding custom device "
        '"/dev/kvm": no such file or directory'))
    sb = _sandbox(api)
    req = _request()
    container = sb._create_and_start_container(
        request=req, host_config=sb._build_host_config(req),
        phase="execution", create_kwargs={"image": "asta-worker-android:1.0"})
    assert container.started
    assert len(api.calls) == 2
    assert api.calls[0]["host_config"]["devices"] == ["/dev/kvm:/dev/kvm:rwm"]
    assert "devices" not in api.calls[1]["host_config"]


def test_non_device_error_not_retried():
    api = _FakeAPI(fail_first_with="image not found")
    sb = _sandbox(api)
    req = _request()
    with pytest.raises(RuntimeError, match="image not found"):
        sb._create_and_start_container(
            request=req, host_config=sb._build_host_config(req),
            phase="execution", create_kwargs={"image": "x"})
    assert len(api.calls) == 1


class _DeadProc:
    def poll(self):
        return 1

    def wait(self, timeout=None):
        return 1

    def terminate(self):
        pass


def test_emulator_exit_error_includes_stderr_tail(tmp_path):
    (tmp_path / "app.apk").write_bytes(b"fake-apk")
    (tmp_path / "mobile.json").write_text("{}")
    payload = {"spec": {
        "adapter_id": "mobile_adapter", "tool_name": "asta-mobile-worker",
        "mobile_platform": "android", "checks": [CHECK],
        "spec_files": [{"file": "mobile.json",
                        "sha256": hashlib.sha256(b"{}").hexdigest()}],
        "bound_files": {"app.apk": hashlib.sha256(b"fake-apk").hexdigest()},
    }}
    captured = {}

    def popen(argv, **kwargs):
        captured["argv"] = list(argv)
        kwargs["stdout"].write(b"PANIC: Broken AVD system path\n")
        kwargs["stdout"].flush()
        return _DeadProc()

    def runner(argv, *, timeout, env=None, cwd=None):
        return 0, "", ""

    out = run_payload(payload, source_root=tmp_path,
                      output_root=tmp_path / "out", runner=runner,
                      popen=popen, tool_probe=lambda t: f"/usr/bin/{t}")
    result = out["mobile_results"][0]
    assert result["status"] == "error"
    assert "PANIC: Broken AVD system path" in result["first_error"]
    argv = captured["argv"]
    for flag in ("-no-window", "-no-audio", "-no-boot-anim"):
        assert flag in argv
    assert argv[argv.index("-gpu") + 1] == "swiftshader_indirect"
    assert argv[argv.index("-accel") + 1] in ("on", "off")
    assert result["evidence"]["emulator_accel"] in ("on", "off")


def _run_with_kvm(tmp_path, kvm):
    from asta.mobile.execution import run_mobile_check
    from asta.mobile.models import parse_mobile_check

    (tmp_path / "app.apk").write_bytes(b"fake")
    check = parse_mobile_check({
        "id": "main", "name": "Main", "platform": "android",
        "app_id": "com.example.app", "app_path": "app.apk",
        "timeout_seconds": 600,
        "device": {"ram_mb": 4096},
        "steps": [{"action": "launch"},
                  {"action": "assert_visible", "text": "Home"}]})
    captured = {}

    def runner(argv, *, timeout, env=None, cwd=None):
        if "getprop" in argv:
            return 0, "1\n", ""
        if "install" in argv:
            return 0, "Success", ""
        return 0, "ok", ""

    class Proc:
        killed = False

        def poll(self):
            return 0 if self.killed else None

        def wait(self, timeout=None):
            self.killed = True
            return 0

        def terminate(self):
            self.killed = True

    def popen(argv, **kwargs):
        captured["argv"] = list(argv)
        captured["env"] = dict(kwargs.get("env") or {})
        return Proc()

    result = run_mobile_check(
        check, spec={}, source_root=tmp_path,
        output_root=tmp_path / "out", runner=runner, popen=popen,
        tool_probe=lambda t: f"/usr/bin/{t}", sleep=lambda s: None,
        kvm_available=kvm)
    assert result["status"] == "passed", result
    return captured, result


def test_no_kvm_forces_tcg_with_trimmed_resources(tmp_path):
    """Regression m6a-run-8: emulator refuses -accel off unless
    ANDROID_I_WANT_MY_TCG=yes forces TCG software emulation."""
    captured, result = _run_with_kvm(tmp_path, kvm=False)
    argv, env = captured["argv"], captured["env"]
    assert env["ANDROID_I_WANT_MY_TCG"] == "yes"
    assert argv[argv.index("-accel") + 1] == "off"
    assert argv[argv.index("-cores") + 1] == "2"
    # RAM capped for TCG even though spec asked 4096.
    assert argv[argv.index("-memory") + 1] == "2048"
    assert "-no-snapshot" in argv
    assert argv[argv.index("-partition-size") + 1] == "2048"
    assert result["evidence"]["emulator_tcg"] is True
    assert result["evidence"]["emulator_accel"] == "off"


def test_kvm_path_unchanged_no_tcg_env(tmp_path):
    captured, result = _run_with_kvm(tmp_path, kvm=True)
    argv, env = captured["argv"], captured["env"]
    assert "ANDROID_I_WANT_MY_TCG" not in env
    assert argv[argv.index("-accel") + 1] == "on"
    assert argv[argv.index("-memory") + 1] == "4096"
    assert "-partition-size" not in argv
    assert result["evidence"]["emulator_tcg"] is False


def test_boot_noise_flags_and_timeout_cap(tmp_path):
    """Regression m6a-run-10: TCG boot timed out at 660s planned with
    modem '::1' resolution + UpdateCheck noise. Emulator must disable
    metrics/sim (there is no -no-netsim flag: m6a-run-11 emulator 37
    exited 'unknown option: -no-netsim'); spec timeout cap
    1200/default 900; runner adds localhost extra_host for mobile."""
    captured, _ = _run_with_kvm(tmp_path, kvm=False)
    argv = captured["argv"]
    for flag in ("-no-metrics", "-no-sim"):
        assert flag in argv
    assert "-no-netsim" not in argv
    from asta.mobile.models import MAX_TIMEOUT, parse_mobile_check
    assert MAX_TIMEOUT == 1200.0
    check = parse_mobile_check(CHECK)
    assert check.timeout_seconds == 900.0
    with pytest.raises(ValueError):
        parse_mobile_check({**CHECK, "timeout_seconds": 1201})
    assert parse_mobile_check(
        {**CHECK, "timeout_seconds": 1200}).timeout_seconds == 1200
    # m6a-run-11: iOS check hit the stale 600s cap in the base worker
    # image; the same model parses both platforms, so the 900s default
    # must validate for iOS too (both images rebuilt on retest).
    ios = parse_mobile_check(
        {k: v for k, v in CHECK.items() if k != "app_path"} | {"platform": "ios"})
    assert ios.timeout_seconds == 900.0
    src = Path("asta/worker/runner.py").read_text(encoding="utf-8")
    assert '"localhost": "127.0.0.1"' in src
    from asta.adapters.mobile_adapter import MOBILE_ADAPTER_MANIFEST
    assert MOBILE_ADAPTER_MANIFEST.limits.timeout_seconds == 1500
