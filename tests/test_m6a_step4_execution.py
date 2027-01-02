import hashlib
from pathlib import Path

from asta.mobile.models import parse_mobile_check
from asta.worker.mobile_worker import run_payload

CHECK = {
    "id": "login", "name": "Login", "platform": "android",
    "app_id": "com.example.app", "app_path": "app.apk",
    "credential_reference": "env:ASTA_PW",
    "steps": [
        {"action": "launch"},
        {"action": "input", "from_credential": True},
        {"action": "permission", "permission": "android.permission.CAMERA",
         "grant": False},
        {"action": "assert_visible", "text": "Welcome"},
        {"action": "screenshot", "name": "home"},
    ],
}


class FakeProc:
    def __init__(self):
        self.killed = False

    def poll(self):
        return 0 if self.killed else None

    def wait(self, timeout=None):
        self.killed = True
        return 0

    def terminate(self):
        self.killed = True


def make_runner(tmp_path, *, maestro_code=0, maestro_out="ok",
                boot=True, install=True):
    calls = []

    def runner(argv, *, timeout, env=None, cwd=None):
        calls.append(list(argv))
        if argv[0] == "avdmanager":
            return 0, "", ""
        if argv[:2] == ["adb", "-s"] and "getprop" in argv:
            return 0, "1\n" if boot else "0\n", ""
        if "install" in argv:
            return (0, "Success", "") if install else (1, "", "INSTALL_FAILED")
        if "logcat" in argv:
            return 0, "I app: started password=hunter2 secret-cred", ""
        if argv[0] == "maestro":
            if cwd is not None:
                (Path(cwd) / "home.png").write_bytes(b"\x89PNG fake")
            return maestro_code, maestro_out, ""
        return 0, "", ""

    return runner, calls


def payload(tmp_path, check=None):
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"fake-apk")
    spec_file = tmp_path / "mobile.json"
    spec_file.write_text("{}")
    return {"spec": {
        "adapter_id": "mobile_adapter", "tool_name": "asta-mobile-worker",
        "mobile_platform": "android", "checks": [check or CHECK],
        "spec_files": [{"file": "mobile.json",
                        "sha256": hashlib.sha256(b"{}").hexdigest()}],
        "bound_files": {"app.apk": hashlib.sha256(b"fake-apk").hexdigest()},
    }}


def run(tmp_path, **kw):
    runner, calls = make_runner(tmp_path, **kw)
    proc = FakeProc()
    out = run_payload(payload(tmp_path), credential="secret-cred",
                      source_root=tmp_path, output_root=tmp_path / "out",
                      runner=runner, popen=lambda *a, **k: proc,
                      tool_probe=lambda t: f"/usr/bin/{t}")
    return out, calls, proc


def test_android_flow_passes_with_evidence_and_cleanup(tmp_path):
    out, calls, proc = run(tmp_path)
    assert out["raw_outcome"] == "passed", out
    result = out["mobile_results"][0]
    assert result["evidence"]["cleanup_verified"] is True
    assert result["evidence"]["screenshots"]
    assert "hunter2" not in result["evidence"]["logcat_tail"]
    assert "secret-cred" not in str(out)
    assert any(c[0] == "maestro" for c in calls)
    assert any("pm" in c and "revoke" in c for c in calls)


def test_assertion_failure_is_failed_not_error(tmp_path):
    out, _, _ = run(tmp_path, maestro_code=1,
                    maestro_out="Assertion is false: Welcome not visible")
    assert out["mobile_results"][0]["status"] == "failed"
    assert out["raw_outcome"] == "failed"


def test_environment_failures_are_error_not_failed(tmp_path):
    out, _, _ = run(tmp_path, install=False)
    assert out["mobile_results"][0]["status"] == "error"
    out2, _, _ = run(tmp_path, maestro_code=1, maestro_out="adb connection refused")
    assert out2["mobile_results"][0]["status"] == "error"


