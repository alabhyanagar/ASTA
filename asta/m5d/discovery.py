"""Deterministic M5d discovery: migrations, auth/roles, IaC, routes."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("migration_file", "db", re.compile(r"alembic|django.*migration|prisma|flyway|liquibase", re.I)),
    ("orm_model", "db", re.compile(r"class\s+\w+\((?:.*\b(?:Base|Model|db\.Model)\b.*)\):")),
    ("auth_dependency", "authz", re.compile(r"Depends\((?:get_current_user|require_\w+|auth\w*)\)|@login_required|@permission_required|IsAuthenticated|has_role|require_role")),
    ("role_check", "authz", re.compile(r"\b(?:is_admin|role\s*==|roles\.|RBAC|owner_id|user_id\s*==)\b")),
    ("dockerfile", "iac", re.compile(r"^FROM\s+\S+", re.M)),
    ("k8s_manifest", "iac", re.compile(r"^apiVersion:\s*\S+", re.M)),
    ("terraform", "iac", re.compile(r'^\s*resource\s+"[^"]+"\s+"[^"]+"', re.M)),
    ("compose_service", "iac", re.compile(r"^\s{2}\w[\w-]*:\s*$", re.M)),
]
_FILE_GROUPS = [
    (lambda n: n == "Dockerfile" or n.startswith("Dockerfile."), "dockerfile", "iac"),
    (lambda n: n in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"},
     "compose_file", "iac"),
    (lambda n: n.endswith(".tf"), "terraform_file", "iac"),
    (lambda n: "migration" in n.lower() and n.endswith((".py", ".sql")), "migration_file", "db"),
    (lambda n: n in {"Chart.yaml", "values.yaml"}, "helm_chart", "iac"),
]


def scan_m5d_text(rel_path: str, source: str) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    name = Path(rel_path).name

    def add(kind: str, group: str, line: int, detail: str = "") -> None:
        sig = {"kind": kind, "group": group, "file": rel_path, "line": line,
               "name": name, "detail": detail[:200],
               "citation": f"{rel_path}:{line}"}
        if sig not in signals and len(signals) < 50:
            signals.append(sig)

    for pred, kind, group in _FILE_GROUPS:
        if pred(name):
            add(kind, group, 1)
    # K8s yaml only when apiVersion+kind present
    if rel_path.endswith((".yaml", ".yml")) and "apiVersion:" in source and "\nkind:" in source:
        add("k8s_manifest", "iac", 1)
    for idx, line in enumerate(source.splitlines(), start=1):
        for kind, group, pattern in _PATTERNS:
            if kind in {"dockerfile", "k8s_manifest", "terraform", "compose_service"}:
                continue  # file-level kinds above
            if pattern.search(line):
                add(kind, group, idx, line.strip())
    return signals


def propose_m5d_spec_checks(signals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Inferred scaffolds; user edits/confirms in spec files."""
    out: dict[str, list[dict[str, Any]]] = {"db": [], "authz": [], "iac": []}
    groups = {s["group"] for s in signals}
    if "db" in groups:
        out["db"].append({
            "id": "db-migration-cycle", "name": "Migration up/rollback/re-up (confirm commands)",
            "kind": "db", "engine": "postgres",
            "up_command": ["python", "-m", "alembic", "upgrade", "head"],
            "down_command": ["python", "-m", "alembic", "downgrade", "base"],
            "expected_source": "inferred", "expected_confirmed": False})
    if "authz" in groups:
        out["authz"].append({
            "id": "authz-matrix", "name": "Persona matrix (confirm personas/resources)",
            "kind": "authz",
            "personas": [{"name": "anon"}, {"name": "user_a"}, {"name": "user_b"}],
            "resources": [{"target": "/TODO/resource/1", "method": "GET",
                           "expect": {"anon": "deny", "user_a": "allow", "user_b": "deny"}}],
            "expected_source": "inferred", "expected_confirmed": False})
    if "iac" in groups:
        out["iac"].append({
            "id": "iac-default", "name": "IaC config checks", "kind": "iac",
            "expected_source": "inferred", "expected_confirmed": False})
    return out
