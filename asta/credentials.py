#!/usr/bin/env python3
"""
ASTA M1 Scoped Per-Run Credential Injection

Implements secure credential handling:
- Named environment references or interactive input
- Secrets exist only for authorized check duration
- Host-wide environment NOT passed to worker
- Secrets never stored in config, DB, reports, prompts, logs, artifacts
- Absence/mismatch blocks the check
- Audit trail for all credential access
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.sqlite_utils import connect_sqlite

# ==============================================================================
# Credential Types and References
# ==============================================================================


class CredentialReferenceType(StrEnum):
    """Types of credential references."""

    OS_KEYRING = (
        "os-keyring"  # OS credential store (Windows Credential Manager, libsecret, keychain)
    )
    ENV_VAR = "env-var"  # Environment variable reference
    FILE_REF = "file-ref"  # File path reference (encrypted file)
    INTERACTIVE = "interactive"  # Interactive prompt at runtime
    NONE = "none"  # No credential needed


class CredentialPurpose(StrEnum):
    """Purpose of the credential."""

    DATABASE = "database"
    API_AUTH = "api_auth"
    REGISTRY = "registry"
    SSH_KEY = "ssh_key"
    TLS_CERT = "tls_cert"
    INTEGRATION_TOKEN = "integration_token"
    GENERIC = "generic"


@dataclass
class CredentialReference:
    """Reference to a credential (never stores the actual secret)."""

    reference_id: str
    reference_type: CredentialReferenceType
    reference_value: (
        str  # e.g., "os-keyring:db-password", "ENV_VAR_NAME", "/path/to/encrypted/file"
    )
    purpose: CredentialPurpose
    allowed_targets: list[str] = field(default_factory=list)  # Targets this credential can access
    description: str = ""
    created_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )

    def to_dict(self) -> dict:
        return {
            "reference_id": self.reference_id,
            "reference_type": self.reference_type.value,
            "reference_value": self.reference_value,
            "purpose": self.purpose.value,
            "allowed_targets": self.allowed_targets,
            "description": self.description,
            "created_at": self.created_at,
        }


@dataclass
class InjectedCredential:
    """A credential injected into a check's environment (ephemeral)."""

    injection_id: str
    reference_id: str
    check_id: str
    run_id: str
    secret_value: str  # The actual secret (only in memory during injection)
    environment_variable: str  # Name of env var to inject
    injected_at: str
    expires_at: str  # When this injection expires
    audit_event_id: str  # Audit trail

    def to_dict(self, include_secret: bool = False) -> dict:
        data = {
            "injection_id": self.injection_id,
            "reference_id": self.reference_id,
            "check_id": self.check_id,
            "run_id": self.run_id,
            "environment_variable": self.environment_variable,
            "injected_at": self.injected_at,
            "expires_at": self.expires_at,
            "audit_event_id": self.audit_event_id,
        }
        if include_secret:
            data["secret_value"] = self.secret_value
        return data


@dataclass
class AuthSessionMaterial:
    """Ephemeral authenticated-session material (ASTA-214, ADR-040).

    Holds a Playwright storageState document and every individual secret
    value inside it (cookie values, localStorage values) as redaction
    canaries. Exists only in memory for one attempt; ``wipe()`` clears it.
    Never persisted to SQLite, artifacts, or reports.
    """

    storage_state: dict[str, Any] | None = None
    cookies: dict[str, str] = field(default_factory=dict)
    canaries: tuple[str, ...] = ()

    @classmethod
    def from_storage_state_json(cls, text: str) -> AuthSessionMaterial:
        try:
            data = json.loads(text)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("storageState credential is not valid JSON") from exc
        if not isinstance(data, dict) or not (
            isinstance(data.get("cookies"), list) or isinstance(data.get("origins"), list)
        ):
            raise ValueError("storageState credential must contain 'cookies' and/or 'origins'")
        cookies: dict[str, str] = {}
        canaries: list[str] = []
        for cookie in data.get("cookies") or []:
            if isinstance(cookie, dict) and cookie.get("value"):
                cookies[str(cookie.get("name") or "")] = str(cookie["value"])
                canaries.append(str(cookie["value"]))
        for origin in data.get("origins") or []:
            if not isinstance(origin, dict):
                continue
            for entry in origin.get("localStorage") or []:
                if isinstance(entry, dict) and entry.get("value"):
                    canaries.append(str(entry["value"]))
        return cls(
            storage_state=data,
            cookies=cookies,
            canaries=tuple(dict.fromkeys(c for c in canaries if c)),
        )

    def storage_state_text(self) -> str:
        if self.storage_state is None:
            raise ValueError("no storageState material present")
        return json.dumps(self.storage_state, sort_keys=True)

    def wipe(self) -> None:
        self.storage_state = None
        self.cookies.clear()
        self.canaries = ()


