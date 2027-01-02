"""M5d manual fixes: PowerShell BOM spec files + M5d case generation.

Windows PowerShell 5.1 ``Set-Content -Encoding utf8`` writes a UTF-8 BOM;
every user-authored spec/config reader must tolerate it. Also, the M5d
techniques were never dispatched in generate_cases, so
``--techniques authz,iac`` produced 0 cases.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asta.cases.generate import generate_cases
from asta.cases.models import Selection
from asta.m5d.models import load_m5d_spec_file
from asta.mocks.generation import load_openapi
from asta.protocols.models import load_async_spec_file, load_protocol_spec_file
from asta.understand.models import Evidence, UseCase

BOM = b"\xef\xbb\xbf"


def _write_bom(path: Path, text: str) -> Path:
    path.write_bytes(BOM + text.encode("utf-8"))
    return path


@pytest.mark.parametrize(
    "kind,check",
    [
        ("db", {"id": "d1", "name": "db", "kind": "db",
                   "up_command": ["python", "migrate.py", "up"]}),
        ("authz", {"id": "a1", "name": "authz", "kind": "authz",
                   "personas": [{"name": "anon"}],
                   "resources": [{"target": "/x", "expect": {"anon": "deny"}}]}),
        ("load", {"id": "l1", "name": "load", "kind": "load", "users": 5}),
        ("dast", {"id": "s1", "name": "dast", "kind": "dast"}),
        ("iac", {"id": "i1", "name": "iac", "kind": "iac",
                 "paths": ["Dockerfile.m5d"]}),
    ],
)
def test_m5d_spec_bom_json_and_yaml(tmp_path: Path, kind: str, check: dict) -> None:
    spec = _write_bom(tmp_path / f"{kind}.json",
                      json.dumps({"checks": [check]}))
    payload = load_m5d_spec_file(spec, kind=kind, source_root=tmp_path)
    assert payload["checks"][0]["id"] == check["id"]
    # Hash stays over the raw bytes (BOM included) — approval binding intact.
    assert len(payload["files"][0]["sha256"]) == 64


def test_m5d_spec_bom_yaml(tmp_path: Path) -> None:
    spec = _write_bom(tmp_path / "load.yaml",
                      "checks:\n  - id: l1\n    name: load\n    kind: load\n    users: 5\n")
    payload = load_m5d_spec_file(spec, kind="load", source_root=tmp_path)
    assert payload["checks"][0]["users"] == 5


def test_protocol_and_async_spec_bom(tmp_path: Path) -> None:
    proto = _write_bom(tmp_path / "proto.json", json.dumps({"checks": [
        {"id": "g1", "name": "g", "protocol": "graphql", "target": "/graphql",
         "query": "{ hello }"}]}))
    assert load_protocol_spec_file(proto, source_root=tmp_path)["checks"][0]["id"] == "g1"
    async_spec = _write_bom(
        tmp_path / "async.yaml",
        "checks:\n  - id: a1\n    name: job\n"
        "    trigger: {kind: http, target: /jobs}\n"
        "    outcome: {kind: redis_key, key: 'job:1'}\n")
    payload = load_async_spec_file(async_spec, source_root=tmp_path)
    assert payload["checks"][0]["id"] == "a1"


def test_openapi_bom_for_mocks(tmp_path: Path) -> None:
    _write_bom(tmp_path / "openapi.json", json.dumps(
        {"openapi": "3.0.0", "paths": {"/health": {"get": {}}}}))
    assert "/health" in load_openapi(tmp_path, "openapi.json")["paths"]
    _write_bom(tmp_path / "openapi.yaml",
               "openapi: 3.0.0\npaths:\n  /health:\n    get: {}\n")
    assert "/health" in load_openapi(tmp_path, "openapi.yaml")["paths"]


def test_asta_toml_bom(tmp_path: Path) -> None:
    from asta.schema import load_toml

    cfg = _write_bom(tmp_path / "asta.toml",
                     'schema_version = 1\n[project]\nname = "x"\nsource = "."\n'
                     '[scope]\ntypes = ["unit"]\nrisk_approval = "medium"\n'
                     '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n')
    config, errors = load_toml(cfg)
    assert errors == [] and config is not None


def _uc() -> UseCase:
    return UseCase(
        id="UC-001", title="Health", goal="GET /health",
        flows=[],
        evidence=[Evidence(file="backend/app.py", line_start=10,
                           symbol="health", route="GET /health")],
        confidence="high", status="approved", project_id="proj_1",  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "types,techniques",
    [
        (["api", "integration", "security"], ["authz", "iac"]),  # user's exact run
        (["integration"], ["db_migration"]),
        (["integration"], ["load"]),
        (["api"], ["dast"]),
        (["security"], ["iac"]),
        (["api"], ["authz"]),
    ],
)
def test_m5d_techniques_generate_inferred_cases(types, techniques) -> None:
    sel = Selection(types=types, techniques=techniques)
    cases, _, _ = generate_cases([_uc()], sel, index=None)
    assert cases, f"{techniques} produced no cases"
    assert {c.technique for c in cases} <= set(techniques)
    assert all(c.expected_source == "inferred" for c in cases)
    assert all(c.status == "proposed" for c in cases)
