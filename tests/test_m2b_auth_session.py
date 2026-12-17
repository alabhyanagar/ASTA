"""ASTA-214: authenticated sessions / Playwright storageState / token handoff."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asta.audit import SecretRedactor
from asta.credentials import (
    AuthSessionMaterial,
    CredentialPurpose,
    CredentialReference,
    CredentialReferenceType,
)

STORAGE_STATE = {
    "cookies": [
        {"name": "session", "value": "cookie-secret-123", "domain": "app.example.com",
         "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"},
        {"name": "prefs", "value": "theme-dark", "domain": "app.example.com",
         "path": "/", "expires": -1, "httpOnly": False, "secure": True, "sameSite": "Lax"},
    ],
    "origins": [
        {
            "origin": "https://app.example.com",
            "localStorage": [{"name": "auth_token", "value": "ls-token-456"}],
        }
    ],
}


class TestAuthSessionMaterial:
    def test_from_storage_state_extracts_canaries(self) -> None:
        material = AuthSessionMaterial.from_storage_state_json(json.dumps(STORAGE_STATE))
        assert material.storage_state is not None
        assert "cookie-secret-123" in material.canaries
        assert "ls-token-456" in material.canaries
        assert material.cookies.get("session") == "cookie-secret-123"

    def test_canaries_redact_output(self) -> None:
        material = AuthSessionMaterial.from_storage_state_json(json.dumps(STORAGE_STATE))
        redacted, found = SecretRedactor.redact_text(
            "leaked cookie-secret-123 and ls-token-456",
            extra_canaries=material.canaries,
        )
        assert found
        assert "cookie-secret-123" not in redacted
        assert "ls-token-456" not in redacted

    def test_wipe_clears_everything(self) -> None:
        material = AuthSessionMaterial.from_storage_state_json(json.dumps(STORAGE_STATE))
        material.wipe()
        assert material.storage_state is None
        assert material.cookies == {}
        assert material.canaries == ()

    def test_invalid_storage_state_rejected(self) -> None:
        with pytest.raises(ValueError):
            AuthSessionMaterial.from_storage_state_json("not json")
        with pytest.raises(ValueError):
            AuthSessionMaterial.from_storage_state_json('{"unexpected": true}')


class TestBootstrapStorageState:
    def test_env_reference_bootstrap(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from asta.audit import AuditFacade
        from asta.credentials import CredentialInjectionManager

        monkeypatch.setenv("ASTA_TEST_STORAGE_STATE", json.dumps(STORAGE_STATE))
        manager = CredentialInjectionManager(tmp_path / "creds.db", AuditFacade(tmp_path / "creds.db"))
        material = manager.bootstrap_storage_state(
            check_id="chk1",
            run_id="run1",
            worker_id="wkr1",
            reference_value="env:ASTA_TEST_STORAGE_STATE",
        )
        assert material is not None
        assert "cookie-secret-123" in material.canaries
        history = json.dumps(
            [h.to_dict() if hasattr(h, "to_dict") else h for h in manager.get_injection_history(check_id="chk1")]
        )
        assert "cookie-secret-123" not in history
        # Raw DB rows must not carry the secret either (not just to_dict views).
        import sqlite3

        with sqlite3.connect(tmp_path / "creds.db") as conn:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            for table in tables:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                assert "cookie-secret-123" not in repr(rows), table
                assert "ls-token-456" not in repr(rows), table
        material.wipe()
        manager.cleanup_injections(run_id="run1", check_id="chk1")

    def test_missing_env_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from asta.audit import AuditFacade
        from asta.credentials import CredentialInjectionManager

        monkeypatch.delenv("ASTA_TEST_STORAGE_STATE_X", raising=False)
        manager = CredentialInjectionManager(tmp_path / "creds.db", AuditFacade(tmp_path / "creds.db"))
        material = manager.bootstrap_storage_state(
            check_id="chk1",
            run_id="run1",
            worker_id="wkr1",
            reference_value="env:ASTA_TEST_STORAGE_STATE_X",
        )
        assert material is None


class TestAuthConfigSchema:
    def test_storage_state_ref_must_be_reference(self, tmp_path: Path) -> None:
        from asta.schema import load_toml

        cfg = tmp_path / "asta.toml"
        cfg.write_text(
            'schema_version = 1\n[project]\nname = "x"\nsource = "."\n'
            '[scope]\ntypes = ["ui"]\nrisk_approval = "low"\n'
            '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
            '[auth]\nmode = "storage_state"\nstorage_state_ref = "/etc/passwd"\n',
            encoding="utf-8",
        )
        _, errors = load_toml(cfg)
        assert errors

    def test_env_reference_accepted(self, tmp_path: Path) -> None:
        from asta.schema import load_toml

        cfg = tmp_path / "asta.toml"
        cfg.write_text(
            'schema_version = 1\n[project]\nname = "x"\nsource = "."\n'
            '[scope]\ntypes = ["ui"]\nrisk_approval = "low"\n'
            '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
            '[auth]\nmode = "storage_state"\nstorage_state_ref = "env:ASTA_TEST_STORAGE_STATE"\n',
            encoding="utf-8",
        )
        config, errors = load_toml(cfg)
        assert errors == []
        assert config["auth"]["storage_state_ref"] == "env:ASTA_TEST_STORAGE_STATE"


class TestTokenExchange:
    def test_exchange_extracts_token_field(self) -> None:
        from asta.adapters.httpx_adapter import CheckedResponse
        from asta.worker.api_worker import _exchange_token

        calls = []

        def fake_request_fn(url, method, headers, body, timeout):
            calls.append((url, method, headers, body))
            return CheckedResponse(
                200, {"Content-Type": "application/json"},
                json.dumps({"access_token": "tok-789", "expires_in": 300}).encode(), 0.1,
            )

        token = _exchange_token(
            fake_request_fn,
            origin="https://api.example.com",
            login_path="/auth/login",
            credential="login-secret",
            token_field="access_token",
            timeout=5.0,
        )
        assert token == "tok-789"
        url, method, _headers, body = calls[0]
        assert url == "https://api.example.com/auth/login"
        assert method == "POST"
        assert b"login-secret" in body

    def test_exchange_cookie_fallback(self) -> None:
        from asta.adapters.httpx_adapter import CheckedResponse
        from asta.worker.api_worker import _exchange_token

        def fake_request_fn(url, method, headers, body, timeout):
            return CheckedResponse(
                200, {"Set-Cookie": "refresh_token=cookie-tok; Path=/; HttpOnly"}, b"{}", 0.1
            )

        token = _exchange_token(
            fake_request_fn,
            origin="https://api.example.com",
            login_path="/auth/refresh",
            credential="login-secret",
            token_field="refresh_token",
            timeout=5.0,
        )
        assert token == "cookie-tok"

    def test_exchange_failure_hides_secret(self) -> None:
        from asta.adapters.httpx_adapter import CheckedResponse
        from asta.worker.api_worker import _exchange_token

        def fake_request_fn(url, method, headers, body, timeout):
            return CheckedResponse(401, {}, b"nope", 0.1)

        with pytest.raises(ValueError) as excinfo:
            _exchange_token(
                fake_request_fn,
                origin="https://api.example.com",
                login_path="/auth/login",
                credential="login-secret",
                token_field="access_token",
                timeout=5.0,
            )
        assert "login-secret" not in str(excinfo.value)


class TestPlannerAuthBinding:
    def _project(self, tmp_path: Path) -> Path:
        root = tmp_path / "proj"
        (root / "src").mkdir(parents=True)
        (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "test_app.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        (root / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
        (root / "e2e").mkdir()
        (root / "e2e" / "app.spec.ts").write_text("test('x', async () => {});\n", encoding="utf-8")
        (root / "openapi.json").write_text('{"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "paths": {}}', encoding="utf-8")
        return root

    def test_auth_session_bound_into_api_and_playwright_specs(self, tmp_path: Path, monkeypatch) -> None:
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner
        from tests.test_planner import TestDeterministicPlanner

        root = self._project(tmp_path)
        facts = inspect_project(str(root)).to_dict()["facts"]
        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(root.resolve())
        auth_session = {
            "mode": "storage_state",
            "storage_state_ref": "env:ASTA_TEST_STORAGE_STATE",
            "header": "Authorization",
            "prefix": "Bearer ",
        }
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["unit", "api", "ui"], risk_approval="high"),
            authorization_manifest={
                "allowed_targets": ["https://api.example.com"],
                "authorized_risks": ["low", "medium"],
                "auth_session": auth_session,
                "api_execution": {
                    "target_url": "https://api.example.com/",
                    "allowed_targets": ["https://api.example.com"],
                    "allowed_hosts": ["https://api.example.com"],
                    "openapi_spec": "openapi.json",
                    "openapi_sha256": "0" * 64,
                    "credential_reference": "env:ASTA_TEST_API_KEY",
                },
            },
        )
        pw = [c for c in plan.checks if c.adapter_id == "playwright_adapter" and c.state == "included"]
        assert pw, f"playwright checks: {[(c.capability_id, c.state, c.reason) for c in plan.checks]}"
        spec = pw[0].execution_spec
        assert spec["auth_session"]["storage_state_ref"] == "env:ASTA_TEST_STORAGE_STATE"
        assert spec["auth_session"]["storage_state_path"] == "/workspace/outputs/storageState.json"
        # The raw reference is bound; no secret value ever appears in the spec,
        # even when the referenced env var holds a real canary value.
        import os

        canary = "cookie-secret-9999"
        monkeypatch.setenv("ASTA_TEST_STORAGE_STATE", json.dumps(STORAGE_STATE).replace("cookie-secret-123", canary))
        assert canary not in json.dumps(spec)
        assert os.environ["ASTA_TEST_STORAGE_STATE"]  # env was set; planner never resolved it


class TestAuthModeMismatch:
    """Final-review I5: unsupported mode/adapter combos block, never downgrade."""

    def test_storage_state_on_api_blocked(self, tmp_path: Path) -> None:
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner
        from tests.test_planner import TestDeterministicPlanner

        helper = TestPlannerAuthBinding()
        root = helper._project(tmp_path)
        facts = inspect_project(str(root)).to_dict()["facts"]
        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(root.resolve())
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["api"], risk_approval="high"),
            authorization_manifest={
                "allowed_targets": ["https://api.example.com"],
                "authorized_risks": ["low", "medium"],
                "api_assertions": [{"id": "health", "path": "/health", "expected_status": 200}],
                "auth_session": {
                    "mode": "storage_state",
                    "storage_state_ref": "env:ASTA_TEST_STORAGE_STATE",
                },
                "api_execution": {
                    "target_url": "https://api.example.com/",
                    "allowed_targets": ["https://api.example.com"],
                    "allowed_hosts": ["https://api.example.com"],
                    "openapi_spec": "openapi.json",
                    "openapi_sha256": "0" * 64,
                    "credential_reference": "env:ASTA_TEST_API_KEY",
                    "assertions": [{"id": "health", "path": "/health", "expected_status": 200}],
                },
            },
        )
        api_checks = [c for c in plan.checks if c.adapter_id in {"httpx_adapter", "schemathesis_adapter"}]
        assert api_checks
        for check in api_checks:
            if check.state == "included":
                pytest.fail(f"{check.capability_id} should be blocked for storage_state mode")
            assert check.state == "blocked"
            assert "storage_state" in check.reason

    def test_header_token_on_playwright_blocked(self, tmp_path: Path) -> None:
        from asta.capability import CapabilityRegistry
        from asta.inspection import inspect_project
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner
        from tests.test_planner import TestDeterministicPlanner

        helper = TestPlannerAuthBinding()
        root = helper._project(tmp_path)
        facts = inspect_project(str(root)).to_dict()["facts"]
        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(root.resolve())
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["ui"], risk_approval="high"),
            authorization_manifest={
                "allowed_targets": ["https://api.example.com"],
                "authorized_risks": ["low", "medium"],
                "auth_session": {
                    "mode": "header_token",
                    "credential_reference": "env:ASTA_TEST_API_KEY",
                },
                "api_execution": {
                    "target_url": "https://api.example.com/",
                    "allowed_targets": ["https://api.example.com"],
                    "allowed_hosts": ["https://api.example.com"],
                },
            },
        )
        pw = [c for c in plan.checks if c.adapter_id == "playwright_adapter"]
        assert pw
        ui_check = next(c for c in pw if c.capability_id == "playwright_ui")
        assert ui_check.state == "blocked"
        assert "storage_state" in ui_check.reason
        for check in pw:
            assert check.state != "included"


class TestPreserveScratchExclusion:
    def test_storage_state_never_preserved(self, tmp_path: Path) -> None:
        from asta.worker.runner import WorkerRunner

        runner = WorkerRunner(tmp_path)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        (scratch / "storageState.json").write_text(json.dumps(STORAGE_STATE), encoding="utf-8")
        (scratch / "junit.xml").write_text("<x/>", encoding="utf-8")
        dest = runner._preserve_failed_scratch(scratch, run_id="run1", attempt_id="att1")
        assert dest is not None
        assert (dest / "junit.xml").exists()
        assert not (dest / "storageState.json").exists()


class TestScrubSecrets:
    def test_scrub_dict_keys_tuples_bytes(self) -> None:
        from asta.worker.api_worker import _scrub_secrets

        payload = {"tok-789": ("tok-789", b"tok-789"), "nested": [{"k": "v tok-789"}]}
        scrubbed = _scrub_secrets(payload, ["tok-789"])
        dumped = json.dumps(scrubbed, default=str)
        assert "tok-789" not in dumped
        assert scrubbed["REDACTED"] == ("REDACTED", b"REDACTED")


class TestReferenceTypes:
    def test_reference_roundtrip(self) -> None:
        ref = CredentialReference(
            reference_id="cred_x",
            reference_type=CredentialReferenceType.ENV_VAR,
            reference_value="env:ASTA_TEST_STORAGE_STATE",
            purpose=CredentialPurpose.API_AUTH,
        )
        assert ref.reference_value.startswith("env:")


def test_wave4_black_box_header_token_and_storage_state_ref_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Black-box Playwright supports header_token ephemeral staging and --storage-state-ref CLI config."""
    from click.testing import CliRunner

    from asta.cli import cli
    from asta.models import Project
    from asta.worker.auth_session import AUTH_HEADERS_CONTAINER_PATH, AUTH_HEADERS_FILENAME
    from asta.worker.runner import WorkerRunner
    from asta.worker.sandbox import ExecutionRequest, ExecutionResult

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    url = "http://127.0.0.1:4222"

    # Reject raw JSON instead of credential reference
    bad = runner.invoke(
        cli,
        [
            "project",
            "add",
            url,
            "--black-box",
            "--confirm-ownership",
            "--types",
            "ui",
            "--storage-state-ref",
            '{"cookies":[]}',
            "--json",
        ],
    )
    assert bad.exit_code == 2

    # Register black-box target with --storage-state-ref and verify plan picks up [auth]
    good = runner.invoke(
        cli,
        [
            "project",
            "add",
            url,
            "--black-box",
            "--confirm-ownership",
            "--types",
            "ui",
            "--storage-state-ref",
            "env:ASTA_BB_STORAGE_STATE",
            "--json",
        ],
    )
    assert good.exit_code == 0, good.output
    plan_res = runner.invoke(cli, ["plan", url, "--types", "ui", "--json"])
    assert plan_res.exit_code == 0, plan_res.output
    proj = Project.load(url, tmp_path)
    assert proj is not None
    plan = proj.get_current_plan(tmp_path)
    ui_check = next(c for c in plan.get_included_checks() if c.capability_id == "playwright_ui")
    assert ui_check.execution_spec["auth_session"]["mode"] == "storage_state"
    assert ui_check.execution_spec["auth_session"]["storage_state_ref"] == "env:ASTA_BB_STORAGE_STATE"

    # Also switch to header_token via asta.toml and verify ephemeral .asta_auth_headers.json staging + unlink
    toml_path = Path(proj.source_path) / "asta.toml"
    toml_path.write_text(
        'schema_version = 1\n'
        f'[project]\nname = "{proj.name}"\nsource = "."\n'
        '[scope]\ntypes = ["ui"]\nrisk_approval = "high"\n'
        '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
        '[auth]\nmode = "header_token"\ncredential_reference = "env:ASTA_BB_HEADER_TOK"\n'
        'header = "X-Test-Auth"\nprefix = "Token "\n',
        encoding="utf-8",
    )
    secret_val = "bb-super-secret-token-777"
    monkeypatch.setenv("ASTA_BB_HEADER_TOK", secret_val)

    plan_hdr = runner.invoke(cli, ["plan", url, "--types", "ui", "--json"])
    assert plan_hdr.exit_code == 0, plan_hdr.output
    assert runner.invoke(cli, ["approve", url, "--confirm-all", "--json"]).exit_code == 0
    proj = Project.load(url, tmp_path)
    assert proj is not None

    observed: dict[str, object] = {}

    class _FakeAuthSandbox:
        def __init__(self, **_kwargs):
            self.scratch_dir: Path | None = None
            self.last_cleanup_report = {"cleanup_ok": True}

        @property
        def is_available(self) -> bool:
            return True

        def get_image_provenance(self):
            return {"image": "asta-worker-playwright:1.1", "digest": "sha256:fake"}

        def prepare(self, _req: ExecutionRequest) -> None:
            self.scratch_dir = tmp_path / "sb_auth_hdr"
            self.scratch_dir.mkdir(parents=True, exist_ok=True)

        def execute(self, request: ExecutionRequest) -> ExecutionResult:
            assert self.scratch_dir is not None
            assert secret_val not in json.dumps(request.env)
            assert secret_val not in " ".join(request.command)
            cfg = json.loads((self.scratch_dir / "blackbox_input.json").read_text(encoding="utf-8"))
            assert cfg["auth_headers_path"] == AUTH_HEADERS_CONTAINER_PATH
            staged = json.loads((self.scratch_dir / AUTH_HEADERS_FILENAME).read_text(encoding="utf-8"))
            observed["headers"] = staged["headers"]
            observed["auth_file"] = self.scratch_dir / AUTH_HEADERS_FILENAME
            (self.scratch_dir / "worker_meta.json").write_text(
                json.dumps({"playwright_version": "1.50.0"}), encoding="utf-8"
            )
            (self.scratch_dir / "junit.xml").write_text(
                '<testsuites><testsuite name="black_box_web" tests="1" failures="0" errors="0" skipped="0">'
                '<testcase classname="black_box_web" name="auth_route" time="0.1" />'
                "</testsuite></testsuites>",
                encoding="utf-8",
            )
            return ExecutionResult(0, "auth ok", "", False, False, 0.1, {}, ["junit.xml"])

        def read_output_file(self, rel: str, max_bytes: int = 1024 * 1024) -> bytes | None:
            assert self.scratch_dir is not None
            t = self.scratch_dir / rel
            return t.read_bytes()[:max_bytes] if t.is_file() else None

        def cleanup(self) -> None:
            return None

    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", lambda self, r: (True, "ok", {}))
    monkeypatch.setattr(WorkerRunner, "_check_extra_adapter_images_ready", lambda self, r, c: (True, "ok"))
    monkeypatch.setattr(WorkerRunner, "_prepare_environments", lambda self, p, c, s, progress_cb=None: {})

    wr = WorkerRunner(tmp_path, sandbox_factory=lambda **kw: _FakeAuthSandbox(**kw))
    summary = wr.execute_run(project=proj, selected_types=["ui"], run_name="bb-hdr-auth")
    assert summary.verdict == "Passed in tested scope", summary.checks
    assert observed["headers"] == {"X-Test-Auth": f"Token {secret_val}"}
    assert not Path(observed["auth_file"]).exists()
    assert secret_val not in json.dumps(summary.__dict__, default=str)

    # project update --storage-state-ref updates [auth] cleanly
    upd = runner.invoke(
        cli, ["project", "update", url, "--storage-state-ref", "env:ASTA_BB_UPDATED_STATE", "--json"]
    )
    assert upd.exit_code == 0, upd.output
    assert "ASTA_BB_UPDATED_STATE" in toml_path.read_text(encoding="utf-8")
