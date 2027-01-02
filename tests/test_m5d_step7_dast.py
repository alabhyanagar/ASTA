from types import SimpleNamespace

from asta.m5d.dast import run_dast_check
from asta.m5d.models import parse_check

GOOD = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'"}


class Ctx:
    base_url = "http://sidecar:8000/"
    def __init__(self, headers): self.headers = headers
    def request(self, url, method, headers, body, timeout):
        if any(p in url for p in (".git", ".env", "admin", "server-status")):
            return SimpleNamespace(status_code=404, headers={}, content=b"no",
                                   elapsed_seconds=0.01)
        return SimpleNamespace(status_code=200, headers=self.headers,
                               content=b"ok", elapsed_seconds=0.01)


def test_passive_pass_and_fail():
    check = parse_check("dast", {"id": "s1", "name": "dast", "paths": ["/health"]})
    assert run_dast_check(Ctx(GOOD), check, kind="dast")["status"] == "passed"
    bad = run_dast_check(Ctx({"Access-Control-Allow-Origin": "*"}), check, kind="dast")
    assert bad["status"] == "failed" and bad["evidence"]["findings_total"] >= 3
