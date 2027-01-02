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
                   'req_env["ANDROID_AVD_HOME"]'):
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
