"""Tests for target-scoped, ephemeral API credential resolution and cleanup."""

from __future__ import annotations

from pathlib import Path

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