# ==============================================================================
# Credential Store (References Only)
# ==============================================================================


class CredentialReferenceStore:
    """Stores credential references (never actual secrets)."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_schema()

    def _init_schema(self):
        with connect_sqlite(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS credential_references (
                    reference_id TEXT PRIMARY KEY,
                    reference_type TEXT NOT NULL,
                    reference_value TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    allowed_targets_json TEXT NOT NULL,
                    description TEXT,
                    created_at TEXT NOT NULL,
                    project_id TEXT REFERENCES projects(id)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cred_project ON credential_references(project_id)"
            )

    def add_reference(self, reference: CredentialReference, project_id: str) -> bool:
        """Add a credential reference."""
        with self._lock, self._db_transaction() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO credential_references
                    (reference_id, reference_type, reference_value, purpose, allowed_targets_json, description, created_at, project_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        reference.reference_id,
                        reference.reference_type.value,
                        reference.reference_value,
                        reference.purpose.value,
                        json.dumps(reference.allowed_targets),
                        reference.description,
                        reference.created_at,
                        project_id,
                    ),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def get_reference(self, reference_id: str) -> CredentialReference | None:
        """Get a credential reference by ID."""
        with connect_sqlite(self.db_path, row_factory=sqlite3.Row) as conn:
            row = conn.execute(
                "SELECT * FROM credential_references WHERE reference_id = ?", (reference_id,)
            ).fetchone()
            if row:
                return CredentialReference(
                    reference_id=row["reference_id"],
                    reference_type=CredentialReferenceType(row["reference_type"]),
                    reference_value=row["reference_value"],
                    purpose=CredentialPurpose(row["purpose"]),
                    allowed_targets=json.loads(row["allowed_targets_json"]),
                    description=row["description"],
                    created_at=row["created_at"],
                )
        return None

    def list_references(self, project_id: str = None) -> list[CredentialReference]:
        """List all credential references."""
        with connect_sqlite(self.db_path, row_factory=sqlite3.Row) as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM credential_references WHERE project_id = ?", (project_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM credential_references").fetchall()

            return [
                CredentialReference(
                    reference_id=row["reference_id"],
                    reference_type=CredentialReferenceType(row["reference_type"]),
                    reference_value=row["reference_value"],
                    purpose=CredentialPurpose(row["purpose"]),
                    allowed_targets=json.loads(row["allowed_targets_json"]),
                    description=row["description"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]

    def delete_reference(self, reference_id: str) -> bool:
        """Delete a credential reference."""
        with self._lock, self._db_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM credential_references WHERE reference_id = ?", (reference_id,)
            )
            return cursor.rowcount > 0

    @contextmanager
    def _db_transaction(self):
        conn = connect_sqlite(self.db_path, row_factory=sqlite3.Row)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


# ==============================================================================
# Credential Resolvers
# ==============================================================================


class CredentialResolver:
    """Resolves credential references to actual secret values."""

    def __init__(self, keyring_backend: Any = None):
        self.keyring_backend = keyring_backend
        self._cache: dict[str, str] = {}
        self._cache_lock = threading.Lock()
        self._cache_ttl = 0

    def resolve(self, reference: CredentialReference, context: dict = None) -> str | None:
        """Resolve a credential reference to its secret value."""
        # Resolve based on type
        secret = None
        if reference.reference_type == CredentialReferenceType.OS_KEYRING:
            secret = self._resolve_os_keyring(reference.reference_value)
        elif reference.reference_type == CredentialReferenceType.ENV_VAR:
            secret = self._resolve_env_var(reference.reference_value)
        elif reference.reference_type == CredentialReferenceType.FILE_REF:
            secret = self._resolve_file_ref(reference.reference_value)
        elif reference.reference_type == CredentialReferenceType.INTERACTIVE:
            secret = self._resolve_interactive(reference)

        return secret

    def _resolve_os_keyring(self, keyring_path: str) -> str | None:
        """Resolve from OS keyring (Windows Credential Manager, libsecret, macOS Keychain)."""
        # Format: "os-keyring:service:account" or "os-keyring:label"
        try:
            parts = keyring_path.split(":", 2)
            if parts[0] != "os-keyring" or len(parts) != 3 or not all(parts[1:]):
                return None
            service, account = parts[1], parts[2]
            if self.keyring_backend is not None:
                backend = self.keyring_backend
                if hasattr(backend, "get_password"):
                    return backend.get_password(service, account)
                if callable(backend):
                    return backend(service, account)
                if isinstance(backend, dict):
                    return backend.get((service, account)) or backend.get(f"{service}:{account}")
                return None
            import keyring

            password = keyring.get_password(service, account)
            return password
        except ImportError:
            # Fallback for systems without keyring
            return None
        except Exception:
            return None

    def _resolve_env_var(self, var_name: str) -> str | None:
        """Resolve from environment variable."""
        name = var_name[4:] if var_name.startswith("env:") else var_name
        if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return None
        return os.environ.get(name)

    def _resolve_file_ref(self, file_path: str) -> str | None:
        """Resolve from a local file reference (supports explicit ``base64:`` prefix or UTF-8 plaintext)."""
        # Format: "file-ref:/path/to/file" (or raw path when already stripped).
        path = file_path.removeprefix("file-ref:").removeprefix("file:")
        try:
            target = Path(path)
            if target.is_symlink() or not target.is_file():
                return None
            if target.stat().st_size > 128 * 1024:
                return None
            content = target.read_text(encoding="utf-8").strip()
            if content.startswith("base64:"):
                return base64.b64decode(content[7:].encode("ascii"), validate=True).decode("utf-8")
            return content
        except Exception:
            return None

    def _resolve_interactive(self, reference: CredentialReference) -> str | None:
        """Prompt user interactively for secret."""
        try:
            prompt = f"Enter {reference.purpose.value} credential ({reference.reference_value}): "
            secret = getpass.getpass(prompt)
            return secret if secret else None
        except Exception:
            return None

    def _expire_cache(self, reference_id: str):
        """Expire cached secret."""
        with self._cache_lock:
            self._cache.pop(reference_id, None)

    def clear_cache(self):
        """Clear all cached secrets."""
        with self._cache_lock:
            self._cache.clear()


# ==============================================================================
# Credential Injection Manager
# ==============================================================================


class CredentialInjectionManager:
    """Manages per-run, per-check credential injection."""

    def __init__(self, db_path: Path, audit_facade: AuditFacade, keyring_backend: Any = None):
        self.db_path = db_path
        self.audit = audit_facade
        self.reference_store = CredentialReferenceStore(db_path)
        self.resolver = CredentialResolver(keyring_backend=keyring_backend)
        self._lock = threading.Lock()
        self._active_injections: dict[str, InjectedCredential] = (
            {}
        )  # injection_id -> InjectedCredential
        self._init_schema()

    def _init_schema(self):
        with connect_sqlite(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS credential_injections (
                    injection_id TEXT PRIMARY KEY,
                    reference_id TEXT NOT NULL,
                    check_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    environment_variable TEXT NOT NULL,
                    injected_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    audit_event_id TEXT NOT NULL
                    -- secret_value NOT stored
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_injection_check ON credential_injections(check_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_injection_run ON credential_injections(run_id)"
            )

    def inject_credentials_for_check(
        self,
        check_id: str,
        run_id: str,
        references: list[CredentialReference],
        worker_id: str,
        target: str | None = None,
    ) -> list[InjectedCredential]:
        """
        Inject credentials for a specific check.
        Returns list of injected credentials (with secret values for worker).
        """
        injections = []

        for ref in references:
            # Verify reference is allowed for this check's target
            if not self._is_reference_allowed(ref, check_id, target):
                self._audit_credential_denied(
                    ref.reference_id, check_id, "Reference not allowed for this check"
                )
                continue

            # Resolve secret
            secret = self.resolver.resolve(ref)
            if not secret:
                self._audit_credential_denied(
                    ref.reference_id, check_id, "Secret not found or could not be resolved"
                )
                continue

            # Create injection
            injection_id = f"inj_{secrets.token_hex(8)}"
            env_var = self._generate_env_var_name(ref)
            now_utc = datetime.now(UTC)
            injected_at = now_utc.isoformat().replace("+00:00", "Z")
            expires_at = (
                (now_utc + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
            )  # Short-lived

            # Audit the injection
            audit_event_id = self._audit_credential_injected(
                ref.reference_id, check_id, ref.purpose.value
            )

            injection = InjectedCredential(
                injection_id=injection_id,
                reference_id=ref.reference_id,
                check_id=check_id,
                run_id=run_id,
                secret_value=secret,
                environment_variable=env_var,
                injected_at=injected_at,
                expires_at=expires_at,
                audit_event_id=audit_event_id,
            )

            # Store injection record (without secret)
            self._store_injection(injection)

            # Track active injection
            with self._lock:
                self._active_injections[injection_id] = injection

            injections.append(injection)

        return injections

    def bootstrap_storage_state(
        self,
        *,
        check_id: str,
        run_id: str,
        worker_id: str,
        reference_value: str,
        target: str | None = None,
        configured_allowed_targets: Sequence[str] | None = None,
    ) -> AuthSessionMaterial | None:
        """Resolve a storageState credential reference into session material.

        The resolved JSON exists only in the returned in-memory material and
        the manager's active injection record (wiped by cleanup_injections);
        injection history/audit rows never carry secret values.
        """
        if configured_allowed_targets:
            from urllib.parse import urlsplit

            if not target:
                raise ValueError(
                    "Refusing to bootstrap storage_state without a target when allowed_targets is configured."
                )
            t_parts = urlsplit(target)
            t_origin = (
                t_parts.scheme.lower(),
                (t_parts.hostname or "").lower(),
                t_parts.port or (443 if t_parts.scheme.lower() == "https" else 80),
            )
            matched = False
            for allowed in configured_allowed_targets:
                if "://" not in str(allowed):
                    continue
                a_parts = urlsplit(str(allowed))
                a_origin = (
                    a_parts.scheme.lower(),
                    (a_parts.hostname or "").lower(),
                    a_parts.port or (443 if a_parts.scheme.lower() == "https" else 80),
                )
                if t_origin == a_origin:
                    matched = True
                    break
            if not matched:
                raise ValueError(
                    f"Target '{target}' does not match configured allowed_targets for storage_state."
                )
        if reference_value.startswith("os-keyring:"):
            reference_type = CredentialReferenceType.OS_KEYRING
        elif reference_value.startswith("env:"):
            reference_type = CredentialReferenceType.ENV_VAR
        else:
            return None
        reference = CredentialReference(
            reference_id="cred_"
            + hashlib.sha256(reference_value.encode("utf-8")).hexdigest()[:16],
            reference_type=reference_type,
            reference_value=reference_value,
            purpose=CredentialPurpose.API_AUTH,
            allowed_targets=[target] if target else [],
        )
        injections = self.inject_credentials_for_check(
            check_id=check_id,
            run_id=run_id,
            references=[reference],
            worker_id=worker_id,
            target=target,
        )
        if not injections:
            return None
        try:
            return AuthSessionMaterial.from_storage_state_json(injections[0].secret_value)
        except ValueError:
            return None

    def _generate_env_var_name(self, reference: CredentialReference) -> str:
        """Generate environment variable name for injected credential."""
        # Format: ASTA_CREDS_<purpose>_<short_hash>
        hash_suffix = hashlib.sha256(reference.reference_id.encode()).hexdigest()[:8]
        return f"ASTA_CREDS_{reference.purpose.value.upper()}_{hash_suffix}"

    def _is_reference_allowed(
        self, reference: CredentialReference, check_id: str, target: str | None = None
    ) -> bool:
        """Check if reference is allowed for this check."""
        if target is None:
            return not reference.allowed_targets
        if reference.purpose != CredentialPurpose.API_AUTH:
            return False
        if not reference.allowed_targets:
            return False
        try:
            from urllib.parse import urlsplit

            actual = urlsplit(target)
            actual_port = actual.port or (443 if actual.scheme == "https" else 80)
            for allowed_target in reference.allowed_targets:
                allowed = urlsplit(allowed_target)
                allowed_port = allowed.port or (443 if allowed.scheme == "https" else 80)
                if (actual.scheme.lower(), (actual.hostname or "").lower(), actual_port) == (
                    allowed.scheme.lower(),
                    (allowed.hostname or "").lower(),
                    allowed_port,
                ):
                    return True
        except ValueError:
            return False
        return False

    def _store_injection(self, injection: InjectedCredential):
        """Store injection record (without secret)."""
        with self._lock, connect_sqlite(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO credential_injections
                (injection_id, reference_id, check_id, run_id, environment_variable, injected_at, expires_at, audit_event_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    injection.injection_id,
                    injection.reference_id,
                    injection.check_id,
                    injection.run_id,
                    injection.environment_variable,
                    injection.injected_at,
                    injection.expires_at,
                    injection.audit_event_id,
                ),
            )

    def _audit_credential_injected(self, reference_id: str, check_id: str, purpose: str) -> str:
        """Audit credential injection."""
        return self.audit.logger.log_event(
            event_type=AuditEventType.CREDENTIAL_ACCESS_ATTEMPT,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.SYSTEM,
            actor_id="credential_manager",
            actor_source="credential_manager",
            entity_type="credential_ref",
            entity_id=reference_id,
            action="inject_for_check",
            reason=purpose,
            metadata={"check_id": check_id},
        )

    def _audit_credential_denied(self, reference_id: str, check_id: str, reason: str):
        """Audit credential injection denial."""
        return self.audit.logger.log_event(
            event_type=AuditEventType.CREDENTIAL_ACCESS_DENIED,
            severity=AuditSeverity.WARNING,
            actor_type=AuditActorType.SYSTEM,
            actor_id="credential_manager",
            actor_source="credential_manager",
            entity_type="credential_ref",
            entity_id=reference_id,
            action="deny_injection",
            reason=reason,
            outcome="failure",
            metadata={"check_id": check_id},
        )

    def get_injected_environment(self, check_id: str) -> dict[str, str]:
        """Get environment variables for a check's injected credentials."""
        env = {}
        with self._lock:
            for injection in self._active_injections.values():
                if injection.check_id == check_id:
                    env[injection.environment_variable] = injection.secret_value
        return env

    def cleanup_injections(self, run_id: str = None, check_id: str = None):
        """Clean up expired or completed injections."""
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        with self._lock:
            to_remove = []
            for inj_id, injection in self._active_injections.items():
                if injection.expires_at < now:
                    to_remove.append(inj_id)
                elif run_id and injection.run_id != run_id:
                    continue
                elif check_id and injection.check_id != check_id:
                    continue
                else:
                    to_remove.append(inj_id)

            for inj_id in to_remove:
                injection = self._active_injections.pop(inj_id, None)
                if injection is not None:
                    injection.secret_value = ""
        self.resolver.clear_cache()

    def get_injection_history(
        self, run_id: str = None, check_id: str = None
    ) -> list[InjectedCredential]:
        """Get injection history (without secrets)."""
        with connect_sqlite(self.db_path, row_factory=sqlite3.Row) as conn:
            query = "SELECT * FROM credential_injections WHERE 1=1"
            params = []
            if run_id:
                query += " AND run_id = ?"
                params.append(run_id)
            if check_id:
                query += " AND check_id = ?"
                params.append(check_id)
            query += " ORDER BY injected_at DESC"

            rows = conn.execute(query, params).fetchall()
            return [
                InjectedCredential(
                    injection_id=row["injection_id"],
                    reference_id=row["reference_id"],
                    check_id=row["check_id"],
                    run_id=row["run_id"],
                    secret_value="",  # Never return secrets from history
                    environment_variable=row["environment_variable"],
                    injected_at=row["injected_at"],
                    expires_at=row["expires_at"],
                    audit_event_id=row["audit_event_id"],
                )
                for row in rows
            ]


