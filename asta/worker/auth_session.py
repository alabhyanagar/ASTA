"""Credential, ephemeral auth-session, and secret-canary helpers for WorkerRunner.

This module must never import or invoke any AI/LLM module.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity, SecretRedactor
from asta.credentials import (
    CredentialInjectionManager,
    CredentialPurpose,
    CredentialReference,
    CredentialReferenceType,
)
from asta.evaluator import AttemptEvaluation, AttemptStatus, DeterministicEvaluator
from asta.persistence import PersistenceManager
from asta.state_machine import RunStateMachine

STORAGE_STATE_FILENAME = "storageState.json"
STORAGE_STATE_CONTAINER_PATH = "/workspace/outputs/storageState.json"
AUTH_HEADERS_FILENAME = ".asta_auth_headers.json"
AUTH_HEADERS_CONTAINER_PATH = "/workspace/outputs/.asta_auth_headers.json"


def redact_api_worker_stdout(
    stdout: str, extra_canaries: tuple[str, ...] | list[str] = ()
) -> tuple[str, bool]:
    """Redact API worker JSON structurally so secret removal cannot corrupt JSON syntax."""
    redacted, findings = SecretRedactor.redact_json_text(stdout, extra_canaries=extra_canaries)
    return redacted, bool(findings)


def is_ephemeral_auth_file(path: Path) -> bool:
    """Ephemeral auth material must never be preserved or collected as evidence."""
    return path.name.lower() in {
        STORAGE_STATE_FILENAME.lower(),
        AUTH_HEADERS_FILENAME.lower(),
    }


def build_playwright_auth_headers_payload(
    auth_session: dict[str, Any], credential: str
) -> dict[str, Any]:
    """Build the ephemeral .asta_auth_headers.json payload for black_box_web_worker."""
    mode = str(auth_session.get("mode") or "")
    header = str(auth_session.get("header") or "Authorization")
    prefix = str(auth_session["prefix"]) if auth_session.get("prefix") is not None else "Bearer "
    if mode == "header_token":
        return {"mode": "header_token", "headers": {header: f"{prefix}{credential}"}}
    if mode == "token_exchange":
        return {
            "mode": "token_exchange",
            "header": header,
            "prefix": prefix,
            "login_path": str(auth_session.get("login_path") or "/auth/login"),
            "token_field": str(auth_session.get("token_field") or "access_token"),
            "credential": credential,
        }
    raise ValueError(f"Unsupported Playwright header auth mode: {mode!r}")


def write_private_file(path: Path, content: str) -> None:
    """Write a secret-bearing scratch file private (0o600), never via symlink."""
    # Remove any pre-existing entry (incl. symlink) so O_EXCL creation
    # cannot follow a planted link or inherit loose permissions.
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        data = content.encode("utf-8")
        while data:
            written = os.write(fd, data)
            data = data[written:]
    finally:
        os.close(fd)


def canary_variants(canary: str) -> list[bytes]:
    """Return raw, base64, hex, and UTF-16 byte encodings of a session canary."""
    raw = canary.encode("utf-8", errors="ignore")
    if not raw:
        return []
    return [
        raw,
        base64.b64encode(raw),
        base64.urlsafe_b64encode(raw),
        raw.hex().encode("ascii"),
        raw.hex().upper().encode("ascii"),
        canary.encode("utf-16-le", errors="ignore"),
    ]


def contains_any_canary(content: bytes, canaries: tuple[str, ...] | list[str]) -> bool:
    """Byte-level canary scan for binary evidence (traces/screenshots/video).

    Binary media cannot be text-redacted without corruption; when a known
    session secret appears in the bytes the file is quarantined instead of
    persisted. Playwright traces are DEFLATED zips whose entries are also
    decompressed and scanned.
    """
    if not canaries:
        return False
    haystacks: list[bytes] = [content]
    try:
        import io
        import zipfile

        if zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                total = 0
                for info in archive.infolist():
                    if info.file_size > 32 * 1024 * 1024:
                        continue
                    total += info.file_size
                    if total > 64 * 1024 * 1024:
                        break
                    try:
                        haystacks.append(archive.read(info))
                    except (OSError, RuntimeError, zipfile.BadZipFile):
                        continue
    except (OSError, zipfile.BadZipFile):
        pass
    for canary in canaries:
        if not canary:
            continue
        for variant in canary_variants(canary):
            if any(variant in haystack for haystack in haystacks):
                return True
    return False


def resolve_api_credential(
    credential_manager: CredentialInjectionManager,
    *,
    run_id: str,
    check_id: str,
    worker_id: str,
    execution_spec: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Resolve one configured API credential for one approved check and target."""
    auth_session = execution_spec.get("auth_session") or {}
    reference_value = auth_session.get("credential_reference") or execution_spec.get(
        "credential_reference"
    )
    if not reference_value:
        return None, None
    if reference_value.startswith("os-keyring:"):
        reference_type = CredentialReferenceType.OS_KEYRING
    elif reference_value.startswith("env:"):
        reference_type = CredentialReferenceType.ENV_VAR
    else:
        return None, "Configured API credential reference is unsupported; check blocked."

    reference = CredentialReference(
        reference_id="cred_" + hashlib.sha256(reference_value.encode("utf-8")).hexdigest()[:16],
        reference_type=reference_type,
        reference_value=reference_value,
        purpose=CredentialPurpose.API_AUTH,
        allowed_targets=list(
            execution_spec.get("network_policy", {}).get("allowed_targets", [])
        ),
    )
    injections = credential_manager.inject_credentials_for_check(
        check_id=check_id,
        run_id=run_id,
        references=[reference],
        worker_id=worker_id,
        target=execution_spec.get("target_url"),
    )
    if not injections:
        return None, (
            "Configured API credential is unavailable or not authorized for this target; "
            "check blocked before worker execution."
        )
    return injections[0].secret_value, None


