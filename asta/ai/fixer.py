"""Opt-in branch-isolated application source fix engine (M3d, v1.8.0 — ASTA-307, ASTA-308).

Disabled by default: refuses to execute unless ``allow_source_fix=True`` is explicitly
passed. Clones/copies target source into an isolated temporary branch under
``.asta/fixes/<fix_id>/repo_copy`` (leaving the primary checkout and its ``.git/``
untouched), drafts minimal patches strictly for confirmed ``app_bug`` findings,
verifies impacted checks inside ``DockerSandbox`` against the patched branch copy,
and gates patch export strictly on passing regression proof.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asta.ai.prompts import SourceFixPayload, build_source_fix_prompts
from asta.ai.provider import AITask
from asta.ai.triage import BugCard, build_triage_report
from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity, SecretRedactor
from asta.models import Project
from asta.worker.runner import FixRegressionResult, WorkerRunner

logger = logging.getLogger(__name__)

_SKIP_COPY_DIRS = frozenset(
    {".git", ".asta", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
)
_PROTECTED_FILENAMES = frozenset({"asta.toml", "asta.yaml", "asta.json", ".env"})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class FixOutcome(StrEnum):
    """Terminal status for one opt-in branch-isolated fix attempt."""

    VERIFIED_READY = "verified_ready"
    OPT_IN_REQUIRED = "opt_in_required"
    NOT_FOUND = "not_found"
    NOT_APP_BUG = "not_app_bug"
    AI_DISABLED = "ai_disabled"
    PATCH_REJECTED = "patch_rejected"
    NO_CHANGES = "no_changes"
    DOCKER_UNAVAILABLE = "docker_unavailable"
    REGRESSION_FAILED = "regression_failed"


class FixExportBlockedError(RuntimeError):
    """Raised when attempting to export a patch that did not pass regression verification."""


class SourceFixConfig(BaseModel):
    """Configuration for opt-in branch-isolated source patching."""

    model_config = ConfigDict(extra="forbid")

    allow_source_fix: bool = False
    run_id: str | None = None
    bug_id: str | None = None
    selectors: list[str] = Field(default_factory=list)
    export_path: Path | None = None
    max_wall_clock_seconds: int = Field(default=180, ge=15, le=600)


class FixManifest(BaseModel):
    """Persisted metadata and regression proof under ``.asta/fixes/<fix_id>/``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    fix_id: str
    project_id: str
    source_run_id: str | None = None
    bug_id: str | None = None
    cluster_id: str | None = None
    branch_name: str | None = None
    repo_copy_dir: str | None = None
    patch_file: str | None = None
    outcome: FixOutcome
    modified_files: list[str] = Field(default_factory=list)
    rejected_files: list[str] = Field(default_factory=list)
    selectors_verified: list[str] = Field(default_factory=list)
    source_hash_before: str
    source_hash_after: str
    source_unchanged: bool = True
    original_failing_passed: bool = False
    regression_passed: bool = False
    export_allowed: bool = False
    exported_to: str | None = None
    unified_diff: str = ""
    diagnosis_summary: str = ""
    regression_stdout: str = ""
    regression_stderr: str = ""
    duration_seconds: float = 0.0
    message: str = ""
    created_at: str = Field(default_factory=_utc_now_iso)


def compute_source_tree_hash(root: Path) -> str:
    """Compute a deterministic SHA-256 digest of source files (excluding volatile/ignored dirs)."""
    root = Path(root).resolve()
    h = hashlib.sha256()
    if not root.is_dir():
        return h.hexdigest()
    entries: list[Path] = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in _SKIP_COPY_DIRS for part in rel.parts):
            continue
        entries.append(path)
    entries.sort(key=lambda p: p.relative_to(root).as_posix())
    for path in entries:
        rel_posix = path.relative_to(root).as_posix()
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(path.read_bytes()).digest())
        h.update(b"\n")
    return h.hexdigest()


def _is_test_or_protected_path(rel_posix: str) -> str | None:
    """Return rejection reason if ``rel_posix`` targets a test, config, or secret file."""
    lower = rel_posix.lower()
    parts = [p.lower() for p in Path(rel_posix).parts]
    name = Path(rel_posix).name.lower()
    if any(p in (".git", ".asta", ".venv", "venv", "node_modules") for p in parts):
        return f"Refusing to patch protected directory file: {rel_posix}"
    if name in _PROTECTED_FILENAMES or name.startswith(".env."):
        return f"Refusing to patch protected configuration/secret file: {rel_posix}"
    if (
        "tests" in parts
        or "test" in parts
        or "__tests__" in parts
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".spec." in lower
        or ".test." in lower
        or name == "conftest.py"
    ):
        return f"Refusing to modify test file during application source fix: {rel_posix}"
    return None


