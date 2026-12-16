"""Adversarial network & egress boundary tests for ASTA-071 and ASTA-074."""

from __future__ import annotations

import http.server
import ipaddress
import threading
from pathlib import Path

import pytest

from asta.audit import AuditEventType, AuditFacade
from asta.worker.egress import (
    EgressPolicyValidator,
    NetworkPhase,
    TargetPolicy,
)


def _const_resolver(ip_map: dict[str, list[str]]):
    def _resolve(host: str, port: int) -> list[str]:
        if host in ip_map:
            return list(ip_map[host])
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            return ["93.184.216.34"]

    return _resolve


class TestEgressDenyByDefault:
    def test_deny_by_default_during_execution(self, tmp_path: Path):
        audit = AuditFacade(tmp_path / "audit.db")
        validator = EgressPolicyValidator(
            TargetPolicy(phase=NetworkPhase.EXECUTION, network_enabled=False),
            resolver=_const_resolver({}),
            audit=audit,
            worker_id="w_default",
        )
        dec = validator.validate_url("https://example.com/health")
        assert dec.allowed is False
        assert "deny-by-default" in dec.reason.lower()

        events = audit.logger.query_events(event_type=AuditEventType.EGRESS_DENIED)
        assert len(events) == 1
        assert events[0]["event_type"] == "egress_denied"

    def test_dependency_install_phase_separated_from_execution(self):
        policy = TargetPolicy(
            phase=NetworkPhase.DEPENDENCY_INSTALL,
            network_enabled=True,
            allowed_registries=("pypi.org",),
            allowed_targets=("api.example.com",),
        )
        validator = EgressPolicyValidator(
            policy, resolver=_const_resolver({"pypi.org": ["151.101.0.223"]})
        )
        assert validator.validate_url("https://pypi.org/simple/pytest/").allowed is True
        # Target API host must NOT be reachable during dependency install phase
        denied = validator.validate_url("https://api.example.com/v1/users")
        assert denied.allowed is False
        assert "dependency_install allowlist" in denied.reason


class TestEgressAdversarialSSRFAndObfuscation:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8000/",
            "http://[::1]:8000/",
            "http://[::ffff:127.0.0.1]:8000/",
            "http://localhost:8000/",
            "http://0x7f000001/",
            "http://2130706433/",
            "http://0177.0.0.1/",
            "http://10.0.0.5/",
            "http://172.16.0.10/",
            "http://192.168.1.50/",
            "http://100.64.0.10/",
            "http://[fc00::1]/",
            "http://[fe80::1]/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://user:pass@api.example.com/",
            "file:///etc/passwd",
            "gopher://api.example.com:70/1",
        ],
    )
    def test_blocks_ssrf_metadata_private_obfuscated_and_bad_schemes(self, url: str):
        policy = TargetPolicy(
            phase=NetworkPhase.EXECUTION,
            network_enabled=True,
            allowed_targets=(
                "127.0.0.1:8000",
                "::1",
                "::ffff:127.0.0.1",
                "localhost:8000",
                "0x7f000001",
                "2130706433",
                "0177.0.0.1",
                "10.0.0.5",
                "172.16.0.10",
                "192.168.1.50",
                "100.64.0.10",
                "fc00::1",
                "fe80::1",
                "169.254.169.254",
                "::ffff:169.254.169.254",
                "fd00:ec2::254",
                "metadata.google.internal",
                "api.example.com",
            ),
        )
        validator = EgressPolicyValidator(
            policy,
            resolver=_const_resolver({"localhost": ["127.0.0.1"], "metadata.google.internal": ["169.254.169.254"]}),
        )
        dec = validator.validate_url(url)
        assert dec.allowed is False, f"Expected block for {url}, got allowed ({dec.reason})"

    def test_dns_rebinding_detected_on_revalidation(self):
        resolutions = iter([["93.184.216.34"], ["127.0.0.1"]])

        def _rebinding_resolver(host: str, port: int) -> list[str]:
            return next(resolutions)

        policy = TargetPolicy(
            phase=NetworkPhase.EXECUTION,
            network_enabled=True,
            allowed_targets=("rebind.example.com",),
            allow_loopback_targets=True,  # Even if loopback were permitted, rebinding IP change must fail
        )
        validator = EgressPolicyValidator(policy, resolver=_rebinding_resolver)
        first = validator.validate_url("https://rebind.example.com/api")
        assert first.allowed is True
        second = validator.revalidate_before_connect("https://rebind.example.com/api", first.resolved_ips)
        assert second.allowed is False
        assert "rebinding" in second.reason.lower()

    def test_explicit_loopback_allows_only_allowlisted_host_and_blocks_redirects(self, tmp_path: Path):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/ok":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")
                elif self.path == "/redir-metadata":
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                    self.end_headers()
                elif self.path == "/redir-outside":
                    self.send_response(302)
                    self.send_header("Location", "https://evil.example.com/")
                    self.end_headers()
                elif self.path.startswith("/loop"):
                    self.send_response(302)
                    self.send_header("Location", "/loop")
                    self.end_headers()

            def log_message(self, format, *args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            audit = AuditFacade(tmp_path / "egress_audit.db")
            policy = TargetPolicy(
                phase=NetworkPhase.EXECUTION,
                network_enabled=True,
                allowed_targets=(f"127.0.0.1:{port}",),
                allow_loopback_targets=True,
                max_redirects=2,
            )
            validator = EgressPolicyValidator(policy, audit=audit, worker_id="w_http")

            status, body = validator.fetch_http_checked(f"http://127.0.0.1:{port}/ok")
            assert status == 200
            assert body == b"ok"

            with pytest.raises(PermissionError, match="metadata|link-local|allowlist"):
                validator.fetch_http_checked(f"http://127.0.0.1:{port}/redir-metadata")

            with pytest.raises(PermissionError, match="allowlist"):
                validator.fetch_http_checked(f"http://127.0.0.1:{port}/redir-outside")

            with pytest.raises(PermissionError, match="redirect hops"):
                validator.fetch_http_checked(f"http://127.0.0.1:{port}/loop")

            allowed_events = audit.logger.query_events(event_type=AuditEventType.EGRESS_ALLOWED)
            denied_events = audit.logger.query_events(event_type=AuditEventType.EGRESS_DENIED)
            assert len(allowed_events) >= 1
            assert len(denied_events) >= 3
        finally:
            server.shutdown()
            server.server_close()


def test_egress_connect_error_preserves_ipv4_refused_over_ipv6_unreachable() -> None:
    import errno

    from asta.worker.egress import _select_connect_error

    err = _select_connect_error(
        "127.0.0.1",
        3000,
        [
            ("192.168.65.254", ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")),
            ("fdc4:f303:9324::254", OSError(errno.ENETUNREACH, "Network is unreachable")),
        ],
        loopback_translated=True,
    )
    assert isinstance(err, ConnectionRefusedError)
    assert "192.168.65.254:3000" in str(err)
    assert "IPv4 127.0.0.1" in str(err)
