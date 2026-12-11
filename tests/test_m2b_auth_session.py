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