def _validate_patch_relpath(repo_copy: Path, raw_path: str) -> tuple[str | None, Path | None, str | None]:
    """Validate candidate patch relative path strictly stays inside ``repo_copy``."""
    norm = raw_path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ":" in norm.split("/")[0]:
        return None, None, f"Invalid absolute patch path: {raw_path}"
    if ".." in Path(norm).parts:
        return None, None, f"Path traversal blocked in patch path: {raw_path}"
    blocked = _is_test_or_protected_path(norm)
    if blocked:
        return None, None, blocked
    candidate = (repo_copy / norm)
    if candidate.is_symlink():
        return None, None, f"Symlink target blocked in patch path: {raw_path}"
    try:
        resolved = candidate.resolve()
        resolved.relative_to(repo_copy.resolve())
    except ValueError:
        return None, None, f"Patch path escapes isolated branch copy: {raw_path}"
    return norm, resolved, None


def _create_isolated_branch_copy(source_path: Path, dest_dir: Path, branch_name: str) -> None:
    """Copy source into ``dest_dir`` and initialize an isolated Git branch without touching source."""
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)

    def _ignore(directory: str, names: list[str]) -> list[str]:
        return [n for n in names if n in _SKIP_COPY_DIRS]

    shutil.copytree(source_path, dest_dir, ignore=_ignore, symlinks=False)

    # Best-effort local git branch inside the isolated copy only (never mutates primary repo).
    if shutil.which("git"):
        try:
            subprocess.run(
                ["git", "init", "-q"],
                cwd=str(dest_dir),
                check=False,
                capture_output=True,
                timeout=15,
            )
            subprocess.run(
                ["git", "checkout", "-q", "-b", branch_name],
                cwd=str(dest_dir),
                check=False,
                capture_output=True,
                timeout=15,
            )
        except Exception:
            pass


def _collect_candidate_source_files(repo_copy: Path, bug_card: BugCard) -> dict[str, str]:
    """Load bounded non-test application source files relevant to ``bug_card``."""
    collected: dict[str, str] = {}
    total_chars = 0
    max_total = 12000

    def _try_add(path: Path) -> None:
        nonlocal total_chars
        if total_chars >= max_total or path.is_symlink() or not path.is_file():
            return
        rel = path.relative_to(repo_copy).as_posix()
        if _is_test_or_protected_path(rel):
            return
        if path.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".java", ".cs"}:
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        if len(text) > 5000:
            text = text[:5000]
        if total_chars + len(text) > max_total:
            return
        collected[rel] = text
        total_chars += len(text)

    if bug_card.file_path:
        norm = bug_card.file_path.replace("\\", "/").lstrip("./")
        cand = repo_copy / norm
        if cand.exists() and cand.is_file():
            _try_add(cand)

    for path in sorted(repo_copy.rglob("*.py")):
        if len(collected) >= 6:
            break
        if any(part in _SKIP_COPY_DIRS for part in path.relative_to(repo_copy).parts):
            continue
        _try_add(path)
    return collected


