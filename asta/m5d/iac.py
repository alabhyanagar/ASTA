"""Deterministic IaC/container config rules -> findings + SARIF (offline)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

RULES: dict[str, tuple[str, str]] = {
    "iac_privileged": ("high", "privileged container"),
    "iac_host_network": ("high", "host network/PID namespace"),
    "iac_latest_image": ("medium", "latest/untagged image"),
    "iac_run_as_root": ("medium", "runs as root / no USER"),
    "iac_secret_literal": ("high", "literal secret in config"),
    "iac_public_ingress": ("medium", "public ingress / 0.0.0.0 binding"),
    "iac_no_resource_limits": ("low", "missing resource limits"),
    "iac_writable_rootfs": ("low", "writable root filesystem"),
}
_SECRET_RE = re.compile(
    r"(?i)(password|secret|api[_-]?key|token)\s*[:=]\s*[\"']?(?!\$\{|<|REDACTED|example|changeme)[A-Za-z0-9_./+=-]{8,}")
_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".asta", "dist"}


def _finding(rule: str, file: str, line: int, detail: str) -> dict[str, Any]:
    severity, title = RULES[rule]
    return {"rule": rule, "severity": severity, "title": title,
            "file": file, "line": line, "detail": detail[:200]}


def scan_iac_text(rel: str, text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    name = Path(rel).name
    lines = text.splitlines()
    is_dockerfile = name == "Dockerfile" or name.startswith("Dockerfile.")
    is_yaml = rel.endswith((".yaml", ".yml"))
    is_tf = rel.endswith(".tf")
    if not (is_dockerfile or is_yaml or is_tf):
        return out
    for idx, line in enumerate(lines, start=1):
        low = line.lower()
        if re.search(r"privileged\s*:\s*true|privileged\s*=\s*true|--privileged", low):
            out.append(_finding("iac_privileged", rel, idx, line.strip()))
        if re.search(r"hostnetwork\s*:\s*true|hostpid\s*:\s*true|network_mode\s*:\s*[\"']?host", low):
            out.append(_finding("iac_host_network", rel, idx, line.strip()))
        if _SECRET_RE.search(line) and "credential_reference" not in low:
            out.append(_finding("iac_secret_literal", rel, idx,
                                "literal secret value (redacted)"))
        if re.search(r"0\.0\.0\.0/0|ingress.*public|loadbalancer", low):
            out.append(_finding("iac_public_ingress", rel, idx, line.strip()))
        if is_dockerfile and re.match(r"\s*FROM\s+", line, re.I):
            image = line.split()[1] if len(line.split()) > 1 else ""
            if image and image != "scratch" and (":" not in image.rsplit("/", 1)[-1]
                                                 or image.endswith(":latest")):
                out.append(_finding("iac_latest_image", rel, idx, line.strip()))
        if is_yaml and re.search(r"^\s*image\s*:\s*\S+", line):
            image = line.split(":", 1)[1].strip().strip("\"'")
            if image and (":" not in image.rsplit("/", 1)[-1] or image.endswith(":latest")):
                out.append(_finding("iac_latest_image", rel, idx, line.strip()))
        if re.search(r"runasuser\s*:\s*0\b|user\s*:\s*[\"']?root|USER\s+root\b", line):
            out.append(_finding("iac_run_as_root", rel, idx, line.strip()))
        if re.search(r"readonlyrootfilesystem\s*:\s*false", low):
            out.append(_finding("iac_writable_rootfs", rel, idx, line.strip()))
    if is_dockerfile and not re.search(r"^\s*USER\s+(?!root\b)\S+", text, re.M | re.I):
        out.append(_finding("iac_run_as_root", rel, 1, "Dockerfile has no non-root USER"))
    if is_yaml and "kind:" in text and "containers:" in text:
        if "resources:" not in text:
            out.append(_finding("iac_no_resource_limits", rel, 1,
                                "workload containers without resources limits"))
        if "readOnlyRootFilesystem" not in text:
            out.append(_finding("iac_writable_rootfs", rel, 1,
                                "readOnlyRootFilesystem not set"))
    return out


def scan_iac_tree(root: Path, *, paths: list[str] | None = None,
                  rules: list[str] | None = None,
                  waivers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    files_scanned = 0
    candidates: list[Path] = []
    if paths:
        candidates = [root / p for p in paths]
    else:
        for path in sorted(root.rglob("*")):
            if any(part in _SKIP_DIRS for part in path.parts):
                continue
            if path.is_file() and (path.name == "Dockerfile"
                                   or path.name.startswith("Dockerfile.")
                                   or path.suffix in {".yaml", ".yml", ".tf"}):
                candidates.append(path)
            if len(candidates) >= 500:
                break
    for path in candidates:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            continue
        rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        files_scanned += 1
        findings.extend(scan_iac_text(rel, path.read_text(encoding="utf-8-sig", errors="ignore")))
    if rules:
        findings = [f for f in findings if f["rule"] in set(rules)]
    waived: list[dict[str, Any]] = []
    active: list[dict[str, Any]] = []
    for f in findings:
        waiver = next((w for w in (waivers or [])
                       if w.get("rule") == f["rule"]
                       and (not w.get("file") or w.get("file") == f["file"])), None)
        if waiver:
            waived.append({**f, "waiver_reason": waiver["reason"]})
        else:
            active.append(f)
    return {"findings": active, "waived": waived, "files_scanned": files_scanned,
            "sarif": to_sarif(active)}


def to_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    level = {"high": "error", "medium": "warning", "low": "note"}
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "asta-iac", "version": "1.0.0",
                                "rules": [{"id": r, "name": r,
                                           "shortDescription": {"text": t}}
                                          for r, (_, t) in sorted(RULES.items())]}},
            "results": [{
                "ruleId": f["rule"], "level": level[f["severity"]],
                "message": {"text": f"{f['title']}: {f['detail']}"},
                "locations": [{"physicalLocation": {
                    "artifactLocation": {"uri": f["file"]},
                    "region": {"startLine": f["line"]}}}],
            } for f in findings],
        }],
    }
