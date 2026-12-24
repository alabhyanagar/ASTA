"""Deny-by-default egress policy validator and target-boundary controller (ASTA-071, ASTA-074)."""

from __future__ import annotations

import errno
import http.client
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urljoin, urlparse

from asta.audit import AuditFacade

METADATA_HOSTNAMES = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
    }
)

METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

HEX_OR_INT_HOST_RE = re.compile(r"^(?:0x[0-9a-f]+|[0-9]+)$", re.IGNORECASE)
OCTAL_IPV4_PART_RE = re.compile(r"^0[0-7]+$")


class NetworkPhase(StrEnum):
    """Execution phase separating install registries from offline test execution."""

    EXECUTION = "execution"
    DEPENDENCY_INSTALL = "dependency_install"


@dataclass(frozen=True)
class TargetPolicy:
    """Explicit target and egress policy for a worker run."""

    phase: NetworkPhase = NetworkPhase.EXECUTION
    network_enabled: bool = False
    allowed_targets: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ()
    allowed_registries: tuple[str, ...] = ()
    allow_private_targets: bool = False
    allow_loopback_targets: bool = False
    allow_metadata_endpoints: bool = False
    translate_loopback_to_host_gateway: bool = False
    max_redirects: int = 5


@dataclass(frozen=True)
class ParsedTarget:
    """Normalized URL target."""

    scheme: str
    host: str
    port: int
    path: str
    normalized_url: str


