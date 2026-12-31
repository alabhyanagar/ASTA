"""Preview run (G3 step 6): execute generated tests before write-back.

Generated files are staged under ASTA's workspace
(``.asta/projects/<id>/codegen/preview/``) and executed through the
existing Docker sandbox diagnostic (the draft-heal pattern: read-only
source mount, network denied). Target code never runs on the host and
the target repo is never written; when Docker is unavailable the
preview is reported as not run, with the reason named.
"""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from asta.codegen.service import load_review_bundle, review_files
from asta.codegen.storage import codegen_dir


@dataclass
class PreviewResult:
    mode: str  # "sandbox" | "sandbox_unavailable"
    label: str
    exit_code: int
    files: list[str] = field(default_factory=list)
    case_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    stdout: str = ""
    stderr: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run_codegen_preview(
    workspace_path: Path,
    project: Any,
    *,
    timeout_seconds: int = 120,
    runner: Any = None,
) -> PreviewResult:
    """Run the review set (approved/applied, else proposed) in sandbox."""
    workspace_path = Path(workspace_path)
    bundle = load_review_bundle(workspace_path, str(project.id))
    files, label = review_files(bundle)
    if not files:
        raise ValueError(
            "No generated tests to preview (all rejected or stale; "
            "regenerate after fixing cases)."
        )
    selected_ids = {cid for f in files for cid in f.case_ids}
    tests = [t for t in bundle.tests if t.case_id in selected_ids]

    stage = codegen_dir(workspace_path, str(project.id)) / "preview"
    if stage.exists():
        shutil.rmtree(stage)
    for gen_file in files:
        dest = stage / Path(*gen_file.path.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(gen_file.content, encoding="utf-8")

    if runner is None:
        from asta.worker.runner import WorkerRunner

        runner = WorkerRunner(workspace_path)
    diag = runner.execute_draft_diagnostic(
        project=project,
        draft_dir=stage,
        draft_file_paths=[f.path for f in files],
        timeout_seconds=max(5, int(timeout_seconds)),
    )
    pending = {
        t.case_id: {"status": "pending", "node_id": t.node_id} for t in tests
    }
    if not diag.docker_ready:
        return PreviewResult(
            mode="sandbox_unavailable",
            label=(
                "Docker sandbox unavailable — preview not run "
                "(target code is never executed on the host)"
            ),
            exit_code=2,
            files=[f.path for f in files],
            case_results=pending,
            counts={"pending": len(pending)},
            error=diag.sandbox_error or "Docker worker unavailable",
        )
    output = diag.pytest_output
    if output is None:
        return PreviewResult(
            mode="sandbox",
            label=f"Docker sandbox preview ({label} set)",
            exit_code=2,
            files=[f.path for f in files],
            case_results=pending,
            counts={"pending": len(pending)},
            stdout=(diag.stdout or "")[-4000:],
            stderr=(diag.stderr or "")[-4000:],
            error=diag.sandbox_error or "Missing pytest execution output",
        )
    by_name = {
        str(c.get("name") or ""): c
        for c in output.cases
        if isinstance(c, dict)
    }
    case_results: dict[str, dict[str, Any]] = {}
    counts = {
        "passed": 0, "failed": 0, "error": 0, "skipped": 0,
        "pending": 0, "not_executed": 0,
    }
    for test in tests:
        entry = by_name.get(test.test_name)
        if entry is None:
            status = "not_executed"
            message = "not executed (deselected or collection error?)"
        else:
            status = str(entry.get("outcome") or "error").lower()
            message = str(entry.get("message") or "")[:500]
        case_results[test.case_id] = {
            "status": status,
            "node_id": test.node_id,
            "assertion_strength": test.assertion_strength,
            "message": message,
        }
        counts[status if status in counts else "error"] += 1
    exit_code = 0 if counts["passed"] == len(tests) and tests else 1
    return PreviewResult(
        mode="sandbox",
        label=f"Docker sandbox preview ({label} set)",
        exit_code=exit_code,
        files=[f.path for f in files],
        case_results=case_results,
        counts=counts,
        stdout=(diag.stdout or "")[-4000:],
        stderr=(diag.stderr or "")[-4000:],
    )