def export_fix_patch(manifest: FixManifest, export_path: Path) -> Path:
    """Export a verified unified diff only when ``manifest.export_allowed`` is True (ASTA-308)."""
    if not manifest.export_allowed or not manifest.unified_diff.strip():
        raise FixExportBlockedError(
            f"Patch export blocked for fix '{manifest.fix_id}' "
            f"(outcome={manifest.outcome.value}, original_failing_passed={manifest.original_failing_passed}, "
            f"regression_passed={manifest.regression_passed})."
        )
    dest = Path(export_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    redacted, _ = SecretRedactor.redact_text(manifest.unified_diff)
    dest.write_text(redacted, encoding="utf-8", newline="\n")
    return dest


class SourceFixEngine:
    """Opt-in branch-isolated source patching with Docker regression gate."""

    def __init__(
        self,
        workspace_path: Path,
        *,
        regression_runner: Callable[..., FixRegressionResult] | None = None,
    ) -> None:
        self.workspace_path = Path(workspace_path)
        self._regression_runner = regression_runner

    def get_fixes_dir(self, fix_id: str | None = None) -> Path:
        base = self.workspace_path / ".asta" / "fixes"
        return base / fix_id if fix_id else base

    def _save_manifest(self, manifest: FixManifest) -> Path:
        fix_dir = self.get_fixes_dir(manifest.fix_id)
        fix_dir.mkdir(parents=True, exist_ok=True)
        out = fix_dir / "fix_manifest.json"
        out.write_text(manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n")
        return out

    def _select_run_and_bug_card(
        self, project: Project, *, run_id: str | None, bug_id: str | None
    ) -> tuple[dict[str, Any] | None, BugCard | None, str | None]:
        runs = [r for r in Project.get_runs(self.workspace_path) if r.get("project_id") == project.id]
        if not runs:
            return None, None, "No saved runs found for project."
        selected: dict[str, Any] | None = None
        if run_id:
            for r in reversed(runs):
                if r.get("run_id") == run_id or r.get("run_name") == run_id:
                    selected = r
                    break
            if selected is None:
                return None, None, f"Run '{run_id}' not found for project '{project.name}'."
        else:
            selected = runs[-1]

        triage = build_triage_report(selected)
        if not triage.bug_cards:
            return selected, None, f"Run '{selected.get('run_id')}' has no triaged bug cards."
        if bug_id:
            match = next(
                (b for b in triage.bug_cards if b.bug_id == bug_id or b.cluster_id == bug_id),
                None,
            )
            if match is None:
                return selected, None, f"Bug card '{bug_id}' not found in run '{selected.get('run_id')}'."
            return selected, match, None
        app_bug = next((b for b in triage.bug_cards if b.category == "app_bug"), None)
        return selected, (app_bug or triage.bug_cards[0]), None

    def propose_and_verify_fix(
        self,
        *,
        project: Project,
        config: SourceFixConfig,
        llm_client: Any = None,
        ai_enabled: bool = False,
        confirm_remote_cb: Callable[[Any], bool] | None = None,
    ) -> FixManifest:
        """Draft minimal source patch on an isolated branch copy and verify in Docker."""
        started = time.monotonic()
        fix_id = f"fix_{uuid.uuid4().hex[:12]}"
        source_path = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(source_path)

        # ASTA-307 hard opt-in gate: disabled by default.
        if not config.allow_source_fix:
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=config.run_id,
                bug_id=config.bug_id,
                outcome=FixOutcome.OPT_IN_REQUIRED,
                source_hash_before=source_hash_before,
                source_hash_after=source_hash_before,
                source_unchanged=True,
                duration_seconds=round(time.monotonic() - started, 3),
                message=(
                    "Source fix mode is disabled by default (ASTA-307). "
                    "Pass --allow-source-fix (or allow_source_fix=true) to opt in."
                ),
            )
            self._save_manifest(manifest)
            return manifest

        run_summary, bug_card, select_err = self._select_run_and_bug_card(
            project, run_id=config.run_id, bug_id=config.bug_id
        )
        if select_err or run_summary is None or bug_card is None:
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=config.run_id,
                bug_id=config.bug_id,
                outcome=FixOutcome.NOT_FOUND,
                source_hash_before=source_hash_before,
                source_hash_after=compute_source_tree_hash(source_path),
                duration_seconds=round(time.monotonic() - started, 3),
                message=select_err or "No bug card selected for source fix.",
            )
            self._save_manifest(manifest)
            return manifest

        source_run_id = str(run_summary.get("run_id") or "")
        if bug_card.category != "app_bug":
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=source_run_id,
                bug_id=bug_card.bug_id,
                cluster_id=bug_card.cluster_id,
                outcome=FixOutcome.NOT_APP_BUG,
                source_hash_before=source_hash_before,
                source_hash_after=compute_source_tree_hash(source_path),
                duration_seconds=round(time.monotonic() - started, 3),
                message=(
                    f"Bug '{bug_card.bug_id}' is categorized as '{bug_card.category}', not 'app_bug'. "
                    "Source fix mode only patches confirmed application bugs."
                ),
            )
            self._save_manifest(manifest)
            return manifest

        if not ai_enabled or llm_client is None:
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=source_run_id,
                bug_id=bug_card.bug_id,
                cluster_id=bug_card.cluster_id,
                outcome=FixOutcome.AI_DISABLED,
                source_hash_before=source_hash_before,
                source_hash_after=compute_source_tree_hash(source_path),
                duration_seconds=round(time.monotonic() - started, 3),
                message="AI patch generation is disabled or unconfigured; no source patch drafted.",
            )
            self._save_manifest(manifest)
            return manifest

        fix_dir = self.get_fixes_dir(fix_id)
        branch_name = f"asta-fix/{fix_id}"
        repo_copy = fix_dir / "repo_copy"
        _create_isolated_branch_copy(source_path, repo_copy, branch_name)

        source_files = _collect_candidate_source_files(repo_copy, bug_card)
        spec = build_source_fix_prompts(
            bug_card=bug_card.model_dump(),
            source_files=source_files,
            failure_excerpt=str(bug_card.actual or ""),
        )
        try:
            ai_res = llm_client.generate_structured(
                task=AITask.HEAL_ERROR,
                system_prompt=spec.system_prompt,
                user_prompt=spec.user_prompt,
                response_model=SourceFixPayload,
                untrusted_context=spec.untrusted_context,
                confirm_remote_cb=confirm_remote_cb,
            )
            parsed = ai_res.parsed
            if not isinstance(parsed, SourceFixPayload):
                parsed = SourceFixPayload.model_validate(parsed)
        except Exception as exc:
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=source_run_id,
                bug_id=bug_card.bug_id,
                cluster_id=bug_card.cluster_id,
                branch_name=branch_name,
                repo_copy_dir=str(repo_copy),
                outcome=FixOutcome.NO_CHANGES,
                source_hash_before=source_hash_before,
                source_hash_after=compute_source_tree_hash(source_path),
                duration_seconds=round(time.monotonic() - started, 3),
                message=f"Source patch generation failed cleanly: {exc}",
            )
            self._save_manifest(manifest)
            return manifest

        modified: list[str] = []
        rejected: list[str] = []
        diff_chunks: list[str] = []

        for patch in parsed.patches:
            norm_rel, target_file, err = _validate_patch_relpath(repo_copy, patch.path)
            if err or norm_rel is None or target_file is None:
                rejected.append(err or f"Rejected patch path: {patch.path}")
                continue
            original_text = (
                target_file.read_text(encoding="utf-8", errors="replace")
                if target_file.exists()
                else ""
            )
            if original_text == patch.content:
                continue
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(patch.content, encoding="utf-8", newline="\n")
            modified.append(norm_rel)
            diff_lines = difflib.unified_diff(
                original_text.splitlines(keepends=True),
                patch.content.splitlines(keepends=True),
                fromfile=f"a/{norm_rel}",
                tofile=f"b/{norm_rel}",
            )
            diff_chunks.append("".join(diff_lines))

        if rejected and not modified:
            source_hash_after = compute_source_tree_hash(source_path)
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=source_run_id,
                bug_id=bug_card.bug_id,
                cluster_id=bug_card.cluster_id,
                branch_name=branch_name,
                repo_copy_dir=str(repo_copy),
                outcome=FixOutcome.PATCH_REJECTED,
                rejected_files=rejected,
                source_hash_before=source_hash_before,
                source_hash_after=source_hash_after,
                source_unchanged=(source_hash_before == source_hash_after),
                diagnosis_summary=parsed.diagnosis_summary,
                duration_seconds=round(time.monotonic() - started, 3),
                message=f"All proposed patches rejected by safety guardrails: {'; '.join(rejected)}",
            )
            self._save_manifest(manifest)
            return manifest

        unified_diff = "\n".join(chunk for chunk in diff_chunks if chunk).strip()
        if unified_diff:
            unified_diff += "\n"
        redacted_diff, _ = SecretRedactor.redact_text(unified_diff)
        if not modified or not redacted_diff.strip():
            source_hash_after = compute_source_tree_hash(source_path)
            manifest = FixManifest(
                fix_id=fix_id,
                project_id=project.id,
                source_run_id=source_run_id,
                bug_id=bug_card.bug_id,
                cluster_id=bug_card.cluster_id,
                branch_name=branch_name,
                repo_copy_dir=str(repo_copy),
                outcome=FixOutcome.NO_CHANGES,
                rejected_files=rejected,
                source_hash_before=source_hash_before,
                source_hash_after=source_hash_after,
                source_unchanged=(source_hash_before == source_hash_after),
                diagnosis_summary=parsed.diagnosis_summary,
                duration_seconds=round(time.monotonic() - started, 3),
                message="No effective source file changes were proposed.",
            )
            self._save_manifest(manifest)
            return manifest

        patch_path = fix_dir / "patch.diff"
        patch_path.write_text(redacted_diff, encoding="utf-8", newline="\n")

        # Determine impacted selectors (explicit override or bug card / default tests dir).
        selectors = [s.strip() for s in config.selectors if s.strip()]
        if not selectors:
            if bug_card.file_path and (
                "test" in bug_card.file_path.lower() or bug_card.file_path.endswith("_test.py")
            ):
                selectors = [bug_card.file_path.replace("\\", "/")]
            elif (repo_copy / "tests").is_dir():
                selectors = ["tests"]
            else:
                selectors = ["."]

        # ASTA-308: run impacted checks inside DockerSandbox against isolated branch copy.
        if self._regression_runner is not None:
            reg_res = self._regression_runner(
                project=project,
                isolated_source_dir=repo_copy,
                selectors=selectors,
                timeout_seconds=config.max_wall_clock_seconds,
            )
        else:
            reg_res = WorkerRunner(self.workspace_path).execute_source_fix_regression(
                project=project,
                isolated_source_dir=repo_copy,
                selectors=selectors,
                timeout_seconds=config.max_wall_clock_seconds,
            )

        source_hash_after = compute_source_tree_hash(source_path)
        source_unchanged = source_hash_before == source_hash_after
        if not reg_res.docker_ready:
            outcome = FixOutcome.DOCKER_UNAVAILABLE
            orig_ok = False
            reg_ok = False
            msg = reg_res.sandbox_error or "Docker worker unavailable; patch export blocked."
        elif reg_res.passed and source_unchanged:
            outcome = FixOutcome.VERIFIED_READY
            orig_ok = True
            reg_ok = True
            msg = "Isolated regression gate passed in Docker; patch ready for review/export."
        else:
            outcome = FixOutcome.REGRESSION_FAILED
            orig_ok = False
            reg_ok = bool(reg_res.passed)
            msg = (
                "Primary checkout hash changed unexpectedly; export blocked."
                if not source_unchanged
                else (reg_res.sandbox_error or "Regression checks failed in Docker; patch export blocked.")
            )

        export_allowed = bool(
            outcome == FixOutcome.VERIFIED_READY and orig_ok and reg_ok and source_unchanged
        )
        manifest = FixManifest(
            fix_id=fix_id,
            project_id=project.id,
            source_run_id=source_run_id,
            bug_id=bug_card.bug_id,
            cluster_id=bug_card.cluster_id,
            branch_name=branch_name,
            repo_copy_dir=str(repo_copy),
            patch_file=str(patch_path),
            outcome=outcome,
            modified_files=modified,
            rejected_files=rejected,
            selectors_verified=selectors,
            source_hash_before=source_hash_before,
            source_hash_after=source_hash_after,
            source_unchanged=source_unchanged,
            original_failing_passed=orig_ok,
            regression_passed=reg_ok,
            export_allowed=export_allowed,
            unified_diff=redacted_diff,
            diagnosis_summary=parsed.diagnosis_summary,
            regression_stdout=reg_res.stdout[:4000],
            regression_stderr=reg_res.stderr[:4000],
            duration_seconds=round(time.monotonic() - started, 3),
            message=msg,
        )

        if config.export_path is not None and export_allowed:
            exported = export_fix_patch(manifest, config.export_path)
            manifest = manifest.model_copy(update={"exported_to": str(exported)})

        self._save_manifest(manifest)

        audit = AuditFacade(self.workspace_path / ".asta" / "asta.db")
        audit.logger.log_event(
            event_type=AuditEventType.SCOPE_MODIFIED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="cli-user",
            actor_source="cli",
            entity_type="fix",
            entity_id=fix_id,
            action="branch_isolated_fix",
            reason=msg,
            metadata={
                "project_id": project.id,
                "source_run_id": source_run_id,
                "bug_id": bug_card.bug_id,
                "outcome": outcome.value,
                "export_allowed": export_allowed,
                "source_unchanged": source_unchanged,
                "modified_files": modified,
            },
        )
        return manifest


__all__ = [
    "FixOutcome",
    "FixExportBlockedError",
    "SourceFixConfig",
    "FixManifest",
    "SourceFixEngine",
    "compute_source_tree_hash",
    "export_fix_patch",
]
