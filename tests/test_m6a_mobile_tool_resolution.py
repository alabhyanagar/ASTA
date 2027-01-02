"""Regression: android_mobile Error 'mobile tool adb not found'.

sdkmanager DID install platform-tools/emulator/system-image in
Dockerfile.android, but the Docker sandbox allowlist env replaces the
image PATH with /usr/local/bin:/usr/bin:/bin, so bare adb/emulator/
maestro/avdmanager never resolved in the worker. The runner now passes
the Android env explicitly and the worker falls back to absolute
in-image paths.
"""
from pathlib import Path

import pytest

from asta.mobile.execution import resolve_mobile_tools

ROOT = Path(__file__).parent.parent


def _fake_sdk(tmp_path):
    sdk = tmp_path / "android-sdk"
    for rel in ("platform-tools/adb", "emulator/emulator",
                "cmdline-tools/latest/bin/avdmanager"):
        f = sdk / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("#!/bin/sh\n")
    maestro = tmp_path / "maestro" / "bin" / "maestro"
    maestro.parent.mkdir(parents=True)
    maestro.write_text("#!/bin/sh\n")
    return sdk, maestro


def test_resolves_absolute_paths_when_path_lacks_sdk(tmp_path):
    sdk, maestro = _fake_sdk(tmp_path)
    tools = resolve_mobile_tools(lambda t: None, sdk_root=sdk,
                                 maestro_path=maestro)
    assert tools["adb"] == str(sdk / "platform-tools/adb")
    assert tools["emulator"] == str(sdk / "emulator/emulator")
    assert tools["avdmanager"] == str(
        sdk / "cmdline-tools/latest/bin/avdmanager")
    assert tools["maestro"] == str(maestro)


def test_path_hit_keeps_bare_name(tmp_path):
    tools = resolve_mobile_tools(lambda t: f"/usr/bin/{t}",
                                 sdk_root=tmp_path / "nope",
                                 maestro_path=tmp_path / "nope")
    assert tools == {"adb": "adb", "emulator": "emulator",
                     "maestro": "maestro", "avdmanager": "avdmanager"}


def test_missing_everywhere_names_candidate(tmp_path):
    with pytest.raises(RuntimeError, match="platform-tools"):
        resolve_mobile_tools(lambda t: None, sdk_root=tmp_path,
                             maestro_path=tmp_path / "maestro")


def test_runner_passes_android_env_to_container():
    text = (ROOT / "asta/worker/runner.py").read_text()
    assert 'plan_check.adapter_id == "mobile_adapter"' in text
    for needle in ("/opt/android-sdk/platform-tools",
                   "/opt/android-sdk/emulator",
                   "/opt/maestro/bin",
                   'req_env["ANDROID_HOME"] = "/opt/android-sdk"',
                   'req_env["ANDROID_AVD_HOME"]',
                   'req_env["ANDROID_USER_HOME"]',
                   'req_env["HOME"] = "/workspace/outputs"',
                   'req_env["JAVA_HOME"]'):
        assert needle in text


def test_dockerfile_installs_and_verifies_sdk_packages():
    text = (ROOT / "asta/worker/Dockerfile.android").read_text()
    # sdkmanager packages (licenses accepted first).
    assert "yes | sdkmanager --licenses" in text
    for pkg in ('"platform-tools"', '"emulator"',
                '"platforms;android-${ANDROID_API_LEVEL}"',
                '"system-images;android-${ANDROID_API_LEVEL};google_apis;x86_64"'):
        assert pkg in text
    # Image PATH includes the tool dirs (runner mirrors this).
    assert "/opt/android-sdk/platform-tools" in text
    assert "/opt/android-sdk/emulator" in text
    # Build-time verification layer.
    assert "test -x /opt/android-sdk/platform-tools/adb" in text
    assert "test -x /opt/android-sdk/emulator/emulator" in text
    assert "platform-tools/adb version" in text


def test_avdmanager_gets_sdk_root_env_and_existing_avd_home(tmp_path, monkeypatch):
    """Regression: avdmanager create avd NPE 'Path.getFileSystem path null'.

    It ran with no explicit env, no ANDROID_USER_HOME/HOME guarantee,
    and ANDROID_AVD_HOME not yet on disk. Follow-up regression: the
    --sdk_root global flag added for that NPE is rejected by this
    avdmanager ('not a valid global flag'); SDK root must travel via
    ANDROID_HOME/ANDROID_SDK_ROOT env only.
    """
    from asta.mobile.execution import run_mobile_check
    from asta.mobile.models import parse_mobile_check

    monkeypatch.delenv("ANDROID_HOME", raising=False)
    monkeypatch.delenv("ANDROID_SDK_ROOT", raising=False)
    (tmp_path / "app.apk").write_bytes(b"fake")
    check = parse_mobile_check({
        "id": "main", "name": "Main", "platform": "android",
        "app_id": "com.example.app", "app_path": "app.apk",
        "steps": [{"action": "launch"},
                  {"action": "assert_visible", "text": "Home"}]})
    seen = {}

    def runner(argv, *, timeout, env=None, cwd=None):
        if "avdmanager" in argv[0]:
            seen["argv"] = list(argv)
            seen["env"] = dict(env or {})
            seen["avd_home_existed"] = Path(
                seen["env"]["ANDROID_AVD_HOME"]).is_dir()
            return 0, "", ""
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

    out = tmp_path / "out"
    result = run_mobile_check(
        check, spec={}, source_root=tmp_path, output_root=out,
        runner=runner, popen=lambda *a, **k: Proc(),
        tool_probe=lambda t: f"/usr/bin/{t}", sleep=lambda s: None)
    assert result["status"] == "passed", result
    argv, env = seen["argv"], seen["env"]
    assert not any(a.startswith("--sdk_root") for a in argv), argv
    assert argv[1:3] == ["create", "avd"]
    assert "-p" in argv and argv[argv.index("-p") + 1].endswith(
        "asta-main.avd")
    assert env["HOME"] == str(out)
    assert env["ANDROID_USER_HOME"] == str(out / ".android")
    assert env["ANDROID_AVD_HOME"] == str(out / ".android" / "avd")
    assert env["ANDROID_HOME"] == "/opt/android-sdk"
    assert env["ANDROID_SDK_ROOT"] == "/opt/android-sdk"
    assert env["JAVA_HOME"] == "/usr/lib/jvm/java-17-openjdk-amd64"
    assert seen["avd_home_existed"] is True