def test_missing_tool_and_hash_mismatch_are_error(tmp_path):
    runner, _ = make_runner(tmp_path)
    out = run_payload(payload(tmp_path), source_root=tmp_path,
                      output_root=tmp_path / "out", runner=runner,
                      popen=lambda *a, **k: FakeProc(),
                      tool_probe=lambda t: None)
    assert out["mobile_results"][0]["status"] == "error"
    assert "asta-worker-android" in out["mobile_results"][0]["first_error"]

    p = payload(tmp_path)
    p["spec"]["bound_files"]["app.apk"] = "0" * 64
    out2 = run_payload(p, source_root=tmp_path, output_root=tmp_path / "out",
                       runner=runner, popen=lambda *a, **k: FakeProc(),
                       tool_probe=lambda t: "/usr/bin/x")
    assert out2["mobile_results"][0]["status"] == "error"
    assert "hash mismatch" in out2["mobile_results"][0]["first_error"]


def test_aab_and_api_level_unsupported(tmp_path):
    runner, _ = make_runner(tmp_path)
    for check in ({**CHECK, "app_path": "app.aab"},
                  {**CHECK, "device": {"api_level": 33}}):
        p = payload(tmp_path, check)
        out = run_payload(p, source_root=tmp_path,
                          output_root=tmp_path / "out", runner=runner,
                          popen=lambda *a, **k: FakeProc(),
                          tool_probe=lambda t: "/usr/bin/x")
        assert out["mobile_results"][0]["status"] == "unsupported"


def test_inferred_cannot_pass(tmp_path):
    runner, _ = make_runner(tmp_path)
    p = payload(tmp_path, {**CHECK, "expected_source": "inferred"})
    out = run_payload(p, source_root=tmp_path, output_root=tmp_path / "out",
                      runner=runner, popen=lambda *a, **k: FakeProc(),
                      tool_probe=lambda t: "/usr/bin/x")
    assert out["mobile_results"][0]["status"] == "inconclusive"
    assert parse_mobile_check(CHECK).platform == "android"


def test_mobile_spec_included_regardless_of_types(tmp_path):
    (tmp_path / "app.apk").write_bytes(b"fake-apk")
    from asta.capability import CapabilityRegistry
    from asta.models import (
        Project,
        ProjectConfig,
        ProjectCredentials,
        ProjectDependencies,
        ProjectProfile,
        ProjectScope,
    )
    from asta.planner import DeterministicPlanner

    project = Project(
        id="proj_m6a", name="mobile-app", source_path=str(tmp_path),
        created_at="2027-01-02T00:00:00Z", updated_at="2027-01-02T00:00:00Z",
        profile=ProjectProfile(detected_type="android", language="kotlin",
                               frameworks=[], manifests=["build.gradle"],
                               test_commands=[], confidence=0.9),
        scope=ProjectScope(types=["unit"], risk_approval="medium"),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(), dependencies=ProjectDependencies())
    manifest = {"allowed_targets": [], "authorized_risks": [],
                "api_execution": {}, "service_sidecars": [],
                "mobile": {"checks": [CHECK, {
                    "id": "ios-login", "name": "iOS login", "platform": "ios",
                    "app_id": "com.example.app",
                    "steps": [{"action": "launch"}]}],
                    "files": [{"file": "specs/mobile.json", "sha256": "a" * 64}]}}
    plan = DeterministicPlanner(CapabilityRegistry()).create_plan(
        project=project, inspection_facts=[], project_scope=project.scope,
        authorization_manifest=manifest, plan_revision=1)
    states = {c.capability_id: c for c in plan.checks
              if c.capability_id in {"android_mobile", "ios_mobile"}}
    assert states["android_mobile"].state == "included", states["android_mobile"].reason
    assert states["ios_mobile"].state == "included"
    assert states["android_mobile"].execution_spec["bound_files"]["app.apk"]
    assert states["android_mobile"].execution_spec["network_policy"]["enabled"] is False
    assert plan.provenance.mobile["checks"]
    # Editing the spec changes the plan hash (approval invalidated).
    manifest2 = {**manifest, "mobile": {**manifest["mobile"], "checks": [
        {**CHECK, "name": "Changed"}, manifest["mobile"]["checks"][1]]}}
    plan2 = DeterministicPlanner(CapabilityRegistry()).create_plan(
        project=project, inspection_facts=[], project_scope=project.scope,
        authorization_manifest=manifest2, plan_revision=1)
    assert plan2.content_hash != plan.content_hash
