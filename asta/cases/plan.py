"""Case-plan composition (G2 step 5, G3 step 6): cases -> plan detail.

Approved cases are the primary plan the user reads; deterministic checks
are execution detail. With a codegen bundle, each approved/applied
generated test maps its case to an exact pytest node
(``file::test_name``) bound into the plan hash via the payload's
``generated`` mapping (node + file hash). Manual cases and cases whose
generated code is not applied yet are manual/pending with named
reasons — never silently dropped. Run results are keyed back to case
ids through the same node mapping (feeds G4 reporting).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.cases.models import TestCaseBundle

# Case type -> plan check test_types that can execute it.
CASE_TYPE_TO_CHECK_TYPES: dict[str, tuple[str, ...]] = {
    "unit": ("unit",),
    "integration": ("integration",),
    "api": ("api",),
    "system": ("system", "ui", "api"),
    "ui": ("ui",),
    "accessibility": ("accessibility",),
    "security": ("security",),
    "regression": ("unit", "integration", "api", "system", "ui", "regression"),
}
CATALOGUE_TYPES = frozenset(CASE_TYPE_TO_CHECK_TYPES)


def approved_cases(bundle: TestCaseBundle) -> list:
    return [c for c in bundle.cases if c.status == "approved"]


def generated_mapping(
    bundle: TestCaseBundle, codegen_bundle: Any | None,
    project_path: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """case_id -> generated node/file hash for approved/applied tests.

    Only fresh tests (case approved, oracle fingerprint unchanged) are
    bound; stale/rejected/proposed generated tests never enter a plan.
    ``file_hash`` is the hash of the approved/applied-only file content
    exactly as applied, so plan approval binds cases *and* their code.
    When ``project_path`` is given, an applied test whose file is not
    in the current checkout (applied branch not checked out / deleted)
    is marked ``not_present`` — never bound as an executable selector
    that would block the run.
    """
    if codegen_bundle is None:
        return {}
    from asta.codegen.service import selected_files

    cases_by_id = {c.id: c for c in bundle.cases}
    try:
        files = selected_files(codegen_bundle, {"approved", "applied"})
    except ValueError:
        files = []
    file_hashes = {f.path: f.hash for f in files}
    mapping: dict[str, dict[str, Any]] = {}
    for test in codegen_bundle.tests:
        if test.status not in {"approved", "applied"}:
            continue
        case = cases_by_id.get(test.case_id)
        if (
            case is None or case.status != "approved" or case.stale
            or case.oracle_fingerprint() != test.case_signature
        ):
            continue
        status = test.status
        present = True
        if status == "applied" and project_path is not None:
            present = (
                Path(project_path) / Path(*test.target_file.split("/"))
            ).is_file()
            if not present:
                status = "not_present"
        mapping[test.case_id] = {
            "node_id": test.node_id,
            "file": test.target_file,
            "file_hash": file_hashes.get(test.target_file, ""),
            "test_hash": test.content_hash,
            "status": status,
            "present": present,
            "applied_branch": getattr(codegen_bundle, "applied_branch", None),
            "assertion_strength": test.assertion_strength,
            "generator": test.generator,
        }
    return mapping


def case_plan_payload(
    bundle: TestCaseBundle, codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
) -> dict[str, Any]:
    """Hash-bound payload stored in plan provenance."""
    approved = approved_cases(bundle)
    if not approved:
        raise ValueError(
            "No approved test cases. Run 'asta cases <project>' and approve "
            "cases with 'asta cases <project> --approve-all' first."
        )
    return {
        "selection": bundle.selection.model_dump(),
        "case_ids": [c.id for c in approved],
        "cases": [
            {
                "id": c.id,
                "use_case_id": c.use_case_id,
                "title": c.title,
                "type": c.type,
                "level": c.level,
                "technique": c.technique,
                "execution": c.execution,
                "signature": c.signature(),
            }
            for c in approved
        ],
        "manual_case_ids": [c.id for c in approved if c.execution == "manual"],
        "rejected_case_ids": [
            c.id for c in bundle.cases if c.status == "rejected"
        ],
        # G3: case -> generated node + file hash (plan-hash bound).
        "generated": generated_mapping(bundle, codegen_bundle, project_path),
        # Cases codegen declined stay pending *with the reason*, so a
        # run summary never shows an unexplained pending case.
        "declined": (
            {d.case_id: d.reason for d in codegen_bundle.declined}
            if codegen_bundle is not None
            else {}
        ),
        "codegen_content_hash": (
            codegen_bundle.content_hash() if codegen_bundle is not None else None
        ),
    }


def scope_types_from_cases(
    bundle: TestCaseBundle, codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
) -> list[str]:
    types: list[str] = []
    for case in approved_cases(bundle):
        if case.execution == "automated" and case.type in CATALOGUE_TYPES:
            if case.type not in types:
                types.append(case.type)
    # Applied generated tests are pytest files executed by the unit
    # (pytest) check, whatever the case type (api cases included).
    generated = generated_mapping(bundle, codegen_bundle, project_path)
    if any(g["status"] == "applied" for g in generated.values()):
        if "unit" not in types:
            types.append("unit")
    return types


def _pytest_checks(included_checks: list[Any]) -> list[Any]:
    checks = [
        c for c in included_checks
        if getattr(c, "adapter_id", "") == "pytest_adapter"
        or str(getattr(c, "capability_id", "")).startswith("pytest_")
    ]
    # Prefer the unit pytest check: generated files are bound there.
    return sorted(
        checks,
        key=lambda c: (c.capability_id != "pytest_unit", c.capability_id),
    )


def map_cases_to_checks(
    bundle: TestCaseBundle,
    included_checks: list[Any],
    all_checks: list[Any] | None = None,
    codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
) -> dict[str, Any]:
    """Map each approved case to included checks / generated node.

    A case with an applied generated test maps to its exact node and
    the pytest check that will execute it. Approved-but-not-applied,
    proposed, stale, and declined generated tests are pending with the
    next action named. Without codegen, the G2 type mapping applies.
    """
    mapping: dict[str, list[str]] = {}
    reasons: dict[str, str] = {}
    manual: list[str] = []
    pending: list[str] = []
    generated = generated_mapping(bundle, codegen_bundle, project_path)
    generated_nodes = {cid: g["node_id"] for cid, g in generated.items()}
    gen_by_case = {}
    declined_by_case = {}
    if codegen_bundle is not None:
        gen_by_case = {t.case_id: t for t in codegen_bundle.tests}
        declined_by_case = {d.case_id: d.reason for d in codegen_bundle.declined}
    included_types = sorted({c.test_type for c in included_checks})
    for case in approved_cases(bundle):
        if case.execution == "manual":
            manual.append(case.id)
            mapping[case.id] = []
            reasons[case.id] = "manual checklist (never automated)"
            continue
        gen = generated.get(case.id)
        if gen is not None and gen["status"] == "not_present":
            mapping[case.id] = []
            pending.append(case.id)
            branch = gen.get("applied_branch")
            where = (
                f"applied on branch '{branch}' but not in the current "
                f"checkout; check out '{branch}'"
                if branch else
                "marked applied but the file is not in the current "
                "checkout (applied branch deleted?)"
            )
            reasons[case.id] = (
                f"pending — generated {gen['node_id']} {where}, or "
                "re-approve + re-apply with 'asta codegen <project> "
                "--approve-all' then '--apply', then re-plan"
            )
            continue
        if gen is not None and gen["status"] == "applied":
            checks = _pytest_checks(included_checks)
            mapping[case.id] = [c.capability_id for c in checks[:1]]
            if checks:
                reasons[case.id] = (
                    f"generated {gen['node_id']} -> {checks[0].capability_id}"
                )
            else:
                pending.append(case.id)
                reasons[case.id] = (
                    f"pending — generated {gen['node_id']} is applied but "
                    "no included pytest check in this plan (include the "
                    "unit type / pytest check to execute it)"
                )
            continue
        if gen is not None:  # approved, not applied
            mapping[case.id] = []
            pending.append(case.id)
            reasons[case.id] = (
                f"pending — generated {gen['node_id']} approved but not "
                "applied; run 'asta codegen <project> --apply' (or "
                "'--run' to preview in the sandbox)"
            )
            continue
        test = gen_by_case.get(case.id)
        if test is not None and test.status in {"proposed", "stale", "rejected"}:
            mapping[case.id] = []
            pending.append(case.id)
            action = {
                "proposed": "approve it with 'asta codegen <project> "
                            "--approve-all', then '--apply'",
                "stale": "case changed; regenerate with "
                         "'asta codegen <project>' and re-review",
                "rejected": "generated test rejected; regenerate or "
                            "re-approve in codegen review",
            }[test.status]
            reasons[case.id] = (
                f"pending — generated test {test.status} ({test.node_id}); "
                f"{action}"
            )
            continue
        if case.id in declined_by_case:
            mapping[case.id] = []
            pending.append(case.id)
            reasons[case.id] = (
                f"pending — codegen declined: {declined_by_case[case.id]}"
            )
            continue
        wanted = CASE_TYPE_TO_CHECK_TYPES.get(case.type, ())
        checks = [
            c.capability_id for c in included_checks if c.test_type in wanted
        ]
        mapping[case.id] = checks
        if checks:
            reasons[case.id] = (
                f"{case.type} case -> included {case.type} check(s)"
            )
        else:
            pending.append(case.id)
            blockers = [
                c for c in (all_checks or [])
                if c.test_type in wanted
                and getattr(c, "state", "") != "included"
            ]
            if blockers:
                detail = "; ".join(
                    f"{c.capability_id}: {c.state}"
                    + (f" ({c.reason})" if getattr(c, "reason", "") else "")
                    for c in blockers
                )
                reasons[case.id] = (
                    f"pending — no included {case.type} check in this plan; "
                    f"{detail}. Generate code with 'asta codegen <project>'."
                )
            else:
                reasons[case.id] = (
                    f"pending — no included {case.type} check in this plan "
                    f"(included check types: "
                    f"{', '.join(included_types) or 'none'}); "
                    "generate code with 'asta codegen <project>'."
                )
    return {
        "mapping": mapping,
        "reasons": reasons,
        "manual_case_ids": manual,
        "pending_case_ids": pending,
        "generated_nodes": generated_nodes,
        "generated": generated,
    }


def summarize_case_results(
    payload: dict[str, Any] | None, checks: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Key pytest results back to case ids via the generated node map.

    ``payload`` is the plan-provenance ``test_cases`` payload; ``checks``
    are run-summary check dicts (attempts -> adapter_output -> cases).
    Returns per-case status + counts, or None for non-case plans.
    """
    if not payload or not payload.get("case_ids"):
        return None
    generated: dict[str, Any] = payload.get("generated") or {}
    declined: dict[str, Any] = payload.get("declined") or {}
    manual = set(payload.get("manual_case_ids") or [])
    node_to_case = {
        g["node_id"]: cid for cid, g in generated.items() if g.get("node_id")
    }
    # test_name -> (case_id, node_id); generated names embed the case id.
    by_test_name = {
        node.rsplit("::", 1)[-1]: (cid, node)
        for node, cid in node_to_case.items()
    }
    found: dict[str, dict[str, Any]] = {}
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        pytest_cases: list[dict[str, Any]] = []
        for attempt in check.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            output = attempt.get("adapter_output")
            if isinstance(output, dict) and isinstance(output.get("cases"), list):
                pytest_cases = output["cases"]
        if not pytest_cases and isinstance(check.get("pytest_cases"), list):
            pytest_cases = check["pytest_cases"]
        for entry in pytest_cases:
            if not isinstance(entry, dict):
                continue
            hit = by_test_name.get(str(entry.get("name") or ""))
            if hit is None:
                continue
            case_id, node_id = hit
            found[case_id] = {
                "status": str(entry.get("outcome") or "error").lower(),
                "node_id": node_id,
                "check_id": check.get("capability_id") or check.get("check_id"),
                "message": str(entry.get("message") or "")[:500],
            }
    results: dict[str, dict[str, Any]] = {}
    counts = {
        "passed": 0, "failed": 0, "error": 0, "skipped": 0,
        "manual": 0, "pending": 0, "not_executed": 0,
    }
    for case_id in payload["case_ids"]:
        if case_id in manual:
            entry = {"status": "manual", "node_id": None}
        elif case_id in found:
            entry = found[case_id]
        elif case_id in generated and generated[case_id].get(
            "status"
        ) == "not_present":
            branch = generated[case_id].get("applied_branch")
            entry = {
                "status": "pending",
                "node_id": generated[case_id].get("node_id"),
                "message": (
                    "generated file not in current checkout"
                    + (f" (applied on branch '{branch}'; check it out)"
                       if branch else "")
                ),
            }
        elif case_id in generated:
            # Node was bound into the plan but absent from JUnit:
            # deselected (e.g. marker filter) or never collected.
            # Distinct from pending — this must not look like a case
            # that simply has no code yet.
            entry = {
                "status": "not_executed",
                "node_id": generated[case_id].get("node_id"),
                "message": (
                    "generated test not executed in this run "
                    "(deselected or not collected; check markers/"
                    "selectors)"
                ),
            }
        elif case_id in declined:
            entry = {
                "status": "pending",
                "node_id": None,
                "message": f"codegen declined: {declined[case_id]}",
            }
        else:
            entry = {
                "status": "pending",
                "node_id": None,
                "message": "no generated test bound in this plan",
            }
        results[case_id] = entry
        status = entry["status"] if entry["status"] in counts else "error"
        counts[status] += 1
    return {
        "results": results,
        "counts": counts,
        "node_to_case": node_to_case,
    }
