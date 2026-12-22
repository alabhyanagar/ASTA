"""Cross-layer root-cause triage, bug cards, and evidence-cited explanations (M3c, v1.7.0).

Deterministic clustering (`build_triage_report`) and bug-card generation are 100% AI-free
and preserve every contributing check, finding index, and artifact hash so ``report --replay``
remains byte-identical. Optional AI explanations (`explain_triage_with_ai`) run strictly as
non-authoritative advisories and reject any summary referencing nonexistent evidence IDs.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.ai.prompts import TriageExplanationPayload, build_triage_explain_prompts
from asta.ai.provider import AITask

logger = logging.getLogger(__name__)

TriageCategory = Literal[
    "shared_sidecar_crash",
    "network_egress_block",
    "app_bug",
    "api_contract_defect",
    "security_finding",
    "a11y_defect",
    "selector_flake",
    "environment_or_setup_error",
    "unknown_failure",
]

SeverityLevel = Literal["critical", "high", "medium", "low", "info", "unknown"]

_SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
    "unknown": 5,
}

_NON_PASSING_STATUSES = frozenset({"Failed", "Flaky", "Error", "Blocked"})

_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX_TOKEN_RE = re.compile(r"\b(?:run|att|chk|art|exp|rec)_[0-9a-f]{6,}\b", re.I)
_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?z?", re.I)
_PORT_RE = re.compile(r"(?<=:)\d{2,5}\b")
_MULTISPACE_RE = re.compile(r"\s+")
_SIDECAR_NAME_RE = re.compile(r"\b(postgres|postgresql|redis|mysql|mariadb|kafka|sidecar)\b", re.I)


class EvidenceRef(BaseModel):
    """Reference to one verified evidence artifact linked to a cluster or bug card."""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    content_hash: str | None = None
    artifact_type: str | None = None
    check_id: str | None = None
    attempt_id: str | None = None
    verified: bool = True


class TriageAIExplanation(BaseModel):
    """Non-authoritative AI root-cause summary strictly bound to verified evidence IDs."""

    model_config = ConfigDict(extra="forbid")

    inferred: Literal[True] = True
    advisory_only: Literal[True] = True
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str
    likely_root_cause: str
    recommended_fix_hint: str = ""
    cited_evidence_ids: list[str] = Field(default_factory=list)
    model: str = ""


class RootCauseCluster(BaseModel):
    """One deduplicated root-cause cluster spanning one or more checks/findings."""

    model_config = ConfigDict(extra="forbid")

    cluster_id: str
    category: TriageCategory
    title: str
    signature: str
    severity: SeverityLevel = "unknown"
    confidence: Literal["high", "medium", "low"] = "medium"
    is_shared_infrastructure: bool = False
    check_ids: list[str] = Field(default_factory=list)
    check_keys: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    finding_indices: list[int] = Field(default_factory=list)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    primary_repro_command: str | None = None
    ai_explanation: TriageAIExplanation | None = None


class BugCard(BaseModel):
    """Structured per-bug issue card ready for human review or tracker filing."""

    model_config = ConfigDict(extra="forbid")

    bug_id: str
    cluster_id: str
    title: str
    category: TriageCategory
    severity: SeverityLevel = "unknown"
    status: str = "Failed"
    affected_checks: list[str] = Field(default_factory=list)
    affected_domains: list[str] = Field(default_factory=list)
    reproduction_steps: list[str] = Field(default_factory=list)
    expected: str | None = None
    actual: str | None = None
    file_path: str | None = None
    line: int | None = None
    rule_id: str | None = None
    advisory_id: str | None = None
    package_name: str | None = None
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    evidence_integrity_ok: bool = True
    ai_explanation: TriageAIExplanation | None = None


class TriageReport(BaseModel):
    """Complete root-cause triage summary and per-bug cards for a run."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    run_id: str
    total_findings: int = 0
    total_non_passing_checks: int = 0
    cluster_count: int = 0
    deduplicated_count: int = 0
    clusters: list[RootCauseCluster] = Field(default_factory=list)
    bug_cards: list[BugCard] = Field(default_factory=list)
    rejected_ai_explanations: int = 0


