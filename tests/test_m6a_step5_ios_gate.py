import hashlib

from asta.worker.mobile_worker import run_payload

IOS = {"id": "ios-login", "name": "iOS login", "platform": "ios",
       "app_id": "com.example.app",
       "steps": [{"action": "launch"},
                 {"action": "assert_visible", "text": "Welcome"}]}


def _payload(tmp_path):
    (tmp_path / "mobile.json").write_text("{}")
    return {"spec": {
        "adapter_id": "mobile_ios_adapter", "tool_name": "asta-mobile-ios-worker",
        "mobile_platform": "ios", "checks": [IOS],
        "spec_files": [{"file": "mobile.json",
                        "sha256": hashlib.sha256(b"{}").hexdigest()}],
        "bound_files": {}}}


def test_ios_unsupported_on_windows_and_linux(tmp_path):
    for host in ("win32", "linux"):
        out = run_payload(_payload(tmp_path), source_root=tmp_path,
                          host_platform=host)
        result = out["mobile_results"][0]
        assert result["status"] == "unsupported"
        assert "macOS + Xcode" in result["first_error"]
        assert out["raw_outcome"] == "unsupported"
        assert out["passed_count"] == 0


def test_ios_deferred_on_macos_never_fake_pass(tmp_path):
    out = run_payload(_payload(tmp_path), source_root=tmp_path,
                      host_platform="darwin")
    result = out["mobile_results"][0]
    assert result["status"] == "unsupported"
    assert "deferred" in result["first_error"]
    assert result["evidence"]["live_verified"] is False
