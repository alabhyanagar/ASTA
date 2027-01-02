from types import SimpleNamespace

from asta.m5d.authz import run_authz_check
from asta.m5d.models import parse_check


class Ctx:
    base_url = "http://sidecar:8000/"
    def request(self, url, method, headers, body, timeout):
        persona = headers.get("X-Persona", "anon")
        # Intentional IDOR: user_b can read user_a record.
        status = 401 if persona == "anon" else 200
        return SimpleNamespace(status_code=status, headers={}, content=b'{"id":1}',
                               elapsed_seconds=0.01)


def _check():
    return parse_check("authz", {
        "id": "a1", "name": "matrix",
        "personas": [{"name": "anon"},
                     {"name": "user_a", "headers": {"X-Persona": "user_a"}},
                     {"name": "user_b", "headers": {"X-Persona": "user_b"}}],
        "resources": [{"target": "/records/1", "method": "GET",
                       "expect": {"anon": "deny", "user_a": "allow", "user_b": "deny"}}]})


def test_idor_finding_fails():
    result = run_authz_check(Ctx(), _check())
    assert result["status"] == "failed"
    assert result["evidence"]["idor_findings"] == 1
    assert "IDOR" in result["first_error"]


def test_transport_error_is_error():
    class Bad(Ctx):
        def request(self, *a):
            raise OSError("DNS resolution failed for 'sidecar'")
    result = run_authz_check(Bad(), _check())
    assert result["status"] == "error"
    assert "transport error" in result["first_error"]
