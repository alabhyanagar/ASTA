from asta.m5d.dast import run_dast_check
from asta.m5d.models import ZAP_IMAGE, parse_check


class Ctx:
    base_url = "http://sidecar:8000/"


def _check():
    return parse_check("zap", {"id": "z1", "name": "zap", "kind": "zap",
                               "active_security_approved": True, "max_alerts": 0})


def test_zap_unsupported_without_sidecar_never_fake_pass():
    result = run_dast_check(Ctx(), _check(), kind="zap")
    assert result["status"] == "unsupported"
    assert ZAP_IMAGE in result["first_error"]
    assert "not live-verified" in result["first_error"]


def test_zap_fake_client():
    class Zap:
        def scan(self, url):
            assert url.startswith("http://sidecar")
            return [{"name": "XSS", "risk": "high"}]
    result = run_dast_check(Ctx(), _check(), kind="zap", clients={"zap": Zap()})
    assert result["status"] == "failed"