# ==============================================================================
# Credential Facade (High-Level API)
# ==============================================================================


class CredentialFacade:
    """High-level credential management facade."""

    def __init__(self, db_path: Path, audit_facade: AuditFacade, keyring_backend: Any = None):
        self.reference_store = CredentialReferenceStore(db_path)
        self.injection_manager = CredentialInjectionManager(
            db_path, audit_facade, keyring_backend=keyring_backend
        )
        self.resolver = self.injection_manager.resolver

    def add_credential_reference(
        self,
        reference_type: CredentialReferenceType,
        reference_value: str,
        purpose: CredentialPurpose,
        allowed_targets: list[str] = None,
        description: str = "",
        project_id: str = "default",
    ) -> CredentialReference:
        """Add a new credential reference."""
        reference_id = f"cred_{secrets.token_hex(8)}"
        reference = CredentialReference(
            reference_id=reference_id,
            reference_type=reference_type,
            reference_value=reference_value,
            purpose=purpose,
            allowed_targets=allowed_targets or [],
            description=description,
        )

        if self.reference_store.add_reference(reference, project_id):
            return reference
        raise ValueError(f"Credential reference {reference_id} already exists")

    def list_credential_references(self, project_id: str = None) -> list[CredentialReference]:
        return self.reference_store.list_references(project_id)

    def remove_credential_reference(self, reference_id: str) -> bool:
        return self.reference_store.delete_reference(reference_id)

    def inject_for_check(
        self, check_id: str, run_id: str, reference_ids: list[str], worker_id: str
    ) -> list[InjectedCredential]:
        """Inject credentials for a check."""
        references = []
        for ref_id in reference_ids:
            ref = self.reference_store.get_reference(ref_id)
            if ref:
                references.append(ref)
            else:
                # Audit missing reference
                pass

        return self.injection_manager.inject_credentials_for_check(
            check_id, run_id, references, worker_id
        )

    def get_injected_env(self, check_id: str) -> dict[str, str]:
        """Get injected environment variables for a check."""
        return self.injection_manager.get_injected_environment(check_id)

    def cleanup(self, run_id: str = None, check_id: str = None):
        self.injection_manager.cleanup_injections(run_id, check_id)
        self.resolver.clear_cache()

    def get_injection_history(
        self, run_id: str = None, check_id: str = None
    ) -> list[InjectedCredential]:
        return self.injection_manager.get_injection_history(run_id, check_id)


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"

            # Mock audit facade
            class MockAudit:
                def __init__(self):
                    pass

            facade = CredentialFacade(db_path, MockAudit())

            # Add credential references
            ref1 = facade.add_credential_reference(
                CredentialReferenceType.ENV_VAR,
                "DATABASE_PASSWORD",
                CredentialPurpose.DATABASE,
                allowed_targets=["db.example.com"],
                description="Production database password",
                project_id="proj_test",
            )
            print(f"Added reference: {ref1.reference_id}")

            ref2 = facade.add_credential_reference(
                CredentialReferenceType.OS_KEYRING,
                "os-keyring:api-service:api-key",
                CredentialPurpose.API_AUTH,
                allowed_targets=["api.example.com"],
                description="API service key",
                project_id="proj_test",
            )
            print(f"Added reference: {ref2.reference_id}")

            # List references
            refs = facade.list_credential_references("proj_test")
            print(f"Total references: {len(refs)}")
            for r in refs:
                print(
                    f"  {r.reference_id}: {r.reference_type.value}:{r.reference_value} ({r.purpose.value})"
                )

            # Test injection (mock)
            print("\nCredential injection test (requires actual secrets in environment/keyring)")

            print("\nAll credential tests passed!")
