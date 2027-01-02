"""Hash-bound spec-file helpers shared by fixed workers (stdlib only).

Kept dependency-free on purpose: the Android runner image
(``asta-worker-android:1.0``) installs only a minimal pip set, so any
worker importing these helpers must not transitively pull host/API
dependencies (schemathesis, requests, ...) at import time. The M6a
manual run failed exactly that way: ``mobile_worker`` imported
``protocol_worker``, whose ``asta.adapters`` chain needs packages the
Android image does not install, so the worker died before printing
its JSON result.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

MAX_SOURCE_FILE_BYTES = 2 * 1024 * 1024
SOURCE_ROOT = Path("/workspace/source")


def load_bound_source_file(
    rel: str, bound_files: dict[str, str], *, source_root: Path | None = None
) -> bytes:
    """Read a hash-bound schema/WSDL/proto file from the read-only mount."""
    root = (source_root or SOURCE_ROOT).resolve()
    candidate = (root / Path(*str(rel).split("/"))).resolve()
    if root not in candidate.parents or not candidate.is_file():
        raise ValueError(f"bound file must be inside the read-only source mount: {rel!r}")
    raw = candidate.read_bytes()
    if not raw or len(raw) > MAX_SOURCE_FILE_BYTES:
        raise ValueError(f"bound file {rel!r} is empty or exceeds 2 MiB")
    expected = (bound_files or {}).get(rel)
    if not expected or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"bound file {rel!r} hash differs from the approved plan")
    return raw


def verify_spec_files(
    spec_files: list[dict[str, Any]], *, source_root: Path | None = None
) -> None:
    root = (source_root or SOURCE_ROOT).resolve()
    for entry in spec_files or []:
        rel = str(entry.get("file") or "")
        candidate = (root / Path(*rel.split("/"))).resolve()
        if root not in candidate.parents or not candidate.is_file():
            raise ValueError(f"spec file missing from source mount: {rel!r}")
        raw = candidate.read_bytes()
        if len(raw) > MAX_SOURCE_FILE_BYTES:
            raise ValueError(f"spec file {rel!r} exceeds 2 MiB")
        if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
            raise ValueError(
                f"spec file {rel!r} changed after approval; regenerate the plan"
            )


def scrub_secrets(value: Any, secrets_values: list[str]) -> Any:
    needles = [s for s in secrets_values if s]
    if not needles:
        return value
    if isinstance(value, str):
        out = value
        for needle in needles:
            out = out.replace(needle, "REDACTED")
        return out
    if isinstance(value, dict):
        return {scrub_secrets(k, needles): scrub_secrets(v, needles) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_secrets(v, needles) for v in value]
    return value