def resolve_storage_state_material(
    credential_manager: CredentialInjectionManager,
    *,
    run_id: str,
    check_id: str,
    worker_id: str,
    execution_spec: dict[str, Any],
) -> tuple[Any, str | None]:
    """Bootstrap ephemeral Playwright storageState material (ASTA-214)."""
    auth_session = execution_spec.get("auth_session") or {}
    if auth_session.get("mode") != "storage_state":
        return None, None
    reference_value = auth_session.get("storage_state_ref") or auth_session.get(
        "credential_reference"
    )
    if not reference_value:
        return None, "storage_state auth mode requires a credential reference; check blocked."
    if not str(reference_value).startswith(("env:", "os-keyring:")):
        return None, "storage_state credential reference is unsupported; check blocked."
    material = credential_manager.bootstrap_storage_state(
        check_id=check_id,
        run_id=run_id,
        worker_id=worker_id,
        reference_value=str(reference_value),
        target=execution_spec.get("target_url") or execution_spec.get("target"),
    )
    if material is None:
        return None, (
            "Playwright storageState credential is unavailable or not authorized "
            "for this target; check blocked before worker execution."
        )
    return material, None


def record_blocked_credential_attempt(
    *,
    state_machine: RunStateMachine,
    persistence: PersistenceManager,
    audit: AuditFacade,
    evaluator: DeterministicEvaluator,
    run_id: str,
    worker_id: str,
    check_id: str,
    attempt_num: int,
    execution_spec: dict[str, Any],
    reason: str,
) -> tuple[AttemptEvaluation, dict[str, Any]]:
    """Persist a blocked result and non-secret evidence without starting a container."""
    attempt_id = f"att_{uuid.uuid4().hex[:14]}"
    state_machine.engine.create_attempt(attempt_id, check_id, attempt_num, worker_id)
    evidence = json.dumps(
        {"status": "Blocked", "reason": reason, "worker_started": False},
        sort_keys=True,
    ).encode("utf-8")
    artifact = persistence.artifact_manager.store_artifact(
        attempt_id, "credential_blocked", evidence, redaction_state="checked_clean"
    )
    audit.artifact_created(
        artifact["artifact_id"],
        attempt_id,
        "credential_blocked",
        artifact["content_hash"],
        artifact["size_bytes"],
    )
    audit.logger.log_event(
        event_type=AuditEventType.ATTEMPT_COMPLETED,
        severity=AuditSeverity.WARNING,
        actor_type=AuditActorType.SYSTEM,
        actor_id=worker_id,
        actor_source="credential_manager",
        entity_type="attempt",
        entity_id=attempt_id,
        action="blocked_before_worker_start",
        reason=reason,
        outcome="blocked",
        metadata={"run_id": run_id, "check_id": check_id},
    )
    evaluation = evaluator.evaluate_attempt(
        adapter_output=None,
        expectation_source=execution_spec.get("expectation_source"),
        blocked_reason=reason,
        evidence_persisted=True,
        evidence_integrity_ok=persistence.artifact_manager.verify_artifact_integrity(
            artifact["artifact_id"]
        ),
    )
    state_machine.engine.complete_attempt(
        attempt_id=attempt_id,
        state=AttemptStatus.BLOCKED.value,
        exit_code=2,
        stdout="",
        stderr=reason,
        duration_seconds=0,
        evidence_hash=artifact["content_hash"],
        error_message=reason,
    )
    return evaluation, {
        "attempt_id": attempt_id,
        "attempt_number": attempt_num,
        "status": AttemptStatus.BLOCKED.value,
        "reason": reason,
        "exit_code": 2,
        "duration_seconds": 0,
        "cancelled": False,
        "timed_out": False,
        "worker_started": False,
        "artifacts": {"credential_blocked": artifact},
    }
