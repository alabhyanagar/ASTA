from types import SimpleNamespace

from asta.m5d.load import percentile, run_load_check
from asta.m5d.models import parse_check


class Ctx:
    base_url = "http://sidecar:8000/"
    def request(self, url, method, headers, body, timeout):
        return SimpleNamespace(status_code=200, headers={}, content=b"ok",
                               elapsed_seconds=0.001)


def test_percentile():
    assert percentile(list(range(1, 101)), 95) == 95
    assert percentile([], 95) == 0.0


def test_load_thresholds_pass():
    check = parse_check("load", {"id": "l1", "name": "load", "target": "/health",
                                 "users": 2, "rps": 20, "duration_seconds": 0.5,
                                 "thresholds": {"p95_ms": 5000, "error_rate_pct": 0}})
    result = run_load_check(Ctx(), check)
    assert result["status"] == "passed", result
    assert result["evidence"]["load"]["requests"] >= 5
    assert "sandbox" in result["evidence"]["load"]["caveat"]


def test_load_threshold_fail():
    check = parse_check("load", {"id": "l1", "name": "load", "users": 1, "rps": 10,
                                 "duration_seconds": 0.3,
                                 "thresholds": {"min_rps": 10000}})
    result = run_load_check(Ctx(), check)
    assert result["status"] == "failed"