def _normalize_signature_text(text: str) -> str:
    s = text.lower().strip()
    s = _UUID_RE.sub("<uuid>", s)
    s = _HEX_TOKEN_RE.sub("<id>", s)
    s = _TIMESTAMP_RE.sub("<ts>", s)
    s = _PORT_RE.sub("<port>", s)
    s = _MULTISPACE_RE.sub(" ", s)
    return s[:180].strip()


def _best_severity(current: str, candidate: str) -> SeverityLevel:
    cur = current if current in _SEVERITY_RANK else "unknown"
    cand = candidate if candidate in _SEVERITY_RANK else "unknown"
    return cand if _SEVERITY_RANK[cand] < _SEVERITY_RANK[cur] else cur  # type: ignore[return-value]


def _stable_id(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


def _classify_item(
    *,
    kind: str,
    status: str,
    title: str,
    actual: str,
    domain: str,
    rule_id: str | None = None,
    advisory_id: str | None = None,
    package_name: str | None = None,
    file_path: str | None = None,
) -> tuple[TriageCategory, str, str, Literal["high", "medium", "low"], bool]:
    """Return ``(category, signature, cluster_title, confidence, is_shared_infra)``."""
    blob = f"{title} {actual}".lower()

    if kind == "security_finding":
        ident = rule_id or advisory_id or _normalize_signature_text(title)
        loc = package_name or file_path or "global"
        sig = f"security|{ident}|{loc}"
        label = f"Security finding: {rule_id or advisory_id or title}"[:120]
        return "security_finding", sig, label, "high", False

    # Shared sidecar / dependency infrastructure outages collapse across layers.
    sidecar_match = _SIDECAR_NAME_RE.search(blob)
    if (
        sidecar_match
        and (
            any(
                tok in blob
                for tok in (
                    "connection refused",
                    "econnrefused",
                    "unreachable",
                    "failed to connect",
                    "readiness",
                    "health check",
                    "crash",
                    "exit",
                    "not ready",
                    "could not connect",
                )
            )
            or bool(re.search(r"\b(?:502|503|504)\b", blob))
        )
    ) or (
        status == "Blocked"
        and any(tok in blob for tok in ("sidecar", "postgres", "redis", "mysql", "kafka"))
    ):
        svc = sidecar_match.group(1).lower() if sidecar_match else "sidecar"
        if svc == "postgresql":
            svc = "postgres"
        elif svc == "mariadb":
            svc = "mysql"
        sig = f"shared_sidecar_crash|{svc}"
        return (
            "shared_sidecar_crash",
            sig,
            f"Shared {svc} sidecar unavailable or crashed",
            "high",
            True,
        )

    if any(
        tok in blob
        for tok in (
            "egress",
            "host not allowed",
            "network disabled",
            "enetunreach",
            "proxy denied",
            "not authorized",
            "blocked by policy",
        )
    ):
        sig = f"network_egress_block|{_normalize_signature_text(title or actual)}"
        return (
            "network_egress_block",
            sig,
            f"Network egress or policy block: {(title or actual)[:80]}",
            "high",
            True,
        )

    if status == "Flaky" or kind == "flaky_result" or any(
        tok in blob
        for tok in (
            "strict mode violation",
            "waiting for selector",
            "locator.",
            "timed out waiting for",
            "element is not attached",
            "flaky",
        )
    ):
        norm = _normalize_signature_text(file_path or title or actual)
        return (
            "selector_flake",
            f"selector_flake|{norm}",
            f"Flaky test or unstable selector: {(title or actual)[:80]}",
            "high" if status == "Flaky" or kind == "flaky_result" else "medium",
            False,
        )

    if domain == "accessibility" or any(
        tok in blob
        for tok in ("axe-core", "wcag", "image-alt", "landmark-one-main", "html-has-lang", "a11y")
    ):
        norm = _normalize_signature_text(rule_id or title or actual)
        return (
            "a11y_defect",
            f"a11y_defect|{norm}",
            f"Accessibility defect: {(rule_id or title or actual)[:80]}",
            "high",
            False,
        )

    if any(
        tok in blob
        for tok in (
            "modulenotfounderror",
            "importerror",
            "syntaxerror",
            "erofs",
            "permission denied",
            "no such file or directory",
            "fixture '",
            "docker daemon",
            "image not found",
        )
    ) or kind == "execution_error":
        norm = _normalize_signature_text(actual or title)
        return (
            "environment_or_setup_error",
            f"env_setup|{norm}",
            f"Environment or setup error: {(title or actual)[:80]}",
            "high",
            False,
        )

    if domain == "api" or any(
        tok in blob
        for tok in ("schemathesis", "openapi", "http 500", "500 internal server", "schema violation")
    ):
        norm = _normalize_signature_text(file_path or title or actual)
        return (
            "api_contract_defect",
            f"api_contract|{norm}",
            f"API contract defect: {(title or actual)[:80]}",
            "medium",
            False,
        )

    if kind == "test_failure" or status == "Failed" or "assert" in blob:
        norm = _normalize_signature_text(actual or title)
        if file_path:
            norm = f"{file_path.lower()}|{norm}"
        return (
            "app_bug",
            f"app_bug|{norm}",
            f"Application failure: {(title or actual)[:80]}",
            "medium",
            False,
        )

    norm = _normalize_signature_text(title or actual or "unknown")
    return (
        "unknown_failure",
        f"unknown|{norm}",
        f"Unclassified failure: {(title or actual or 'unknown')[:80]}",
        "low",
        False,
    )


def _index_verified_evidence(
    report_dict: dict[str, Any],
    verified_evidence_hashes: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Index all known report-level evidence artifacts keyed by ``artifact_id``."""
    index: dict[str, dict[str, Any]] = {}
    for ev in report_dict.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        art_id = str(ev.get("artifact_id") or "").strip()
        if not art_id:
            continue
        content_hash = ev.get("content_hash") or ev.get("sha256")
        if ev.get("integrity") in ("missing", "corrupt"):
            verified = False
        elif verified_evidence_hashes is not None:
            verified = (
                art_id in verified_evidence_hashes
                and verified_evidence_hashes[art_id] == content_hash
            )
        else:
            verified = bool(content_hash)
        index[art_id] = {
            "artifact_id": art_id,
            "content_hash": str(content_hash) if content_hash is not None else None,
            "artifact_type": str(ev.get("artifact_type")) if ev.get("artifact_type") else None,
            "verified": verified,
        }
    return index


def _merge_evidence_refs(
    raw_items: Iterable[dict[str, Any]],
    index: dict[str, dict[str, Any]],
    *,
    check_id: str | None = None,
    attempt_id: str | None = None,
    target: dict[str, EvidenceRef],
) -> None:
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        art_id = str(item.get("artifact_id") or "").strip()
        if not art_id:
            continue
        indexed = index.get(art_id)
        content_hash = (
            (indexed["content_hash"] if indexed else None)
            or item.get("content_hash")
            or item.get("sha256")
        )
        art_type = (
            (indexed["artifact_type"] if indexed else None)
            or item.get("artifact_type")
        )
        verified = indexed["verified"] if indexed is not None else False
        if art_id not in target:
            target[art_id] = EvidenceRef(
                artifact_id=art_id,
                content_hash=str(content_hash) if content_hash is not None else None,
                artifact_type=str(art_type) if art_type else None,
                check_id=check_id,
                attempt_id=attempt_id,
                verified=verified,
            )


def build_triage_report(
    report_dict: dict[str, Any],
    *,
    verified_evidence_hashes: dict[str, str] | None = None,
) -> TriageReport:
    """Deterministically cluster cascading failures and emit per-bug cards (AI-free)."""
    run_id = str(report_dict.get("run_id") or "unknown")
    ev_index = _index_verified_evidence(report_dict, verified_evidence_hashes)
    checks_by_id: dict[str, dict[str, Any]] = {}
    non_passing_checks: list[dict[str, Any]] = []
    for chk in report_dict.get("checks") or []:
        if not isinstance(chk, dict):
            continue
        cid = str(chk.get("check_id") or "")
        if cid:
            checks_by_id[cid] = chk
        if chk.get("status") in _NON_PASSING_STATUSES:
            non_passing_checks.append(chk)

    clusters_acc: dict[str, dict[str, Any]] = {}
    covered_check_ids: set[str] = set()
    findings = [f for f in (report_dict.get("findings") or []) if isinstance(f, dict)]

    def _add_to_cluster(
        *,
        category: TriageCategory,
        signature: str,
        title: str,
        confidence: Literal["high", "medium", "low"],
        is_shared: bool,
        severity: str,
        status: str,
        check_id: str | None,
        check_key: str | None,
        domain: str,
        finding_index: int | None,
        expected: str | None,
        actual: str | None,
        repro_command: str | None,
        file_path: str | None,
        line: int | None,
        rule_id: str | None,
        advisory_id: str | None,
        package_name: str | None,
        raw_evidence: Iterable[dict[str, Any]],
    ) -> None:
        entry = clusters_acc.get(signature)
        if entry is None:
            entry = {
                "category": category,
                "signature": signature,
                "title": title,
                "confidence": confidence,
                "is_shared_infrastructure": is_shared,
                "severity": severity if severity in _SEVERITY_RANK else "unknown",
                "status": status,
                "check_ids": set(),
                "check_keys": set(),
                "domains": set(),
                "finding_indices": [],
                "evidence_map": {},
                "expected": expected,
                "actual": actual,
                "repro_commands": [],
                "file_path": file_path,
                "line": line,
                "rule_id": rule_id,
                "advisory_id": advisory_id,
                "package_name": package_name,
            }
            clusters_acc[signature] = entry
        else:
            _status_rank = {
                "Failed": 5,
                "Error": 4,
                "Blocked": 3,
                "Flaky": 2,
                "Inconclusive": 1,
            }
            if _status_rank.get(status, 0) > _status_rank.get(entry["status"], 0):
                entry["status"] = status
            entry["severity"] = _best_severity(entry["severity"], severity)
            if is_shared:
                entry["is_shared_infrastructure"] = True
            if not entry["expected"] and expected:
                entry["expected"] = expected
            if not entry["actual"] and actual:
                entry["actual"] = actual
            if not entry["file_path"] and file_path:
                entry["file_path"] = file_path
            if entry["line"] is None and line is not None:
                entry["line"] = line
            if not entry["rule_id"] and rule_id:
                entry["rule_id"] = rule_id
            if not entry["advisory_id"] and advisory_id:
                entry["advisory_id"] = advisory_id
            if not entry["package_name"] and package_name:
                entry["package_name"] = package_name

        if check_id:
            entry["check_ids"].add(check_id)
            covered_check_ids.add(check_id)
        if check_key:
            entry["check_keys"].add(check_key)
        if domain and domain != "unknown":
            entry["domains"].add(domain)
        if finding_index is not None:
            entry["finding_indices"].append(finding_index)
        if repro_command and repro_command not in entry["repro_commands"]:
            entry["repro_commands"].append(repro_command)

        _merge_evidence_refs(raw_evidence, ev_index, check_id=check_id, target=entry["evidence_map"])
        if check_id and check_id in checks_by_id:
            for att in checks_by_id[check_id].get("attempts") or []:
                if isinstance(att, dict):
                    _merge_evidence_refs(
                        att.get("evidence") or [],
                        ev_index,
                        check_id=check_id,
                        attempt_id=att.get("attempt_id"),
                        target=entry["evidence_map"],
                    )

    for idx, finding in enumerate(findings):
        check_id = str(finding.get("check_id") or "") or None
        chk = checks_by_id.get(check_id) if check_id else None
        domain = str(
            (chk.get("domain") or chk.get("test_type"))
            if chk
            else ("security" if finding.get("kind") == "security_finding" else "unknown")
        )
        check_key = str(chk.get("check_key") or chk.get("capability_id") or "") if chk else None
        title = str(finding.get("title") or "Untitled finding")
        actual = str(finding.get("actual") or "")
        kind = str(finding.get("kind") or "test_failure")
        status = str(finding.get("status") or "Failed")
        cat, sig, c_title, conf, is_shared = _classify_item(
            kind=kind,
            status=status,
            title=title,
            actual=actual,
            domain=domain,
            rule_id=finding.get("rule_id"),
            advisory_id=finding.get("advisory_id"),
            package_name=finding.get("package_name"),
            file_path=finding.get("file_path"),
        )
        sev = (
            "high"
            if (is_shared and str(finding.get("severity") or "unknown") == "unknown")
            else str(finding.get("severity") or "medium")
        )
        _add_to_cluster(
            category=cat,
            signature=sig,
            title=c_title,
            confidence=conf,
            is_shared=is_shared,
            severity=sev,
            status=status,
            check_id=check_id,
            check_key=check_key,
            domain=domain,
            finding_index=idx,
            expected=finding.get("expected"),
            actual=actual or None,
            repro_command=finding.get("reproduction_command"),
            file_path=finding.get("file_path"),
            line=finding.get("line"),
            rule_id=finding.get("rule_id"),
            advisory_id=finding.get("advisory_id"),
            package_name=finding.get("package_name"),
            raw_evidence=finding.get("evidence") or [],
        )

    extra_check_signals = 0
    for chk in non_passing_checks:
        check_id = str(chk.get("check_id") or chk.get("check_key") or "") or None
        if check_id and check_id in covered_check_ids:
            continue
        extra_check_signals += 1
        domain = str(chk.get("domain") or chk.get("test_type") or "unknown")
        check_key = str(chk.get("check_key") or chk.get("capability_id") or "") or None
        status = str(chk.get("status") or "Failed")
        reason = str(chk.get("reason") or "")
        title = str(chk.get("capability_id") or check_key or "check failure")
        kind = "execution_error" if status in ("Error", "Blocked") else (
            "flaky_result" if status == "Flaky" else "test_failure"
        )
        cat, sig, c_title, conf, is_shared = _classify_item(
            kind=kind,
            status=status,
            title=title,
            actual=reason,
            domain=domain,
        )
        sev = "high" if (status in ("Failed", "Error") or is_shared) else "medium"
        _add_to_cluster(
            category=cat,
            signature=sig,
            title=c_title,
            confidence=conf,
            is_shared=is_shared,
            severity=sev,
            status=status,
            check_id=check_id,
            check_key=check_key,
            domain=domain,
            finding_index=None,
            expected=f"Check '{title}' completes with status Passed",
            actual=reason or f"Status {status}",
            repro_command=f"asta rerun --run-id {run_id}",
            file_path=None,
            line=None,
            rule_id=None,
            advisory_id=None,
            package_name=None,
            raw_evidence=[],
        )

    clusters: list[RootCauseCluster] = []
    bug_cards: list[BugCard] = []

    ordered_entries = sorted(
        clusters_acc.values(),
        key=lambda e: (_SEVERITY_RANK.get(e["severity"], 5), e["category"], e["signature"]),
    )
    for entry in ordered_entries:
        cluster_id = _stable_id("rc", f"{run_id}|{entry['signature']}")
        bug_id = _stable_id("bug", f"{run_id}|{entry['signature']}")
        ev_refs = sorted(entry["evidence_map"].values(), key=lambda r: r.artifact_id)
        check_ids_sorted = sorted(entry["check_ids"])
        check_keys_sorted = sorted(entry["check_keys"])
        domains_sorted = sorted(entry["domains"])
        finding_indices_sorted = sorted(entry["finding_indices"])
        primary_repro = entry["repro_commands"][0] if entry["repro_commands"] else None

        clusters.append(
            RootCauseCluster(
                cluster_id=cluster_id,
                category=entry["category"],
                title=entry["title"],
                signature=entry["signature"],
                severity=entry["severity"],
                confidence=entry["confidence"],
                is_shared_infrastructure=entry["is_shared_infrastructure"],
                check_ids=check_ids_sorted,
                check_keys=check_keys_sorted,
                domains=domains_sorted,
                finding_indices=finding_indices_sorted,
                evidence_refs=ev_refs,
                primary_repro_command=primary_repro,
            )
        )

        repro_steps: list[str] = []
        if primary_repro:
            repro_steps.append(f"Run `{primary_repro}`")
        else:
            repro_steps.append(f"Inspect run `{run_id}` with `asta report --run-id {run_id} --replay`")
        if entry["file_path"]:
            loc_str = (
                f"{entry['file_path']}:{entry['line']}"
                if entry["line"] is not None
                else entry["file_path"]
            )
            repro_steps.append(f"Inspect affected location `{loc_str}`")
        if check_keys_sorted:
            repro_steps.append(f"Affected check(s): {', '.join(check_keys_sorted[:8])}")
        if ev_refs:
            repro_steps.append(
                f"Verify {len(ev_refs)} linked evidence artifact(s) in report evidence store"
            )

        integrity_ok = all(ref.verified for ref in ev_refs)
        bug_cards.append(
            BugCard(
                bug_id=bug_id,
                cluster_id=cluster_id,
                title=entry["title"],
                category=entry["category"],
                severity=entry["severity"],
                status=entry["status"],
                affected_checks=check_ids_sorted or check_keys_sorted,
                affected_domains=domains_sorted,
                reproduction_steps=repro_steps,
                expected=entry["expected"],
                actual=entry["actual"],
                file_path=entry["file_path"],
                line=entry["line"],
                rule_id=entry["rule_id"],
                advisory_id=entry["advisory_id"],
                package_name=entry["package_name"],
                evidence_refs=ev_refs,
                evidence_integrity_ok=integrity_ok,
            )
        )

    total_signals = len(findings) + extra_check_signals
    dedup_count = max(0, total_signals - len(clusters))
    return TriageReport(
        run_id=run_id,
        total_findings=len(findings),
        total_non_passing_checks=len(non_passing_checks),
        cluster_count=len(clusters),
        deduplicated_count=dedup_count,
        clusters=clusters,
        bug_cards=bug_cards,
    )


def explain_triage_with_ai(
    triage_report: TriageReport,
    report_dict: dict[str, Any],
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> TriageReport:
    """Attach strictly evidence-cited AI explanations to clusters & bug cards (ASTA-306).

    Any AI summary that omits citations OR cites even one nonexistent/unverified
    evidence ID is **rejected and omitted** so hallucinations never enter BugCards.
    """
    if not ai_enabled or llm_client is None or not triage_report.clusters:
        return triage_report

    # Map each cluster_id to its unique verified evidence ID set (artifacts + check IDs only).
    allowed_by_cluster: dict[str, set[str]] = {}
    prompt_clusters: list[dict[str, Any]] = []
    for cluster in triage_report.clusters:
        allowed_ids = {
            *(ref.artifact_id for ref in cluster.evidence_refs if ref.verified),
            *(cid for cid in cluster.check_ids if cid),
        }
        allowed_by_cluster[cluster.cluster_id] = allowed_ids
        prompt_clusters.append(
            {
                "cluster_id": cluster.cluster_id,
                "category": cluster.category,
                "title": cluster.title,
                "severity": cluster.severity,
                "domains": cluster.domains,
                "check_count": len(cluster.check_ids),
                "allowed_evidence_ids": sorted(allowed_ids),
            }
        )

    spec = build_triage_explain_prompts(triage_clusters=prompt_clusters)
    try:
        result = llm_client.generate_structured(
            task=AITask.REPORT_DIAGNOSE,
            system_prompt=spec.system_prompt,
            user_prompt=spec.user_prompt,
            response_model=TriageExplanationPayload,
            untrusted_context=spec.untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )
        parsed = result.parsed
        if not isinstance(parsed, TriageExplanationPayload):
            parsed = TriageExplanationPayload.model_validate(parsed)
        model_name = str(getattr(result, "model", "") or parsed.model or "")
    except Exception as exc:
        logger.warning("AI triage explanation unavailable (%s); keeping deterministic bug cards.", exc)
        return triage_report

    accepted: dict[str, TriageAIExplanation] = {}
    rejected = 0
    reject_reasons: dict[str, int] = {}
    for item in parsed.cluster_explanations:
        if item.cluster_id in accepted:
            rejected += 1
            reject_reasons["duplicate_cluster"] = reject_reasons.get("duplicate_cluster", 0) + 1
            continue
        allowed_ids = allowed_by_cluster.get(item.cluster_id)
        if allowed_ids is None:
            rejected += 1
            reject_reasons["unknown_cluster"] = reject_reasons.get("unknown_cluster", 0) + 1
            continue
        cited = [cid.strip() for cid in item.cited_evidence_ids if isinstance(cid, str) and cid.strip()]
        if not cited:
            rejected += 1
            reject_reasons["missing_citations"] = reject_reasons.get("missing_citations", 0) + 1
            continue
        if any(cid not in allowed_ids for cid in cited):
            rejected += 1
            reject_reasons["unverified_citation"] = reject_reasons.get("unverified_citation", 0) + 1
            continue
        accepted[item.cluster_id] = TriageAIExplanation(
            inferred=True,
            advisory_only=True,
            confidence=item.confidence,
            summary=item.summary,
            likely_root_cause=item.likely_root_cause,
            recommended_fix_hint=item.recommended_fix_hint,
            cited_evidence_ids=list(dict.fromkeys(cited)),
            model=model_name,
        )
    if rejected:
        logger.warning(
            "Rejected %d AI triage explanation(s): %s", rejected, reject_reasons
        )

    updated_clusters = [
        c.model_copy(update={"ai_explanation": accepted[c.cluster_id]})
        if c.cluster_id in accepted
        else c
        for c in triage_report.clusters
    ]
    updated_cards = [
        card.model_copy(update={"ai_explanation": accepted[card.cluster_id]})
        if card.cluster_id in accepted
        else card
        for card in triage_report.bug_cards
    ]
    return triage_report.model_copy(
        update={
            "clusters": updated_clusters,
            "bug_cards": updated_cards,
            "rejected_ai_explanations": triage_report.rejected_ai_explanations + rejected,
        }
    )


def _md_line(text: Any) -> str:
    """Neutralize raw HTML and line breaks inside Markdown list/heading text."""
    return (
        str(text)
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _md_cell(text: Any) -> str:
    """Neutralize raw HTML, line breaks, and pipes inside Markdown table cells."""
    return _md_line(text).replace("|", "\\|")


def render_bug_card_markdown(card: BugCard) -> str:
    """Render one standalone GitHub/Jira-ready Markdown issue card."""
    lines = [
        f"# [{_md_line(card.severity.upper())}] {_md_line(card.title)}",
        "",
        f"- **Bug ID:** `{_md_line(card.bug_id)}`",
        f"- **Cluster ID:** `{_md_line(card.cluster_id)}`",
        f"- **Category:** `{_md_line(card.category)}`",
        f"- **Status:** `{_md_line(card.status)}`",
        f"- **Domains:** {_md_line(', '.join(card.affected_domains) or 'unknown')}",
        f"- **Evidence Integrity:** `{'verified' if card.evidence_integrity_ok else 'incomplete'}`",
    ]
    if card.rule_id:
        lines.append(f"- **Rule ID:** `{_md_line(card.rule_id)}`")
    if card.advisory_id:
        lines.append(f"- **Advisory ID:** `{_md_line(card.advisory_id)}`")
    if card.package_name:
        lines.append(f"- **Package:** `{_md_line(card.package_name)}`")
    if card.file_path:
        loc = f"{card.file_path}:{card.line}" if card.line is not None else card.file_path
        lines.append(f"- **Location:** `{_md_line(loc)}`")

    lines.extend(["", "## Expected vs. Actual", ""])
    lines.append(f"- **Expected:** {_md_line(card.expected or 'not recorded')}")
    lines.append(f"- **Actual:** {_md_line(card.actual or 'not recorded')}")

    lines.extend(["", "## Reproduction Steps", ""])
    for idx, step in enumerate(card.reproduction_steps, start=1):
        lines.append(f"{idx}. {_md_line(step)}")

    lines.extend(["", "## Linked Evidence", ""])
    if card.evidence_refs:
        for ref in card.evidence_refs:
            digest = ref.content_hash or "unhashed"
            kind = ref.artifact_type or "artifact"
            status_tag = "verified" if ref.verified else "unverified"
            lines.append(
                f"- `{_md_line(ref.artifact_id)}` ({_md_line(kind)}, sha256=`{_md_line(digest)}`, {status_tag})"
            )
    else:
        lines.append("- No linked artifact evidence.")

    if card.ai_explanation is not None:
        exp = card.ai_explanation
        lines.extend(
            [
                "",
                "## AI Explanation (Inferred — Non-Authoritative)",
                "",
                f"> Advisory only (`inferred=true`, confidence=`{exp.confidence:.2f}`, model=`{_md_line(exp.model or 'configured-model')}`).",
                "",
                f"- **Summary:** {_md_line(exp.summary)}",
                f"- **Likely Root Cause:** {_md_line(exp.likely_root_cause)}",
            ]
        )
        if exp.recommended_fix_hint:
            lines.append(f"- **Fix Hint:** {_md_line(exp.recommended_fix_hint)}")
        lines.append(
            f"- **Cited Evidence IDs:** {', '.join(f'`{_md_line(eid)}`' for eid in exp.cited_evidence_ids)}"
        )

    return "\n".join(lines) + "\n"


def render_bug_cards_index_markdown(triage: TriageReport) -> str:
    """Render an index Markdown document summarizing all triage clusters and bug cards."""
    lines = [
        f"# Bug Cards & Root-Cause Triage — `{_md_line(triage.run_id)}`",
        "",
        f"- **Clusters:** {triage.cluster_count}",
        f"- **Total Findings:** {triage.total_findings}",
        f"- **Deduplicated Symptoms:** {triage.deduplicated_count}",
        "",
    ]
    if not triage.bug_cards:
        lines.append("No bug cards were generated for this run.")
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            "| Bug ID | Severity | Category | Title | Checks | Evidence |",
            "| :--- | :--- | :--- | :--- | ---: | ---: |",
        ]
    )
    for card in triage.bug_cards:
        lines.append(
            f"| `{_md_cell(card.bug_id)}` | {_md_cell(card.severity)} | `{_md_cell(card.category)}` | "
            f"{_md_cell(card.title)} | {len(card.affected_checks)} | {len(card.evidence_refs)} |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"


__all__ = [
    "TriageCategory",
    "EvidenceRef",
    "TriageAIExplanation",
    "RootCauseCluster",
    "BugCard",
    "TriageReport",
    "build_triage_report",
    "explain_triage_with_ai",
    "render_bug_card_markdown",
    "render_bug_cards_index_markdown",
]
