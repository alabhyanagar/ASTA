"""Allowlist enforcement, HTTPS base-URL validation, and safe HTTP transport helpers (M4c)."""

from __future__ import annotations

import ipaddress
import math
import re
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from asta.credentials import (
    CredentialPurpose,
    CredentialReference,
    CredentialReferenceType,
    CredentialResolver,
)

_BLOCKED_IP_LITERALS = frozenset({"fd00:ec2::254"})
_WHITESPACE_CTRL_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_JIRA_PROJECT_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class PublishPolicyError(ValueError):
    """Raised when an external publish action violates opt-in, allowlist, or URL policy."""


def validate_publish_target(
    *,
    target: str,
    allowlist: list[str] | tuple[str, ...],
    allow_override: bool = False,
) -> str:
    """Validate ``target`` is non-empty and explicitly authorized via allowlist or override."""
    cleaned = target.strip()
    if not cleaned:
        raise PublishPolicyError("Publish target cannot be empty.")
    normalized_allow = {item.strip() for item in allowlist if item and item.strip()}
    if cleaned in normalized_allow or allow_override:
        return cleaned
    raise PublishPolicyError(
        f"Target '{cleaned}' is not in the configured [integrations] allowlist. "
        "Add it to asta.toml [integrations] or pass --allow-target for explicit one-off opt-in."
    )


def validate_repo_slug(repo: str) -> str:
    """Validate a repository slug (owner/repo or group/subgroup/proj) with no traversal."""
    cleaned = repo.strip()
    if not _REPO_SLUG_RE.fullmatch(cleaned):
        raise PublishPolicyError(f"Invalid repository slug '{repo}'.")
    parts = cleaned.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise PublishPolicyError(f"Invalid repository slug '{repo}'.")
    return cleaned


def validate_commit_sha(commit_sha: str) -> str:
    cleaned = commit_sha.strip()
    if not _COMMIT_SHA_RE.fullmatch(cleaned):
        raise PublishPolicyError("Invalid commit SHA (expected 7..64 hex characters).")
    return cleaned


def validate_jira_project_key(project_key: str) -> str:
    cleaned = project_key.strip()
    if not _JIRA_PROJECT_KEY_RE.fullmatch(cleaned):
        raise PublishPolicyError(f"Invalid Jira project key '{project_key}'.")
    return cleaned


def _parse_ip_unwrapped(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    stripped = host.strip().lower().strip("[]")
    try:
        ip = ipaddress.ip_address(stripped)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        return ip
    except ValueError:
        pass
    # Handle alternate IPv4 notations such as hex (0xa9fea9fe) or integer (2852039166).
    try:
        packed = socket.inet_aton(stripped)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def _is_blocked_ip(host: str) -> bool:
    norm = host.strip().lower().strip("[]")
    if norm in _BLOCKED_IP_LITERALS:
        return True
    ip = _parse_ip_unwrapped(norm)
    if ip is None:
        return False
    return bool(ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved)


def _is_loopback_host(host: str) -> bool:
    h = host.strip().lower().strip("[]")
    if h == "localhost":
        return True
    ip = _parse_ip_unwrapped(h)
    return bool(ip is not None and ip.is_loopback)


def validate_api_base_url(url: str, *, allow_loopback_http: bool = False) -> str:
    """Require clean HTTPS API base URLs (blocking link-local metadata, userinfo, query, fragment)."""
    if not isinstance(url, str) or _WHITESPACE_CTRL_RE.search(url.strip()):
        raise PublishPolicyError("Invalid integration API base URL.")
    raw = url.strip().rstrip("/")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise PublishPolicyError(f"Invalid integration API base URL: '{url}'.")
    if parsed.username is not None or parsed.password is not None:
        raise PublishPolicyError("Integration API base URL must not contain embedded credentials.")
    if parsed.query or parsed.fragment:
        raise PublishPolicyError("Integration API base URL must not contain query or fragment.")
    host = parsed.hostname.lower()
    if _is_blocked_ip(host):
        raise PublishPolicyError(f"Blocked integration API host: '{host}'.")
    if parsed.scheme == "http":
        if not (allow_loopback_http and _is_loopback_host(host)):
            raise PublishPolicyError(
                f"Integration API base URL must use https:// (got '{url}')."
            )
    return raw


def validate_report_base_url(url: str, *, allow_loopback_http: bool = False) -> str:
    """Validate optional report link base URL (no javascript:, userinfo, query, or newlines)."""
    return validate_api_base_url(url, allow_loopback_http=allow_loopback_http)


def build_http_client(
    *,
    timeout_seconds: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Build a sync httpx.Client that never forwards Authorization across redirects.

    trust_env=False: a security-sensitive publisher must not silently route
    credentialed requests through host proxy env vars (HTTP_PROXY/NO_PROXY),
    which also crash httpx when they contain IPv6 entries it cannot parse.
    """
    return httpx.Client(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    )


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    max_retries: int = 2,
    backoff_seconds: float = 0.2,
    **kwargs: Any,
) -> httpx.Response:
    """Execute one HTTP request with safe retries (POST retried on 429 only)."""
    upper_method = method.upper()
    retryable = {429} if upper_method == "POST" else {429, 502, 503, 504}
    last_response: httpx.Response | None = None
    for attempt in range(max_retries + 1):
        response = client.request(upper_method, url, **kwargs)
        last_response = response
        if response.status_code not in retryable or attempt == max_retries:
            return response
        retry_after = response.headers.get("Retry-After")
        delay = backoff_seconds * (2**attempt)
        if retry_after:
            try:
                parsed_delay = float(retry_after)
                if math.isfinite(parsed_delay) and parsed_delay >= 0:
                    delay = min(parsed_delay, 5.0)
            except ValueError:
                pass
        time.sleep(max(delay, 0.0))
    assert last_response is not None
    return last_response


def resolve_integration_token(
    ref_str: str | None,
    *,
    resolver: CredentialResolver | None = None,
) -> str:
    """Resolve an integration API token strictly from a credential reference string."""
    if not ref_str or not ref_str.strip():
        raise PublishPolicyError(
            "Missing --credential-ref (env:VAR, os-keyring:service:account, or file:PATH)."
        )
    raw = ref_str.strip()
    if raw.startswith("env:"):
        ref_type = CredentialReferenceType.ENV_VAR
        ref_val = raw
    elif raw.startswith("os-keyring:"):
        ref_type = CredentialReferenceType.OS_KEYRING
        ref_val = raw
    elif raw.startswith("file:"):
        ref_type = CredentialReferenceType.FILE_REF
        ref_val = raw[5:]
    else:
        # Do NOT echo ``raw`` in case a user pasted a literal secret token.
        raise PublishPolicyError(
            "Unsupported credential reference format. Use env:VAR, os-keyring:svc:acct, or file:PATH."
        )
    cred_ref = CredentialReference(
        reference_id=f"cred_integ_{int(time.time())}",
        reference_type=ref_type,
        reference_value=ref_val,
        purpose=CredentialPurpose.INTEGRATION_TOKEN,
    )
    active_resolver = resolver or CredentialResolver()
    secret = active_resolver.resolve(cred_ref)
    if not secret or not secret.strip():
        raise PublishPolicyError(
            "Configured credential reference resolved to an empty or missing value."
        )
    return secret.strip()
