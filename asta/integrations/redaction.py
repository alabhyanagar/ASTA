"""Outbound redaction and repo-relative path sanitization for external integrations."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from asta.audit import SecretRedactor

_BEARER_VALUE_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_BASIC_VALUE_RE = re.compile(r"(?i)(basic\s+)[A-Za-z0-9+/=]{6,}")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def redact_outbound_text(text: str | None, extra_canaries: tuple[str, ...] = ()) -> str:
    """Redact bearer/basic tokens, known secret patterns, and explicit canaries."""
    if not text:
        return ""
    cleaned = _BEARER_VALUE_RE.sub(r"\1[REDACTED]", str(text))
    cleaned = _BASIC_VALUE_RE.sub(r"\1[REDACTED]", cleaned)
    redacted, _ = SecretRedactor.redact_text(cleaned, extra_canaries=extra_canaries)
    return redacted


def redact_pr_summary(
    summary_dict: dict[str, Any], extra_canaries: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Return a copy of a PR summary dictionary with all text fields redacted."""
    out = dict(summary_dict)
    for key in ("project", "verdict", "quality_disposition"):
        if isinstance(out.get(key), str):
            out[key] = redact_outbound_text(out[key], extra_canaries=extra_canaries)
    failed_checks = []
    for item in out.get("failed_checks") or []:
        if not isinstance(item, dict):
            continue
        failed_checks.append(
            {
                **item,
                "check_key": redact_outbound_text(str(item.get("check_key") or ""), extra_canaries),
                "capability_id": redact_outbound_text(
                    str(item.get("capability_id") or ""), extra_canaries
                ),
                "reason": redact_outbound_text(str(item.get("reason") or ""), extra_canaries),
            }
        )
    out["failed_checks"] = failed_checks
    return out


def sanitize_repo_rel_path(raw_path: str | None) -> str | None:
    """Return a safe normalized POSIX repo-relative path or None if unsafe."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return None
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        return None
    if "\x00" in normalized:
        return None
    parsed = PurePosixPath(normalized)
    if parsed.is_absolute() or ".." in parsed.parts:
        return None
    cleaned = parsed.as_posix()
    if cleaned in {".", ""}:
        return None
    return cleaned
