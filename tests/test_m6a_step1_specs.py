import json

import pytest

from asta.mobile.models import (
    aggregate,
    finalize_result,
    ios_host_gate,
    load_mobile_spec_file,
    parse_mobile_check,
)

ANDROID = {
    "id": "login", "name": "Login journey", "platform": "android",
    "app_id": "com.example.app", "app_path": "app.apk",
    "steps": [{"action": "launch"},
              {"action": "tap", "id": "login_button"},
              {"action": "assert_visible", "text": "Welcome"}],
}


def test_caps_enforced():
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "timeout_seconds": 1201})
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "max_screenshots": 51})
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "steps": [{"action": "launch"}] * 201})
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "device": {"api_level": 20}})


def test_secret_literal_rejected_ref_ok():
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "password": "hunter2"})
    c = parse_mobile_check({**ANDROID, "credential_reference": "env:ASTA_PW",
                            "steps": [{"action": "launch"},
                                      {"action": "input", "from_credential": True}]})
    assert c.oracle_authoritative


def test_android_requires_apk_and_valid_steps():
    with pytest.raises(ValueError, match="app_path"):
        parse_mobile_check({k: v for k, v in ANDROID.items() if k != "app_path"})
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "app_path": "../evil.apk"})
    with pytest.raises(ValueError):
        parse_mobile_check({**ANDROID, "steps": [{"action": "tap"}]})
    with pytest.raises(ValueError, match="sandbox-only"):
        parse_mobile_check({**ANDROID, "steps": [
            {"action": "open_link", "url": "https://example.com/x"}]})


def test_inferred_cannot_pass_and_error_not_failed():
    c = parse_mobile_check({**ANDROID, "expected_source": "inferred"})
    r = finalize_result(c, assertions=[{"name": "a", "passed": True, "message": "ok"}],
                        duration=0.1)
    assert r["status"] == "inconclusive"
    c2 = parse_mobile_check(ANDROID)
    r2 = finalize_result(c2, assertions=[], duration=0.1, error="emulator boot timeout")
    assert r2["status"] == "error"
    assert aggregate([r2])["raw_outcome"] == "error"


def test_spec_file_bom_and_hash(tmp_path):
    spec = tmp_path / "mobile.json"
    spec.write_bytes(b"\xef\xbb\xbf" + json.dumps({"checks": [ANDROID]}).encode())
    payload = load_mobile_spec_file(spec, source_root=tmp_path)
    assert payload["files"][0]["sha256"]
    assert payload["checks"][0]["platform"] == "android"


def test_ios_host_gate():
    assert "macOS" in ios_host_gate("win32")
    assert "macOS" in ios_host_gate("linux")
    assert "deferred" in ios_host_gate("darwin")


def test_capabilities_and_adapters_registered():
    from asta.adapters.manifest import AdapterRegistry
    from asta.capability import CapabilityRegistry

    reg = CapabilityRegistry()
    assert reg.get("android_mobile").adapter_id == "mobile_adapter"
    assert reg.get("ios_mobile").adapter_id == "mobile_ios_adapter"
    adapters = AdapterRegistry()
    assert adapters.get("mobile_adapter") is not None
    assert adapters.get("mobile_ios_adapter") is not None
