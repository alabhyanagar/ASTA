"""Tests for target-scoped, ephemeral API credential resolution and cleanup."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from asta.audit import AuditEventType, AuditFacade
from asta.credentials import (
    CredentialInjectionManager,
    CredentialPurpose,
    CredentialReference,
    CredentialReferenceType,
    CredentialResolver,
)
from asta.persistence import PersistenceManager


def _reference(value: str, *, reference_type: CredentialReferenceType) -> CredentialReference:
    return CredentialReference(
        reference_id="cred_test_api",
        reference_type=reference_type,
        reference_value=value,
        purpose=CredentialPurpose.API_AUTH,
        allowed_targets=["https://api.example.test"],
    )


def test_env_reference_is_resolved_only_when_explicitly_named(monkeypatch) -> None:
    secret = "ASTA_TEST_CREDENTIAL_do_not_persist"
    monkeypatch.setenv("ASTA_TEST_API_TOKEN", secret)
    resolver = CredentialResolver()

    assert resolver.resolve(
        _reference("env:ASTA_TEST_API_TOKEN", reference_type=CredentialReferenceType.ENV_VAR)
    ) == secret
    assert resolver.resolve(
        _reference("env:NOT_CONFIGURED", reference_type=CredentialReferenceType.ENV_VAR)
    ) is None


def test_keyring_backend_is_pluggable_without_loading_host_keyring(tmp_path: Path) -> None:
    secret = "ASTA_TEST_KEYRING_SECRET"
    pm = PersistenceManager(tmp_path)
    audit = AuditFacade(pm.db_path)
    backend = {("asta-api", "smoke"): secret}
    manager = CredentialInjectionManager(pm.db_path, audit, keyring_backend=backend)
    reference = _reference(
        "os-keyring:asta-api:smoke", reference_type=CredentialReferenceType.OS_KEYRING
    )

    injected = manager.inject_credentials_for_check(
        "check_api", "run_api", [reference], "worker_api", target="https://api.example.test/v1"
    )

    assert len(injected) == 1
    assert manager.get_injected_environment("check_api")[injected[0].environment_variable] == secret
    assert secret not in Path(pm.db_path).read_bytes().decode("utf-8", errors="ignore")
    assert manager.get_injection_history(run_id="run_api")[0].secret_value == ""

    manager.cleanup_injections(run_id="run_api", check_id="check_api")
    assert manager.get_injected_environment("check_api") == {}
    assert injected[0].secret_value == ""


def test_missing_or_wrong_target_credentials_are_denied_and_audited(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    audit = AuditFacade(pm.db_path)
    manager = CredentialInjectionManager(
        pm.db_path, audit, keyring_backend={("asta-api", "smoke"): "available-secret"}
    )
    reference = _reference(
        "os-keyring:asta-api:smoke", reference_type=CredentialReferenceType.OS_KEYRING
    )

    assert manager.inject_credentials_for_check(
        "check_api", "run_api", [reference], "worker_api", target="https://evil.example.test"
    ) == []
    missing = _reference(
        "os-keyring:asta-api:missing", reference_type=CredentialReferenceType.OS_KEYRING
    )
    assert manager.inject_credentials_for_check(
        "check_api", "run_api", [missing], "worker_api", target="https://api.example.test"
    ) == []

    denied = audit.logger.query_events(event_type=AuditEventType.CREDENTIAL_ACCESS_DENIED)
    assert len(denied) == 2
    assert all("available-secret" not in str(event) for event in denied)


def test_env_reference_rejects_malformed_variable_names(monkeypatch) -> None:
    monkeypatch.setenv("BAD-NAME", "should-not-be-read")
    reference = _reference("env:BAD-NAME", reference_type=CredentialReferenceType.ENV_VAR)
    assert CredentialResolver().resolve(reference) is None


def test_real_keyring_package_integration_uses_isolated_backend(tmp_path: Path) -> None:
    """Exercise the real `keyring` package with a temporary in-memory backend (never host keyring)."""
    import keyring
    from keyring.backend import KeyringBackend

    class _IsolatedMemoryKeyring(KeyringBackend):
        priority = 10

        def __init__(self) -> None:
            self._store: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, username: str) -> str | None:
            return self._store.get((service, username))

        def set_password(self, service: str, username: str, password: str) -> None:
            self._store[(service, username)] = password

        def delete_password(self, service: str, username: str) -> None:
            self._store.pop((service, username), None)

    dummy_secret = "ASTA_DUMMY_KEYRING_INTEGRATION_SECRET"
    isolated_keyring = _IsolatedMemoryKeyring()
    isolated_keyring.set_password("asta-test-service", "dummy-account", dummy_secret)

    original_keyring = keyring.get_keyring()
    keyring.set_keyring(isolated_keyring)
    try:
        assert keyring.get_keyring() is isolated_keyring

        resolver = CredentialResolver()  # keyring_backend=None -> invokes `import keyring`
        resolved = resolver.resolve(
            _reference(
                "os-keyring:asta-test-service:dummy-account",
                reference_type=CredentialReferenceType.OS_KEYRING,
            )
        )
        assert resolved == dummy_secret

        pm = PersistenceManager(tmp_path)
        audit = AuditFacade(pm.db_path)
        manager = CredentialInjectionManager(pm.db_path, audit)
        ref = _reference(
            "os-keyring:asta-test-service:dummy-account",
            reference_type=CredentialReferenceType.OS_KEYRING,
        )
        injected = manager.inject_credentials_for_check(
            "check_keyring_pkg",
            "run_keyring_pkg",
            [ref],
            "worker_keyring_pkg",
            target="https://api.example.test/health",
        )
        assert len(injected) == 1
        assert manager.get_injected_environment("check_keyring_pkg")[injected[0].environment_variable] == dummy_secret
        assert dummy_secret not in Path(pm.db_path).read_bytes().decode("utf-8", errors="ignore")

        manager.cleanup_injections(run_id="run_keyring_pkg", check_id="check_keyring_pkg")
        assert manager.get_injected_environment("check_keyring_pkg") == {}
        assert injected[0].secret_value == ""

        # Missing entry returns no secret and records an audited denial
        missing_ref = _reference(
            "os-keyring:asta-test-service:nonexistent",
            reference_type=CredentialReferenceType.OS_KEYRING,
        )
        assert (
            manager.inject_credentials_for_check(
                "check_missing",
                "run_keyring_pkg",
                [missing_ref],
                "worker_keyring_pkg",
                target="https://api.example.test/health",
            )
            == []
        )
    finally:
        keyring.set_keyring(original_keyring)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Locker test")
def test_live_windows_credential_manager_os_keyring_roundtrip() -> None:
    """Verify real Windows Credential Locker store/resolve/cleanup round-trip when unlocked."""
    import keyring
    from keyring.errors import KeyringError, NoKeyringError

    backend = keyring.get_keyring()
    if "null" in type(backend).__name__.lower() or "fail" in type(backend).__name__.lower():
        pytest.skip(f"No live Windows keyring backend active ({type(backend).__name__})")

    service_name = f"asta-m2apre-{uuid.uuid4().hex[:8]}"
    account_name = "smoke"
    secret = f"ASTA_WINVAULT_{uuid.uuid4().hex}"
    ref = _reference(
        f"os-keyring:{service_name}:{account_name}",
        reference_type=CredentialReferenceType.OS_KEYRING,
    )

    try:
        keyring.set_password(service_name, account_name, secret)
    except (NoKeyringError, KeyringError, OSError) as exc:
        pytest.skip(f"Live Windows Credential Locker unavailable in this session: {exc}")
    except Exception as exc:
        if "Access is denied" in str(exc) or "pywintypes" in type(exc).__module__:
            pytest.skip(f"Live Windows Credential Locker unavailable in this session: {exc}")
        raise

    try:
        assert CredentialResolver().resolve(ref) == secret
    finally:
        try:
            keyring.delete_password(service_name, account_name)
        except Exception:
            pass
