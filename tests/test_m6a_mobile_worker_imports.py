"""M6a manual fix: android_mobile died at import in the Android image.

The image installs a minimal pip set (no schemathesis/requests/...),
but mobile_worker imported protocol_worker -> asta.adapters, so the
worker crashed before printing JSON and the run showed only
"Invalid API adapter output: JSONDecodeError". Simulate that
environment by blocking base-image-only packages in a subprocess.
"""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_BLOCKER = textwrap.dedent("""
    import sys
    BLOCK = {"schemathesis", "requests", "fastapi", "uvicorn",
             "websockets", "redis", "kafka", "grpc", "psycopg", "mutmut"}
    class _Blocker:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in BLOCK:
                raise ModuleNotFoundError(
                    "No module named " + repr(name.split(".")[0]))
            return None
    sys.meta_path.insert(0, _Blocker())
""")


def _run_blocked(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _BLOCKER + code],
        capture_output=True, text=True, cwd=ROOT, timeout=120)


def test_mobile_worker_imports_without_base_image_deps():
    proc = _run_blocked(
        "import asta.worker.mobile_worker as m\n"
        "print(m.main(['--input', '/workspace/outputs/api_input.json']))\n")
    # Missing input file must still produce schema-valid JSON on stdout,
    # never empty stdout hiding behind a JSONDecodeError.
    payload = json.loads(proc.stdout.strip().splitlines()[0])
    assert payload["adapter_id"] == "mobile_adapter"
    assert payload["raw_outcome"] == "error"
    assert payload["exit_code"] == 2
    assert "FileNotFoundError" in payload["failure_reason"]
    assert payload["error_count"] == 1


def test_mobile_run_payload_ios_without_base_image_deps(tmp_path):
    spec = tmp_path / "mobile.json"
    spec.write_text("{}")
    code = textwrap.dedent(f"""
        import hashlib, json
        from pathlib import Path
        from asta.worker.mobile_worker import run_payload
        payload = {{"spec": {{
            "adapter_id": "mobile_ios_adapter",
            "tool_name": "asta-mobile-ios-worker",
            "mobile_platform": "ios",
            "checks": [{{"id": "ios-main", "name": "iOS", "platform": "ios",
                         "app_id": "org.wdiodemoapp",
                         "steps": [{{"action": "launch"}}]}}],
            "spec_files": [{{"file": "mobile.json",
                             "sha256": hashlib.sha256(b"{{}}").hexdigest()}}],
            "bound_files": {{}}}}}}
        out = run_payload(payload, source_root=Path({str(tmp_path)!r}),
                          host_platform="linux")
        print(json.dumps({{"outcome": out["raw_outcome"],
                           "status": out["mobile_results"][0]["status"]}}))
    """)
    proc = _run_blocked(code)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result == {"outcome": "unsupported", "status": "unsupported"}


def test_android_dockerfile_pins_typing_extensions():
    dockerfile = (ROOT / "asta" / "worker" / "Dockerfile.android").read_text()
    assert "typing_extensions==" in dockerfile
    # Base-image-only deps must not creep into the Android image pip set.
    pip_lines = [ln for ln in dockerfile.splitlines() if "pip install" in ln]
    assert pip_lines and all("schemathesis" not in ln for ln in pip_lines)


def test_parser_surfaces_worker_stderr_on_malformed_output():
    from asta.adapters.manifest import AdapterRegistry
    from asta.planner import PlanCheck
    from asta.worker.result_parser import parse_api_adapter_output

    registry = AdapterRegistry()
    check = PlanCheck(key="android_mobile", title="Android", description="",
                      capability_id="android_mobile", test_type="system",
                      adapter_id="mobile_adapter")
    out = parse_api_adapter_output(
        adapter_registry=registry, plan_check=check, exit_code=1,
        stdout="", stderr="Traceback...\nModuleNotFoundError: No module named 'requests'",
        duration_seconds=0.1, timed_out=False, killed=False,
        cancelled=False, artifact_refs={})
    assert out["raw_outcome"] == "malformed_output"
    assert "ModuleNotFoundError" in out["failure_reason"]
    assert "requests" in out["failure_reason"]