@dataclass(frozen=True)
class EgressDecision:
    """Deterministic egress allow/deny result."""

    allowed: bool
    reason: str
    normalized_url: str
    host: str = ""
    port: int = 0
    resolved_ips: tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckedHTTPResponse:
    """Bounded HTTP response returned only after target and DNS checks."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    elapsed_seconds: float
    final_url: str


ResolverFn = Callable[[str, int], list[str]]


def default_dns_resolver(host: str, port: int) -> list[str]:
    """Resolve hostname to unique IP strings via socket.getaddrinfo."""
    try:
        ip = ipaddress.ip_address(host)
        return [str(ip)]
    except ValueError:
        pass

    results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in results:
        addr = sockaddr[0]
        if "%" in addr:
            addr = addr.split("%", 1)[0]
        if addr not in ips:
            ips.append(addr)
    return ips


def _has_nonstandard_ip_encoding(host: str) -> bool:
    """Reject integer, hex, and octal-dotted IP literal obfuscations."""
    if HEX_OR_INT_HOST_RE.match(host):
        return True
    parts = host.split(".")
    if len(parts) in (2, 3, 4) and all(
        part.isdigit() or part.lower().startswith("0x") for part in parts
    ):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            return True
        if any(OCTAL_IPV4_PART_RE.match(part) for part in parts):
            return True
    return False


def parse_and_normalize_url(
    url: str, *, allow_websocket_schemes: bool = False
) -> ParsedTarget:
    """Parse and canonicalize an HTTP/HTTPS (or WS/WSS) URL, rejecting malformed or obfuscated targets."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Target URL must be a non-empty string")
    raw = url.strip()
    if any(ord(ch) < 32 or ch.isspace() for ch in raw):
        raise ValueError("Target URL contains control or whitespace characters")

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    allowed_schemes = ("http", "https")
    if allow_websocket_schemes:
        allowed_schemes += ("ws", "wss")
    if scheme not in allowed_schemes:
        raise ValueError(
            f"Unsupported URL scheme '{scheme}'; only {', '.join(allowed_schemes)} are allowed"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Embedded userinfo credentials in target URL are disallowed")
    if not parsed.hostname:
        raise ValueError("Target URL is missing a hostname")

    host = parsed.hostname.rstrip(".").lower()
    if not host:
        raise ValueError("Target URL hostname is empty")

    # Strip IPv6 zone IDs if present
    if "%" in host:
        raise ValueError("IPv6 zone identifiers are disallowed in target URL")

    if _has_nonstandard_ip_encoding(host):
        raise ValueError(f"Non-canonical IP encoding disallowed in host '{host}'")

    try:
        port = parsed.port or (443 if scheme in {"https", "wss"} else 80)
    except ValueError as exc:
        raise ValueError(f"Invalid target port in URL: {exc}") from exc

    path = parsed.path or "/"
    host_display = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme in {"https", "wss"} else 80
    netloc = host_display if port == default_port else f"{host_display}:{port}"
    normalized = f"{scheme}://{netloc}{path}"
    if parsed.query:
        normalized += f"?{parsed.query}"

    return ParsedTarget(
        scheme=scheme,
        host=host,
        port=port,
        path=path,
        normalized_url=normalized,
    )


def _unwrap_ip(addr_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip = ipaddress.ip_address(addr_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _select_connect_error(
    host: str,
    port: int,
    failures: list[tuple[str, OSError]],
    *,
    loopback_translated: bool = False,
) -> OSError:
    """Pick the most informative connection error (preferring non-ENETUNREACH IPv4 errors)."""
    concrete = [
        (ip, err) for ip, err in failures if getattr(err, "errno", None) != errno.ENETUNREACH
    ]
    chosen_ip, chosen_err = concrete[0] if concrete else failures[-1]
    detail = str(chosen_err)
    if loopback_translated and isinstance(chosen_err, ConnectionRefusedError):
        detail = (
            f"Connection refused reaching host loopback target at {chosen_ip}:{port} via {host} "
            "(ensure the host server is running and listening on IPv4 127.0.0.1 or 0.0.0.0, not IPv6 ::1 only)"
        )
    elif concrete and len(failures) > len(concrete):
        detail = f"{chosen_err} (target {chosen_ip}:{port})"
    err_no = getattr(chosen_err, "errno", None)
    return type(chosen_err)(err_no, detail) if err_no is not None else type(chosen_err)(detail)


def _resolve_connect_host(host: str, policy: TargetPolicy) -> str:
    """Route authorized localhost targets to host.docker.internal inside Docker containers."""
    if (
        policy.allow_loopback_targets
        and policy.translate_loopback_to_host_gateway
        and host.lower() in {"localhost", "127.0.0.1", "::1"}
    ):
        return "host.docker.internal"
    return host


def check_ip_allowed(
    addr_str: str,
    policy: TargetPolicy,
    *,
    allow_private_gateway: bool = False,
) -> tuple[bool, str]:
    """Validate whether an IP address is permitted by the TargetPolicy."""
    try:
        ip = _unwrap_ip(addr_str)
    except ValueError:
        return False, f"Invalid IP address: {addr_str!r}"

    if ip in METADATA_IPS:
        if not policy.allow_metadata_endpoints:
            return False, f"Cloud metadata IP '{ip}' is denied"

    if ip.is_unspecified:
        return False, f"Unspecified IP '{ip}' is denied"

    if ip.is_multicast:
        return False, f"Multicast IP '{ip}' is denied"

    if ip.is_loopback:
        if policy.allow_loopback_targets:
            return True, "Loopback explicitly authorized"
        return False, f"Loopback IP '{ip}' is denied"

    if ip.is_link_local:
        return False, f"Link-local IP '{ip}' is denied"

    # CGNAT 100.64.0.0/10
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        if not policy.allow_private_targets:
            return False, f"Shared/CGNAT IP '{ip}' is denied"

    if ip.is_private:
        if policy.allow_private_targets or allow_private_gateway:
            return True, "Private IP explicitly authorized"
        return False, f"Private network IP '{ip}' is denied"

    if ip.is_reserved:
        return False, f"Reserved IP '{ip}' is denied"

    return True, "Public IP allowed"


def _matches_allowlist_entry(parsed: ParsedTarget, entry: str) -> bool:
    """Match normalized target strictly against an allowlist URL or host[:port]."""
    raw = entry.strip()
    if not raw:
        return False
    if "://" in raw:
        try:
            allowed = parse_and_normalize_url(raw)
        except ValueError:
            return False
        if (
            parsed.scheme != allowed.scheme
            or parsed.host != allowed.host
            or parsed.port != allowed.port
        ):
            return False
        if allowed.path != "/":
            # Segment-aware: /api must not match /apixyz.
            base = allowed.path.rstrip("/")
            if parsed.path != base and not parsed.path.startswith(base + "/"):
                return False
        return True

    # host or host:port
    if ":" in raw and not raw.startswith("["):
        host_part, port_part = raw.rsplit(":", 1)
        if not port_part.isdigit():
            return False
        return parsed.host == host_part.lower() and parsed.port == int(port_part)
    if raw.startswith("[") and "]:" in raw:
        host_part, port_part = raw[1:].split("]:", 1)
        if not port_part.isdigit():
            return False
        return parsed.host == host_part.lower() and parsed.port == int(port_part)
    clean_host = raw.strip("[]").lower()
    return parsed.host == clean_host


class EgressPolicyValidator:
    """Validates worker egress URLs, DNS resolution, rebinding, and redirects."""

    def __init__(
        self,
        policy: TargetPolicy,
        resolver: ResolverFn = default_dns_resolver,
        audit: AuditFacade | None = None,
        worker_id: str = "worker",
    ) -> None:
        self.policy = policy
        self.resolver = resolver
        self.audit = audit
        self.worker_id = worker_id

    def _audit_denied(self, target: str, scheme: str, reason: str) -> None:
        if self.audit is not None:
            self.audit.egress_denied(self.worker_id, target, scheme or "unknown", reason)

    def _audit_allowed(self, target: str, scheme: str, reason: str) -> None:
        if self.audit is not None:
            self.audit.egress_allowed(self.worker_id, target, scheme, reason)

    def validate_url(self, url: str) -> EgressDecision:
        """Validate target URL against network policy, allowlist, and resolved IPs."""
        if not self.policy.network_enabled:
            reason = "Network egress is disabled by default (deny-by-default)"
            self._audit_denied(str(url), "", reason)
            return EgressDecision(allowed=False, reason=reason, normalized_url=str(url))

        try:
            parsed = parse_and_normalize_url(url)
        except ValueError as exc:
            reason = str(exc)
            self._audit_denied(str(url), "", reason)
            return EgressDecision(allowed=False, reason=reason, normalized_url=str(url))

        if parsed.host in METADATA_HOSTNAMES and not self.policy.allow_metadata_endpoints:
            reason = f"Cloud metadata host '{parsed.host}' is denied"
            self._audit_denied(parsed.normalized_url, parsed.scheme, reason)
            return EgressDecision(
                allowed=False,
                reason=reason,
                normalized_url=parsed.normalized_url,
                host=parsed.host,
                port=parsed.port,
            )

        # Build allowlist: for DEPENDENCY_INSTALL phase use registries,
        # for EXECUTION phase use targets + allowed_hosts (for WebSocket support)
        if self.policy.phase == NetworkPhase.DEPENDENCY_INSTALL:
            allowlist = list(self.policy.allowed_registries)
        else:
            allowlist = list(self.policy.allowed_targets) + list(self.policy.allowed_hosts)

        if not any(_matches_allowlist_entry(parsed, entry) for entry in allowlist):
            reason = (
                f"Target '{parsed.normalized_url}' is outside {self.policy.phase.value} allowlist"
            )
            self._audit_denied(parsed.normalized_url, parsed.scheme, reason)
            return EgressDecision(
                allowed=False,
                reason=reason,
                normalized_url=parsed.normalized_url,
                host=parsed.host,
                port=parsed.port,
            )

        connect_host = _resolve_connect_host(parsed.host, self.policy)
        gateway_bridge = connect_host != parsed.host or (
            parsed.host == "host.docker.internal" and self.policy.allow_loopback_targets
        )

        try:
            literal_ip = ipaddress.ip_address(connect_host)
        except ValueError:
            literal_ip = None

        if literal_ip is not None:
            resolved = [str(literal_ip)]
        else:
            try:
                resolved = self.resolver(connect_host, parsed.port)
            except OSError as exc:
                reason = f"DNS resolution failed for '{connect_host}': {exc}"
                self._audit_denied(parsed.normalized_url, parsed.scheme, reason)
                return EgressDecision(
                    allowed=False,
                    reason=reason,
                    normalized_url=parsed.normalized_url,
                    host=parsed.host,
                    port=parsed.port,
                )

        if not resolved:
            reason = f"DNS resolution returned no addresses for '{connect_host}'"
            self._audit_denied(parsed.normalized_url, parsed.scheme, reason)
            return EgressDecision(
                allowed=False,
                reason=reason,
                normalized_url=parsed.normalized_url,
                host=parsed.host,
                port=parsed.port,
            )

        for ip_str in resolved:
            ok, ip_reason = check_ip_allowed(
                ip_str, self.policy, allow_private_gateway=gateway_bridge
            )
            if not ok:
                self._audit_denied(parsed.normalized_url, parsed.scheme, ip_reason)
                return EgressDecision(
                    allowed=False,
                    reason=ip_reason,
                    normalized_url=parsed.normalized_url,
                    host=parsed.host,
                    port=parsed.port,
                    resolved_ips=tuple(resolved),
                )

        reason = f"Target allowed for {self.policy.phase.value}"
        self._audit_allowed(parsed.normalized_url, parsed.scheme, reason)
        return EgressDecision(
            allowed=True,
            reason=reason,
            normalized_url=parsed.normalized_url,
            host=parsed.host,
            port=parsed.port,
            resolved_ips=tuple(resolved),
        )

    def revalidate_before_connect(
        self,
        url: str,
        initially_resolved_ips: Sequence[str],
    ) -> EgressDecision:
        """Re-resolve right before connecting to block DNS rebinding attacks."""
        decision = self.validate_url(url)
        if not decision.allowed:
            return decision

        initial_set = {str(_unwrap_ip(ip)) for ip in initially_resolved_ips}
        current_set = {str(_unwrap_ip(ip)) for ip in decision.resolved_ips}
        if not current_set.issubset(initial_set):
            reason = (
                f"DNS rebinding detected for '{decision.host}': "
                f"initial={sorted(initial_set)} current={sorted(current_set)}"
            )
            self._audit_denied(decision.normalized_url, "http", reason)
            return EgressDecision(
                allowed=False,
                reason=reason,
                normalized_url=decision.normalized_url,
                host=decision.host,
                port=decision.port,
                resolved_ips=decision.resolved_ips,
            )
        return decision

    def validate_redirect(
        self,
        current_url: str,
        location_header: str,
        hop_count: int,
    ) -> EgressDecision:
        """Revalidate every HTTP redirect target before following."""
        if hop_count > self.policy.max_redirects:
            reason = f"Exceeded maximum redirect hops ({self.policy.max_redirects})"
            self._audit_denied(current_url, "http", reason)
            return EgressDecision(allowed=False, reason=reason, normalized_url=current_url)

        next_url = urljoin(current_url, location_header)
        try:
            current = parse_and_normalize_url(current_url)
            following = parse_and_normalize_url(next_url)
        except ValueError as exc:
            return EgressDecision(allowed=False, reason=str(exc), normalized_url=str(next_url))
        if (current.scheme, current.host, current.port) != (
            following.scheme,
            following.host,
            following.port,
        ):
            reason = "Cross-origin redirects are denied by the approved target allowlist"
            self._audit_denied(following.normalized_url, following.scheme, reason)
            return EgressDecision(
                allowed=False,
                reason=reason,
                normalized_url=following.normalized_url,
                host=following.host,
                port=following.port,
            )
        return self.validate_url(next_url)

    def request_http_checked(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 5.0,
        max_response_bytes: int = 1_048_576,
    ) -> CheckedHTTPResponse:
        """Send one bounded request using a pinned IP; validate every redirect and DNS lookup."""
        if not isinstance(method, str) or not re.fullmatch(r"[A-Z]{3,10}", method.upper()):
            raise ValueError("Invalid HTTP method")
        method = method.upper()
        if timeout <= 0 or max_response_bytes <= 0:
            raise ValueError("Timeout and response size limits must be positive")
        if body is not None and len(body) > 1_048_576:
            raise ValueError("HTTP request body exceeds 1 MiB limit")
        safe_headers = dict(headers or {})
        if any(str(name).lower() == "host" for name in safe_headers):
            raise ValueError("The Host header is controlled by the egress validator")
        for name, value in safe_headers.items():
            if not name or any(c in str(name) for c in "\r\n:\x00"):
                raise ValueError("Invalid HTTP header name")
            if any(c in str(value) for c in "\r\n\x00"):
                raise ValueError("Invalid HTTP header value")

        current_url = url
        current_method = method
        current_body = body
        current_headers = safe_headers
        started = time.monotonic()
        for hop in range(self.policy.max_redirects + 1):
            initial = self.validate_url(current_url)
            if not initial.allowed:
                raise PermissionError(initial.reason)

            rechecked = self.revalidate_before_connect(current_url, initial.resolved_ips)
            if not rechecked.allowed:
                raise PermissionError(rechecked.reason)

            parsed = parse_and_normalize_url(rechecked.normalized_url)
            conn = None
            conn_errors: list[tuple[str, OSError]] = []
            for pinned_ip in rechecked.resolved_ips:
                candidate_conn = (
                    _PinnedHTTPSConnection(parsed.host, pinned_ip, parsed.port, timeout)
                    if parsed.scheme == "https"
                    else _PinnedHTTPConnection(parsed.host, pinned_ip, parsed.port, timeout)
                )
                try:
                    candidate_conn.connect()
                    conn = candidate_conn
                    break
                except OSError as exc:
                    conn_errors.append((pinned_ip, exc))
                    try:
                        candidate_conn.close()
                    except Exception:
                        pass
            if conn is None:
                assert conn_errors
                raise _select_connect_error(
                    parsed.host,
                    parsed.port,
                    conn_errors,
                    loopback_translated=(
                        _resolve_connect_host(parsed.host, self.policy) != parsed.host
                    ),
                )
            try:
                path_and_query = parsed.path
                raw_q = urlparse(rechecked.normalized_url).query
                if raw_q:
                    path_and_query += f"?{raw_q}"
                request_headers = dict(current_headers)
                host_value = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
                host_header = (
                    host_value if parsed.port in (80, 443) else f"{host_value}:{parsed.port}"
                )
                request_headers["Host"] = host_header
                conn.request(
                    current_method, path_and_query, body=current_body, headers=request_headers
                )
                resp = conn.getresponse()
                response_body = resp.read(max_response_bytes + 1)
                if len(response_body) > max_response_bytes:
                    raise ValueError(f"HTTP response exceeded {max_response_bytes} byte limit")
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.getheader("Location")
                    if not location:
                        raise PermissionError("Redirect response missing Location header")
                    redir = self.validate_redirect(rechecked.normalized_url, location, hop + 1)
                    if not redir.allowed:
                        raise PermissionError(redir.reason)
                    current_url = redir.normalized_url
                    if resp.status == 303 or (
                        resp.status in (301, 302) and current_method not in ("GET", "HEAD")
                    ):
                        current_method = "GET"
                        current_body = None
                        current_headers = {
                            key: value
                            for key, value in current_headers.items()
                            if key.lower()
                            not in {"content-type", "content-length", "authorization", "cookie"}
                        }
                    continue
                return CheckedHTTPResponse(
                    status_code=resp.status,
                    headers=dict(resp.getheaders()),
                    body=response_body,
                    elapsed_seconds=time.monotonic() - started,
                    final_url=rechecked.normalized_url,
                )
            finally:
                conn.close()

        raise PermissionError(f"Exceeded maximum redirect hops ({self.policy.max_redirects})")

    def fetch_http_checked(self, url: str, timeout: float = 5.0) -> tuple[int, bytes]:
        """Backward-compatible GET wrapper for the original M1 egress contract."""
        response = self.request_http_checked(url, timeout=timeout)
        return response.status_code, response.body


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection that connects to the validated address, never resolving again."""

    def __init__(self, host: str, pinned_ip: str, port: int, timeout: float) -> None:
        super().__init__(host, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TLS connection pinned to the checked IP while validating the hostname certificate."""

    def __init__(self, host: str, pinned_ip: str, port: int, timeout: float) -> None:
        super().__init__(host, port=port, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def run_allowlisted_proxy_server(policy: TargetPolicy, host: str = "0.0.0.0", port: int = 8888) -> None:
    """Serve an internal-network HTTP/CONNECT proxy enforcing TargetPolicy host allowlists."""
    import http.server
    import select
    import socketserver

    controller = EgressPolicyValidator(policy=policy)

    class _AllowlistProxyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _deny(self, status: int, reason: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(reason.encode("utf-8", errors="replace"))

        def do_CONNECT(self) -> None:  # noqa: N802
            # HTTP CONNECT carries host:port only (no scheme). Validate against both
            # http:// and https:// variants in allowed_targets.
            host_port = self.path
            decision = None
            for scheme in ("https", "http"):
                try:
                    decision = controller.validate_url(f"{scheme}://{host_port}")
                    if decision.allowed:
                        break
                except ValueError:
                    continue
            if not decision or not decision.allowed or not decision.resolved_ips or not decision.port:
                reason = decision.reason if decision else f"CONNECT target '{host_port}' denied by egress policy"
                self._deny(403, reason)
                return
            upstream = None
            connect_errors: list[tuple[str, OSError]] = []
            for ip_addr in decision.resolved_ips:
                try:
                    upstream = socket.create_connection((ip_addr, decision.port), timeout=15)
                    break
                except OSError as exc:
                    connect_errors.append((ip_addr, exc))
            if upstream is None:
                chosen = _select_connect_error(
                    decision.host,
                    decision.port,
                    connect_errors,
                    loopback_translated=(
                        _resolve_connect_host(decision.host, controller.policy) != decision.host
                    ),
                )
                self._deny(502, f"Upstream connection failed: {chosen}")
                return
            self.send_response(200, "Connection Established")
            self.end_headers()
            sockets = [self.connection, upstream]
            try:
                while True:
                    readable, _, _ = select.select(sockets, [], [], 30)
                    if not readable:
                        break
                    for sock in readable:
                        data = sock.recv(65536)
                        if not data:
                            return
                        peer = upstream if sock is self.connection else self.connection
                        peer.sendall(data)
            finally:
                upstream.close()

        def _forward_http(self) -> None:
            if self.headers.get_all("Transfer-Encoding"):
                self._deny(501, "Transfer-Encoding is not supported by egress proxy")
                return
            cl_values = self.headers.get_all("Content-Length") or []
            if len(cl_values) > 1:
                self._deny(400, "Duplicate Content-Length headers are disallowed")
                return
            raw_len = (cl_values[0] if cl_values else "0").strip() or "0"
            if "," in raw_len:
                self._deny(400, "Invalid Content-Length header")
                return
            try:
                length = int(raw_len)
            except ValueError:
                self._deny(400, "Invalid Content-Length header")
                return
            if length < 0:
                self._deny(400, "Invalid Content-Length header")
                return
            if length > 10 * 1024 * 1024:
                self._deny(413, "Request body exceeds proxy limit (10 MiB)")
                return

            # Parse target URL once (allowing ws/wss so upgrade requests cannot bypass Host checks).
            try:
                parsed_target = parse_and_normalize_url(self.path, allow_websocket_schemes=True)
            except ValueError as exc:
                self._deny(400, f"Invalid proxy target URL: {exc}")
                return

            # Reject mismatched Host headers (HTTP request smuggling guard), then strip
            # hop-by-hop + Host headers so request_http_checked controls Host cleanly.
            incoming_host = (self.headers.get("Host") or "").strip().lower()
            if incoming_host:
                expected_host = (
                    f"[{parsed_target.host}]" if ":" in parsed_target.host else parsed_target.host
                )
                expected_with_port = (
                    expected_host
                    if parsed_target.port in (80, 443)
                    else f"{expected_host}:{parsed_target.port}"
                )
                if incoming_host not in {expected_host.lower(), expected_with_port.lower()}:
                    self._deny(403, "Proxy Host header mismatch")
                    return

            body = self.rfile.read(length) if length > 0 else None

            # Check for WebSocket upgrade request
            upgrade_header = self.headers.get("Upgrade", "").strip().lower()
            connection_header = self.headers.get("Connection", "").strip().lower()
            is_websocket_upgrade = upgrade_header == "websocket" and "upgrade" in connection_header

            if is_websocket_upgrade:
                http_scheme = "https" if parsed_target.scheme in {"wss", "https"} else "http"
                parsed_q = urlparse(self.path).query
                target_host_display = (
                    f"[{parsed_target.host}]" if ":" in parsed_target.host else parsed_target.host
                )
                default_port = 443 if http_scheme == "https" else 80
                target_netloc = (
                    target_host_display
                    if parsed_target.port == default_port
                    else f"{target_host_display}:{parsed_target.port}"
                )
                validation_url = f"{http_scheme}://{target_netloc}{parsed_target.path}"
                if parsed_q:
                    validation_url += f"?{parsed_q}"
                decision = controller.validate_url(validation_url)
                if not decision.allowed or not decision.resolved_ips:
                    self._deny(403, decision.reason or "WebSocket target denied by egress policy")
                    return

                # Connect to upstream FIRST (wrapping TLS when wss/https), then forward upgrade.
                upstream = None
                connect_errors: list[tuple[str, OSError]] = []
                for ip_addr in decision.resolved_ips:
                    raw_sock = None
                    try:
                        raw_sock = socket.create_connection((ip_addr, decision.port), timeout=15)
                        if http_scheme == "https":
                            upstream = ssl.create_default_context().wrap_socket(
                                raw_sock, server_hostname=decision.host
                            )
                        else:
                            upstream = raw_sock
                        break
                    except OSError as exc:
                        if raw_sock is not None:
                            try:
                                raw_sock.close()
                            except OSError:
                                pass
                        connect_errors.append((ip_addr, exc))
                if upstream is None:
                    chosen = _select_connect_error(
                        decision.host,
                        decision.port,
                        connect_errors,
                        loopback_translated=(
                            _resolve_connect_host(decision.host, controller.policy) != decision.host
                        ),
                    )
                    self._deny(502, f"Upstream WebSocket connection failed: {chosen}")
                    return

                # Forward client's raw HTTP upgrade request to upstream
                # Build the upgrade request line and headers (use path+query, not full proxy URI)
                path_query = parsed_target.path or "/"
                if parsed_q:
                    path_query += f"?{parsed_q}"
                upgrade_request = f"{self.command} {path_query} HTTP/1.1\r\n"
                for key, value in self.headers.items():
                    if key.lower() not in (
                        "host",
                        "proxy-connection",
                        "proxy-authenticate",
                        "proxy-authorization",
                        "te",
                        "trailers",
                    ):
                        upgrade_request += f"{key}: {value}\r\n"
                host_header = (
                    f"[{decision.host}]"
                    if ":" in decision.host and not decision.host.startswith("[")
                    else decision.host
                )
                host_port = (
                    f"{host_header}:{decision.port}"
                    if decision.port not in (80, 443)
                    else host_header
                )
                upgrade_request += f"Host: {host_port}\r\n"
                upgrade_request += "\r\n"
                try:
                    upstream.sendall(upgrade_request.encode("utf-8"))

                    # Read upstream's HTTP status/headers response (up to 64 KiB)
                    upstream_response = b""
                    while b"\r\n\r\n" not in upstream_response and len(upstream_response) < 65536:
                        chunk = upstream.recv(4096)
                        if not chunk:
                            break
                        upstream_response += chunk
                except OSError as exc:
                    upstream.close()
                    self._deny(502, f"WebSocket upgrade handshake failed: {exc}")
                    return

                if not upstream_response:
                    upstream.close()
                    self._deny(502, "Empty upstream WebSocket upgrade response")
                    return

                # Relay upstream response back to client
                self.connection.sendall(upstream_response)

                status_line = upstream_response.split(b"\r\n", 1)[0]
                status_parts = status_line.split(None, 2)
                is_101 = (
                    len(status_parts) >= 2
                    and status_parts[0].startswith(b"HTTP/1.")
                    and status_parts[1] == b"101"
                )
                if not is_101:
                    upstream.close()
                    return

                # Relay data between client and upstream (bidirectional)
                sockets = [self.connection, upstream]
                try:
                    while True:
                        readable, _, _ = select.select(sockets, [], [], 30)
                        if not readable:
                            break
                        for sock in readable:
                            data = sock.recv(65536)
                            if not data:
                                return
                            peer = upstream if sock is self.connection else self.connection
                            peer.sendall(data)
                finally:
                    upstream.close()
                return

            hop_headers = {
                "proxy-connection",
                "host",
                "connection",
                "keep-alive",
                "proxy-authenticate",
                "proxy-authorization",
                "te",
                "trailers",
                "upgrade",
            }
            headers = {k: v for k, v in self.headers.items() if k.lower() not in hop_headers}
            try:
                resp = controller.request_http_checked(
                    self.path, method=self.command, headers=headers, body=body, timeout=15.0
                )
            except PermissionError as exc:
                self._deny(403, str(exc))
                return
            except Exception as exc:
                self._deny(502, str(exc))
                return
            self.send_response(resp.status_code)
            for key, value in resp.headers.items():
                if key.lower() not in {"transfer-encoding", "connection", "content-length"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            self.wfile.write(resp.body)

        def do_GET(self) -> None:  # noqa: N802
            self._forward_http()

        def do_HEAD(self) -> None:  # noqa: N802
            self._forward_http()

        def do_POST(self) -> None:  # noqa: N802
            self._forward_http()

        def do_PUT(self) -> None:  # noqa: N802
            self._forward_http()

        def do_PATCH(self) -> None:  # noqa: N802
            self._forward_http()

        def do_DELETE(self) -> None:  # noqa: N802
            self._forward_http()

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._forward_http()

    class _ThreadedProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _ThreadedProxyServer((host, port), _AllowlistProxyHandler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description="ASTA allowlisted internal egress proxy")
    parser.add_argument("--proxy-config", required=True, help="JSON policy file path")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8888)
    args = parser.parse_args()
    cfg = json.loads(Path(args.proxy_config).read_text(encoding="utf-8"))
    run_allowlisted_proxy_server(
        TargetPolicy(
            network_enabled=True,
            allowed_targets=tuple(cfg.get("allowed_targets") or ()),
            allowed_hosts=tuple(cfg.get("allowed_hosts") or ()),
            allow_private_targets=bool(cfg.get("allow_private_targets", False)),
            allow_loopback_targets=bool(cfg.get("allow_loopback_targets", False)),
            translate_loopback_to_host_gateway=bool(
                cfg.get("translate_loopback_to_host_gateway", False)
            ),
        ),
        host=args.host,
        port=args.port,
    )
