"""Orchestration for G3 codegen: approved cases -> generated bundle.

Generation writes only under ``.asta/projects/<id>/codegen/``; the
target repo is touched only by the approval-bound apply step (step 5).
Review status is preserved across regeneration when a case's oracle
fingerprint and generated code are unchanged.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from asta.cases.models import TestCase
from asta.cases.storage import load_cases
from asta.codegen.concretize import concretize_case
from asta.codegen.models import (
    CodegenBundle,
    Concretization,
    DeclinedCase,
    GeneratedFile,
    GeneratedTest,
    sha256_text,
)
from asta.codegen.storage import load_codegen, save_codegen
from asta.codegen.templates import (
    render_ai_file,
    render_file,
    target_file_for,
    test_name_for,
)
from asta.understand.models import CodeIndex
from asta.understand.storage import load_index


def case_bundle_hash(cases: list[TestCase]) -> str:
    payload = sorted((c.id, c.oracle_fingerprint()) for c in cases)
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def build_codegen_bundle(
    cases: list[TestCase],
    index: CodeIndex | None,
    *,
    project_id: str | None = None,
    previous: CodegenBundle | None = None,
    ai_blocks: dict[str, str] | None = None,
    ai_notices: list[str] | None = None,
) -> CodegenBundle:
    """Build a bundle from approved cases (pure; no I/O).

    ``ai_blocks`` maps case_id -> validated AI code (step 3) for cases
    templates declined; those tests are labelled generator='ai' and
    written to a sibling ``_ai.py`` file.
    """
    approved = [c for c in cases if c.status == "approved"]
    items_by_file: dict[str, list[tuple[TestCase, Concretization, GeneratedTest]]] = {}
    declined: list[DeclinedCase] = []
    tests: list[GeneratedTest] = []
    for case in sorted(approved, key=lambda c: c.id):
        conc = concretize_case(case, index)
        ai_code = (ai_blocks or {}).get(case.id)
        if not conc.concretizable and not ai_code:
            declined.append(
                DeclinedCase(case_id=case.id, reason=conc.decline_reason or "declined")
            )
            continue
        target = target_file_for(case, index, conc.source_file)
        if ai_code:
            target = target.removesuffix(".py") + "_ai.py"
        test = GeneratedTest(
            case_id=case.id,
            # Oracle fingerprint (signature + expected provenance), so an
            # expected-result edit marks this test stale in step 4.
            case_signature=case.oracle_fingerprint(),
            use_case_id=case.use_case_id,
            title=case.title,
            type=case.type,
            target_file=target,
            test_name=test_name_for(case),
            generator="ai" if ai_code else "template",
            assertion_strength=conc.assertion_strength,
            expected_source=case.expected_source,
            concrete_inputs=conc.concrete_inputs(),
            assertions=conc.assertions,
        )
        if ai_code:
            test.code = ai_code if ai_code.endswith("\n") else ai_code + "\n"
            test.content_hash = sha256_text(test.code)
        tests.append(test)
        items_by_file.setdefault(target, []).append((case, conc, test))

    files = []
    for target in sorted(items_by_file):
        items = items_by_file[target]
        if items[0][2].generator == "ai":
            files.append(render_ai_file(items))
        else:
            files.append(render_file(items, index))

    # Preserve review status for unchanged case+code; changed code is a
    # fresh proposal (staleness of a stored bundle is detected in step 4
    # by comparing case_signature against current cases). The *file*
    # hash must match too: a header-only change (e.g. pytestmark) does
    # not change any test block hash, but the applied file on the old
    # branch no longer matches what would be written now — keeping
    # "applied" there dead-ends approve/apply. Likewise "applied"
    # without an applied-branch record is a stale state (branch
    # deleted / record voided by a content change) and demotes to a
    # fresh proposal needing re-approve + re-apply.
    if previous is not None:
        prev_by_case = {t.case_id: t for t in previous.tests}
        prev_file_hashes = {f.path: f.hash for f in previous.files}
        new_file_hashes = {f.path: f.hash for f in files}
        for test in tests:
            prev = prev_by_case.get(test.case_id)
            if (
                prev is not None
                and prev.case_signature == test.case_signature
                and prev.content_hash == test.content_hash
                and prev_file_hashes.get(test.target_file)
                == new_file_hashes.get(test.target_file)
                and prev.status in {"approved", "rejected", "applied"}
                and not (
                    prev.status == "applied" and not previous.applied_branch
                )
            ):
                test.status = prev.status

    notices: list[str] = list(ai_notices or [])
    weak = [t.case_id for t in tests if t.assertion_strength == "weak"]
    if weak:
        notices.append(
            f"{len(weak)} generated test(s) have weak (inferred) assertions: "
            f"{', '.join(weak)}. Confirm expected results with "
            "'asta cases --edit <id> --expected ... --confirm-expected' "
            "to strengthen them."
        )
    bundle = CodegenBundle(
        project_id=project_id,
        case_bundle_hash=case_bundle_hash(approved),
        index_hash=index.index_hash if index is not None else "",
        mode="ai_assisted" if ai_blocks else "deterministic",
        notices=notices,
        tests=sorted(tests, key=lambda t: t.case_id),
        files=files,
        declined=declined,
    )
    # Approval / applied records carry over only for byte-identical
    # content; any code change voids the hash-bound approval.
    if previous is not None and previous.content_hash() == bundle.content_hash():
        bundle.approved_hash = previous.approved_hash
        bundle.applied_branch = previous.applied_branch
        bundle.applied_commit = previous.applied_commit
        bundle.applied_base_branch = previous.applied_base_branch
        bundle.pr_url = previous.pr_url
    return bundle


def generate_codegen_bundle(
    workspace_path: Path,
    project: Any,
    *,
    llm_client: Any = None,
    confirm_remote_cb: Any = None,
    project_path: Path | None = None,
) -> CodegenBundle:
    """Generate + persist a codegen bundle for a project.

    Deterministic templates first; with ``llm_client`` set, cases
    templates decline are offered to AI generation (step 3) and the
    bundle is labelled ``ai_assisted`` only if a block was accepted.
    """
    workspace_path = Path(workspace_path)
    project_id = str(project.id)
    case_bundle = load_cases(workspace_path, project_id)
    if case_bundle is None or not any(
        c.status == "approved" for c in case_bundle.cases
    ):
        raise ValueError(
            "No approved test cases. Run 'asta cases <project>' and approve "
            "cases with 'asta cases <project> --approve-all' first."
        )
    index = load_index(workspace_path, project_id)
    if index is None:
        raise ValueError(
            "No code index. Run 'asta understand <project>' first."
        )
    previous = load_codegen(workspace_path, project_id)
    ai_blocks: dict[str, str] = {}
    ai_notices: list[str] = []
    if llm_client is not None:
        from asta.codegen.ai_generate import generate_ai_blocks

        ai_blocks, ai_notices = generate_ai_blocks(
            case_bundle.cases, index, llm_client,
            confirm_remote_cb=confirm_remote_cb,
            project_path=project_path,
        )
    bundle = build_codegen_bundle(
        case_bundle.cases, index, project_id=project_id, previous=previous,
        ai_blocks=ai_blocks, ai_notices=ai_notices,
    )
    save_codegen(workspace_path, project_id, bundle)
    return bundle


# ---------------------------------------------------------------------------
# Review (step 4): operate on the stored bundle only — never regenerate,
# never call AI. Staleness is derived from the case oracle fingerprint.
# ---------------------------------------------------------------------------


def refresh_staleness(bundle: CodegenBundle, cases: list[TestCase]) -> bool:
    """Mark generated tests stale when their case changed; return changed.

    A test is fresh only while its case exists, is approved, is not
    itself stale, and its oracle fingerprint matches the fingerprint
    captured at generation. Rejected tests stay rejected.
    """
    by_id = {c.id: c for c in cases}
    changed = False
    for test in bundle.tests:
        case = by_id.get(test.case_id)
        fresh = (
            case is not None
            and case.status == "approved"
            and not case.stale
            and case.oracle_fingerprint() == test.case_signature
        )
        if not fresh and test.status in {"proposed", "approved", "applied"}:
            if test.status == "approved":
                bundle.approved_hash = None
            test.status = "stale"
            changed = True
        elif fresh and test.status == "stale":
            # Case matches again: needs fresh review, approval not restored.
            test.status = "proposed"
            changed = True
    return changed


def load_review_bundle(workspace_path: Path, project_id: str) -> CodegenBundle:
    """Load the stored bundle, refreshing (and persisting) staleness."""
    workspace_path = Path(workspace_path)
    bundle = load_codegen(workspace_path, project_id)
    if bundle is None:
        raise ValueError(
            "No generated tests yet. Run 'asta codegen <project>' first "
            "(approved test cases required)."
        )
    case_bundle = load_cases(workspace_path, project_id)
    if case_bundle is not None and refresh_staleness(bundle, case_bundle.cases):
        save_codegen(workspace_path, project_id, bundle)
    return bundle


def set_generated_status(
    workspace_path: Path, project_id: str, case_id: str, status: str
) -> CodegenBundle:
    """Approve/reject one generated test; approval binds to content hash."""
    if status not in {"approved", "rejected"}:
        raise ValueError(f"Unsupported generated-test status: {status}")
    bundle = load_review_bundle(workspace_path, project_id)
    for test in bundle.tests:
        if test.case_id == case_id:
            if status == "approved" and test.status == "stale":
                raise ValueError(
                    f"Generated test for {case_id} is stale (case changed "
                    "since generation). Regenerate with 'asta codegen "
                    "<project>' and review again."
                )
            test.status = status  # type: ignore[assignment]
            if status == "approved":
                bundle.approved_hash = bundle.content_hash()
            elif not any(t.status == "approved" for t in bundle.tests):
                bundle.approved_hash = None
            save_codegen(Path(workspace_path), project_id, bundle)
            return bundle
    declined = next((d for d in bundle.declined if d.case_id == case_id), None)
    if declined is not None:
        raise ValueError(
            f"No generated test for {case_id}: declined — {declined.reason}"
        )
    raise ValueError(f"Generated test for '{case_id}' not found.")


def approve_all_generated(workspace_path: Path, project_id: str) -> CodegenBundle:
    """Approve every proposed generated test (rejected/stale untouched).

    Stale-applied tests — marked applied but with no applied-branch
    record, or content changed since the approval that was applied —
    are re-approved too, so ``--apply`` can write the current content
    on a new branch instead of dead-ending.
    """
    bundle = load_review_bundle(workspace_path, project_id)
    stale_applied = [
        t for t in bundle.tests
        if t.status == "applied"
        and (
            not bundle.applied_branch
            or bundle.approved_hash != bundle.content_hash()
        )
    ]
    approvable = [
        t for t in bundle.tests if t.status == "proposed"
    ] + stale_applied
    already = [
        t for t in bundle.tests
        if t.status == "approved"
        or (t.status == "applied" and t not in stale_applied)
    ]
    if not approvable and not already:
        raise ValueError(
            "No generated tests awaiting approval "
            "(all rejected or stale; regenerate after fixing cases)."
        )
    for test in approvable:
        test.status = "approved"
    # (Re-)bind approval to the exact current content hash.
    bundle.approved_hash = bundle.content_hash()
    save_codegen(Path(workspace_path), project_id, bundle)
    return bundle


def _ai_body(code: str) -> str:
    """AI block as it appears in its file (imports hoisted out)."""
    lines = []
    for line in code.splitlines():
        stripped = line.strip()
        if line[:1] not in {" ", "\t"} and (
            stripped.startswith(("import ", "from "))
            or stripped.startswith("sys.path.insert(")
        ):
            continue
        lines.append(line)
    return "\n".join(lines).strip("\n")


def selected_files(
    bundle: CodegenBundle, statuses: set[str]
) -> list[GeneratedFile]:
    """Files containing only tests in ``statuses``, exact reviewed code.

    Subset files are produced by removing the unselected test blocks
    from the stored file text, so approved code is byte-identical to
    what was reviewed (no re-render, no regeneration).
    """
    tests_by_id = {t.case_id: t for t in bundle.tests}
    out: list[GeneratedFile] = []
    for gen_file in bundle.files:
        selected = [
            tests_by_id[cid]
            for cid in gen_file.case_ids
            if cid in tests_by_id and tests_by_id[cid].status in statuses
        ]
        if not selected:
            continue
        if len(selected) == len(gen_file.case_ids):
            out.append(gen_file.model_copy(deep=True))
            continue
        content = gen_file.content
        selected_ids = {t.case_id for t in selected}
        for cid in gen_file.case_ids:
            if cid in selected_ids or cid not in tests_by_id:
                continue
            test = tests_by_id[cid]
            removed = False
            for block in (test.code.rstrip("\n"), _ai_body(test.code)):
                if block and block in content:
                    content = content.replace(block, "", 1)
                    removed = True
                    break
            if not removed:
                raise ValueError(
                    f"Cannot isolate approved tests in {gen_file.path}: "
                    f"block for {cid} not found; regenerate and re-review."
                )
        content = re.sub(r"\n{4,}", "\n\n\n", content)
        content = re.sub(
            r"^Cases: .*$",
            "Cases: " + ", ".join(t.case_id for t in selected),
            content,
            count=1,
            flags=re.MULTILINE,
        )
        if not content.endswith("\n"):
            content += "\n"
        out.append(
            GeneratedFile(
                path=gen_file.path,
                content=content,
                hash=sha256_text(content),
                case_ids=[t.case_id for t in selected],
            )
        )
    return out


def review_files(bundle: CodegenBundle) -> tuple[list[GeneratedFile], str]:
    """Files shown by --diff/--export and written by --apply.

    Once anything is approved/applied, the diff is exactly the apply
    set; before approval it previews all proposed tests.
    """
    if any(t.status in {"approved", "applied"} for t in bundle.tests):
        return selected_files(bundle, {"approved", "applied"}), "approved"
    return selected_files(bundle, {"proposed"}), "proposed (not yet approved)"


def bundle_diff(
    bundle: CodegenBundle, project_path: Path
) -> tuple[str, list[GeneratedFile], str]:
    """Unified diff of the review/apply set vs the target working tree."""
    files, label = review_files(bundle)
    project_path = Path(project_path)
    chunks: list[str] = []
    for gen_file in files:
        target = project_path / Path(*gen_file.path.split("/"))
        existing = ""
        if target.is_file():
            existing = target.read_text(encoding="utf-8", errors="replace")
        if existing == gen_file.content:
            continue
        old = existing if existing.endswith("\n") or not existing else existing + "\n"
        new = (
            gen_file.content
            if gen_file.content.endswith("\n")
            else gen_file.content + "\n"
        )
        chunks.extend(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile="/dev/null" if not existing else f"a/{gen_file.path}",
                tofile=f"b/{gen_file.path}",
            )
        )
    return "".join(chunks), files, label
