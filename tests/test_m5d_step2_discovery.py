from asta.m5d.discovery import propose_m5d_spec_checks, scan_m5d_text
from asta.protocols.discovery import scan_text


def test_scan_m5d_signals():
    sigs = scan_m5d_text("backend/app.py",
                         "def f(user=Depends(get_current_user)):\n    return user.is_admin\n")
    assert {s["group"] for s in sigs} == {"authz"}
    assert scan_m5d_text("Dockerfile", "FROM python:latest\n")[0]["group"] == "iac"
    assert scan_m5d_text("k8s/app.yaml", "apiVersion: v1\nkind: Pod\n")
    assert scan_m5d_text("migrations/001_init.py", "# alembic\n")


def test_scan_text_includes_m5d():
    sigs = scan_text("Dockerfile", "FROM python:3.12\n")
    assert any(s["group"] == "iac" for s in sigs)


def test_proposals_inferred():
    out = propose_m5d_spec_checks(scan_m5d_text("Dockerfile", "FROM x\n"))
    assert out["iac"][0]["expected_source"] == "inferred"
    assert not out["iac"][0]["expected_confirmed"]
