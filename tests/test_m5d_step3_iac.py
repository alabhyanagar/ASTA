from asta.m5d.execution import run_m5d_check
from asta.m5d.iac import scan_iac_text, scan_iac_tree
from asta.m5d.models import parse_check


def test_dockerfile_rules():
    findings = scan_iac_text("Dockerfile", "FROM python:latest\nRUN x\n")
    rules = {f["rule"] for f in findings}
    assert "iac_latest_image" in rules and "iac_run_as_root" in rules
    ok = scan_iac_text("Dockerfile", "FROM python:3.12-slim\nUSER 1000\n")
    assert ok == []


def test_k8s_rules_and_waiver(tmp_path):
    (tmp_path / "app.yaml").write_text(
        "apiVersion: v1\nkind: Pod\nspec:\n  hostNetwork: true\n  containers:\n"
        "  - name: a\n    image: nginx\n    securityContext:\n      privileged: true\n")
    result = scan_iac_tree(tmp_path)
    rules = {f["rule"] for f in result["findings"]}
    assert {"iac_privileged", "iac_host_network", "iac_latest_image"} <= rules
    assert result["sarif"]["runs"][0]["results"]
    waived = scan_iac_tree(tmp_path, waivers=[
        {"rule": r, "reason": "accepted for fixture"} for r in rules])
    assert waived["findings"] == [] and waived["waived"]


def test_iac_execution(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM python:3.12\nUSER 1000\n")
    check = parse_check("iac", {"id": "i1", "name": "iac"})
    result = run_m5d_check(None, check, kind="iac", spec={}, source_root=tmp_path)
    assert result["status"] == "passed"
    assert result["evidence"]["files_scanned"] == 1
