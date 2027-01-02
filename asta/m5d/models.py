"""Approval-bound M5d specs: DB, AuthZ, load, DAST, IaC (hash-bound).

Sandbox-sidecar targets only; credential references never values; caps
validated at plan time and re-enforced in the worker. AI never verdicts;
inferred expectations cannot pass/fail until user-confirmed.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asta.protocols.models import (
    is_production_looking_host,
    validate_credential_reference,
    validate_relative_source_file,
    validate_target_path,
)

M5D_ADAPTER_ID = "m5d_adapter"
ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy:2.16.1"
PSYCOPG_VERSION = "3.2.3"
KIND_CAPABILITY = {
    "db": "db_migration",
    "authz": "authz_matrix",
    "load": "load_performance",
    "dast": "dast_passive",
    "zap": "dast_zap",
    "iac": "iac_config",
}
CAPABILITY_KIND = {v: k for k, v in KIND_CAPABILITY.items()}
ALL_M5D_CAPABILITY_IDS = frozenset(KIND_CAPABILITY.values())
KIND_TYPES = {
    "db": ("integration", "system"),
    "authz": ("api", "integration", "system", "security"),
    "load": ("performance", "load", "integration", "system"),
    "dast": ("security", "api", "integration", "system"),
    "zap": ("security", "api", "integration", "system"),
    "iac": ("security", "integration", "system"),
}
KIND_TECHNIQUE = {
    "db": "db_migration", "authz": "authz", "load": "load",
    "dast": "dast", "zap": "dast", "iac": "iac",
}
MAX_USERS, MAX_RPS, MAX_DURATION = 50, 200.0, 120.0
MAX_SPEC_BYTES = 2 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SECRET = re.compile(r"(password|secret|token_value|api_key_value)", re.I)


def _no_secrets(v: Any, where: str = "spec") -> None:
    if isinstance(v, dict):
        for k, c in v.items():
            if _SECRET.search(str(k)) and c not in (None, ""):
                raise ValueError(
                    f"{where}: field {k!r} looks like a literal secret; "
                    "use credential_reference (never a value)")
            _no_secrets(c, where)
    elif isinstance(v, list):
        for c in v:
            _no_secrets(c, where)


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = Field(min_length=1, max_length=200)
    timeout_seconds: float = Field(default=60.0, gt=0, le=900)
    expected_source: Literal["spec", "evidence", "inferred"] = "spec"
    expected_confirmed: bool = False
    credential_reference: str | None = None
    case_id: str | None = Field(default=None, max_length=64)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(str(v or "")):
            raise ValueError(f"check id invalid: {v!r}")
        return v

    @field_validator("credential_reference")
    @classmethod
    def _cred(cls, v: str | None) -> str | None:
        return validate_credential_reference(v)

    @property
    def oracle_authoritative(self) -> bool:
        return self.expected_source != "inferred" or self.expected_confirmed


class DbCheckSpec(_Base):
    kind: Literal["db"] = "db"
    engine: Literal["postgres", "mysql", "mariadb"] = "postgres"
    up_command: list[str] = Field(min_length=1, max_length=20)
    down_command: list[str] = Field(default_factory=list, max_length=20)
    expect_tables: list[str] = Field(default_factory=list, max_length=100)
    constraint_probes: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    seed_personas: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    rollback: bool = True
    reapply: bool = True

    @model_validator(mode="after")
    def _cmds(self) -> DbCheckSpec:
        for cmd in (self.up_command, self.down_command):
            if any(not str(a) or len(str(a)) > 512 for a in cmd):
                raise ValueError("migration command argv entries must be short non-empty")
            if cmd and str(cmd[0]) in {"sh", "bash", "cmd", "powershell"}:
                raise ValueError("migration commands must be direct argv, not a shell")
        for p in self.constraint_probes:
            if p.get("kind") not in {"unique", "fk", "not_null", "sql_rejected"}:
                raise ValueError("constraint probe kind must be unique/fk/not_null/sql_rejected")
            if not p.get("sql"):
                raise ValueError("constraint probe requires sql")
        for s in self.seed_personas:
            if not s.get("persona") or not (s.get("sql") or s.get("file")):
                raise ValueError("seed persona requires persona + sql or file")
            if s.get("file"):
                validate_relative_source_file(str(s["file"]), kind="seed file")
        return self


class Persona(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    credential_reference: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("credential_reference")
    @classmethod
    def _cred(cls, v: str | None) -> str | None:
        return validate_credential_reference(v)


class AuthzCheckSpec(_Base):
    kind: Literal["authz"] = "authz"
    personas: list[Persona] = Field(min_length=1, max_length=20)
    resources: list[dict[str, Any]] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _res(self) -> AuthzCheckSpec:
        names = {p.name for p in self.personas}
        for r in self.resources:
            validate_target_path(str(r.get("target") or ""))
            if r.get("method", "GET") not in {"GET", "PUT", "PATCH", "DELETE", "POST"}:
                raise ValueError("authz resource method invalid")
            expect = r.get("expect") or {}
            if not expect:
                raise ValueError("authz resource requires expect {persona: allow|deny}")
            for persona, verdict in expect.items():
                if persona not in names:
                    raise ValueError(f"authz expect persona {persona!r} not declared")
                if verdict not in {"allow", "deny"}:
                    raise ValueError("authz expect values must be allow/deny")
        return self


class LoadCheckSpec(_Base):
    kind: Literal["load"] = "load"
    target: str = "/"
    method: Literal["GET", "POST"] = "GET"
    body: dict[str, Any] | None = None
    users: int = Field(default=10, ge=1, le=MAX_USERS)
    rps: float = Field(default=20.0, gt=0, le=MAX_RPS)
    duration_seconds: float = Field(default=10.0, gt=0, le=MAX_DURATION)
    ramp_seconds: float = Field(default=0.0, ge=0, le=60)
    thresholds: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _t(self) -> LoadCheckSpec:
        validate_target_path(self.target)
        allowed = {"p50_ms", "p95_ms", "p99_ms", "error_rate_pct", "min_rps"}
        bad = set(self.thresholds) - allowed
        if bad:
            raise ValueError(f"unknown load thresholds: {sorted(bad)}")
        if self.ramp_seconds > self.duration_seconds:
            raise ValueError("ramp_seconds must not exceed duration_seconds")
        return self


class DastCheckSpec(_Base):
    kind: Literal["dast", "zap"] = "dast"
    target: str = "/"
    paths: list[str] = Field(default_factory=lambda: ["/"], max_length=50)
    active_security_approved: bool = False
    max_alerts: int = Field(default=0, ge=0, le=1000)

    @model_validator(mode="after")
    def _t(self) -> DastCheckSpec:
        validate_target_path(self.target)
        for p in self.paths:
            validate_target_path(p)
        if self.kind == "zap" and not self.active_security_approved:
            raise ValueError(
                "ZAP active scan requires active_security_approved=true in spec "
                "(extra gate beyond plan approval)")
        return self


class IacCheckSpec(_Base):
    kind: Literal["iac"] = "iac"
    paths: list[str] = Field(default_factory=list, max_length=100)
    rules: list[str] = Field(default_factory=list, max_length=50)
    waivers: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    max_findings: int = Field(default=0, ge=0, le=1000)

    @model_validator(mode="after")
    def _w(self) -> IacCheckSpec:
        for p in self.paths:
            validate_relative_source_file(p, kind="iac path")
        for w in self.waivers:
            if not w.get("rule") or not w.get("reason"):
                raise ValueError("iac waiver requires rule + reason (never silent)")
        return self


KIND_MODEL: dict[str, type[BaseModel]] = {
    "db": DbCheckSpec, "authz": AuthzCheckSpec, "load": LoadCheckSpec,
    "dast": DastCheckSpec, "zap": DastCheckSpec, "iac": IacCheckSpec,
}
AnyM5dCheck = DbCheckSpec | AuthzCheckSpec | LoadCheckSpec | DastCheckSpec | IacCheckSpec


def parse_check(kind: str, raw: dict[str, Any]) -> AnyM5dCheck:
    _no_secrets(raw)
    model = KIND_MODEL[kind]
    data = dict(raw)
    data.setdefault("kind", kind)
    if data["kind"] != kind:
        raise ValueError(f"spec check kind {data['kind']!r} does not match --{kind}-check")
    return model.model_validate(data)  # type: ignore[return-value]


def load_m5d_spec_file(path: Path, *, kind: str, source_root: Path) -> dict[str, Any]:
    root = source_root.resolve()
    candidate = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if root not in candidate.parents and candidate != root:
        raise ValueError(f"{kind} spec file must be inside the project: {path}")
    if not candidate.is_file():
        raise ValueError(f"{kind} spec file not found: {path}")
    raw_bytes = candidate.read_bytes()
    if len(raw_bytes) > MAX_SPEC_BYTES:
        raise ValueError(f"{kind} spec file exceeds 2 MiB")
    text = raw_bytes.decode("utf-8-sig")  # PowerShell utf8 = BOM
    if candidate.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list) \
            or not data["checks"]:
        raise ValueError(f"{kind} spec file must contain a non-empty 'checks' list")
    if len(data["checks"]) > 100:
        raise ValueError(f"{kind} spec file exceeds 100 checks")
    checks = [parse_check(str(c.get("kind") or kind) if kind == "dast" else kind, c)
              for c in data["checks"]]
    ids = [c.id for c in checks]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{kind} spec check ids must be unique")
    return {
        "kind": kind,
        "checks": [c.model_dump() for c in checks],
        "files": [{
            "file": candidate.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }],
    }


def merge_m5d_payloads(payloads: list[dict[str, Any]], *, kind: str) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for p in payloads:
        checks.extend(p["checks"])
        files.extend(p["files"])
    ids = [c["id"] for c in checks]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{kind} spec check ids must be unique across files")
    return {"kind": kind, "checks": checks, "files": files}


def validate_m5d_targets(
    manifest: dict[str, Any] | None, *, kind: str, sidecar_mode: bool,
    target_url: str | None = None,
) -> None:
    """Sandbox-only: external/production targets rejected at plan time."""
    if not manifest:
        return
    if kind == "iac":
        return
    if target_url:
        host = urlsplit(target_url).hostname or ""
        if host not in {"sidecar"}:
            raise ValueError(
                f"{kind} checks are sandbox-only: external/production target "
                f"{target_url!r} rejected; use --sidecar app sidecar target")
        if is_production_looking_host(host):
            raise ValueError(f"{kind} production-looking target rejected")
    if not sidecar_mode:
        raise ValueError(
            f"{kind} checks require --sidecar (sandbox app sidecar); "
            "external/production targets are rejected")
    for raw in manifest.get("checks") or []:
        for key in ("target",):
            value = str(raw.get(key) or "")
            if value.startswith(("http://", "https://")):
                host = urlsplit(value).hostname or ""
                if host != "sidecar":
                    raise ValueError(
                        f"{kind} check target {value!r} is external; "
                        "sandbox sidecar targets only")
        for r in raw.get("resources") or []:
            value = str(r.get("target") or "")
            if value.startswith(("http://", "https://")):
                host = urlsplit(value).hostname or ""
                if host != "sidecar":
                    raise ValueError(
                        f"authz resource target {value!r} is external; sandbox only")


def finalize_result(
    check: AnyM5dCheck, *, kind: str, assertions: list[dict[str, Any]],
    duration: float, error: str | None = None,
    unsupported: str | None = None, evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    failed = [a for a in assertions if not a.get("passed")]
    if unsupported:
        status = "unsupported"
    elif error:
        status = "error"
    elif not check.oracle_authoritative:
        status = "inconclusive"
    elif failed:
        status = "failed"
    elif assertions:
        status = "passed"
    else:
        status = "inconclusive"
    first = error or unsupported or (
        str(failed[0].get("message")) if failed else None)
    if status == "inconclusive" and not check.oracle_authoritative:
        first = "inferred expectation not user-confirmed; cannot pass/fail"
    return {
        "id": check.id, "name": check.name, "kind": kind, "status": status,
        "duration_seconds": round(duration, 3), "assertions": assertions,
        "first_error": first, "evidence": evidence or {},
        "expected_source": check.expected_source,
        "case_id": check.case_id,
    }


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {s: sum(1 for r in results if r["status"] == s)
              for s in ("passed", "failed", "error", "inconclusive", "unsupported")}
    if counts["error"]:
        outcome = "error"
    elif counts["failed"]:
        outcome = "failed"
    elif counts["inconclusive"]:
        outcome = "inconclusive"
    elif counts["unsupported"] and not counts["passed"]:
        outcome = "unsupported"
    elif counts["passed"]:
        outcome = "passed"
    else:
        outcome = "no_tests_collected"
    first = next((r.get("first_error") for r in results
                  if r["status"] in {"error", "failed"} and r.get("first_error")), None)
    return {
        "raw_outcome": outcome,
        "tests_total": len(results),
        "tests_executed": counts["passed"] + counts["failed"],
        "passed_count": counts["passed"], "failed_count": counts["failed"],
        "error_count": counts["error"],
        "skipped_count": counts["unsupported"] + counts["inconclusive"],
        "failure_reason": first or "",
    }
