import yaml

from asta.mobile.maestro import flow_segments, generate_flow
from asta.mobile.models import parse_mobile_check

CHECK = {
    "id": "login", "name": "Login", "platform": "android",
    "app_id": "com.example.app", "app_path": "app.apk",
    "credential_reference": "env:ASTA_PW",
    "steps": [
        {"action": "launch", "clear_state": True},
        {"action": "tap", "id": "login_button"},
        {"action": "input", "from_credential": True},
        {"action": "assert_visible", "text": "Welcome"},
        {"action": "screenshot", "name": "home"},
        {"action": "swipe", "direction": "up"},
        {"action": "back"},
    ],
}


def test_flow_yaml_deterministic_and_credential_placeholder():
    check = parse_mobile_check(CHECK)
    flow = generate_flow(check)
    assert flow == generate_flow(check)
    assert "${ASTA_MOBILE_INPUT}" in flow
    header, body = flow.split("---\n", 1)
    assert yaml.safe_load(header) == {"appId": "com.example.app"}
    commands = yaml.safe_load(body)
    assert commands[0] == {"launchApp": {"appId": "com.example.app",
                                         "clearState": True}}
    assert {"tapOn": {"id": "login_button"}} in commands
    assert {"takeScreenshot": "home"} in commands


def test_adb_steps_split_segments_in_order():
    check = parse_mobile_check({**CHECK, "steps": [
        {"action": "launch"},
        {"action": "permission", "permission": "android.permission.CAMERA",
         "grant": False},
        {"action": "assert_visible", "text": "Camera denied"},
        {"action": "airplane_mode", "enabled": True},
        {"action": "assert_visible", "text": "Offline"},
    ]})
    segments = flow_segments(check)
    assert [s["kind"] for s in segments] == [
        "maestro", "adb", "maestro", "adb", "maestro"]
    assert segments[1]["step"]["permission"].endswith("CAMERA")


def test_android_dockerfile_pinned():
    from pathlib import Path

    text = (Path(__file__).parent.parent
            / "asta/worker/Dockerfile.android").read_text()
    # Base must stay bookworm-pinned: trixie dropped openjdk-17.
    assert "FROM python:3.12-slim-bookworm" in text
    assert "openjdk-17-jdk-headless" in text
    assert "libasound2" in text
    assert "MAESTRO_VERSION=2.14.0" in text
    assert "system-images;android-${ANDROID_API_LEVEL};google_apis;x86_64" in text
    assert "asta-worker-android" in text
    assert "USER 1000:1000" in text
    # slim-bookworm has no groupadd/useradd without passwd, and passwd
    # installs them in /usr/sbin, which the image PATH omits.
    assert "install -y --no-install-recommends passwd" in text
    assert "/usr/sbin/groupadd -g 1000 asta" in text
    assert "/usr/sbin/useradd -u 1000" in text
    assert "RUN groupadd" not in text
