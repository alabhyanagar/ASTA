"""M1b isolated execution runner integrating DockerSandbox, PytestAdapter, Persistence, and Evaluator.

This module must never import or invoke any AI/LLM module and must never fall back to SubprocessSandbox.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asta.adapters.manifest import AdapterRegistry, validate_draft_selector
from asta.adapters.pytest_adapter import PytestAdapter, PytestExecutionOutput
from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity, SecretRedactor
from asta.coverage import CoverageReport, merge_coverage_reports
from asta.credentials import CredentialInjectionManager
from asta.draft_manifest import DRAFT_MANIFEST_FILENAME, load_and_verify_draft_dir
from asta.evaluator import (
    AssertionAnalysisResult,
    AttemptEvaluation,
    AttemptStatus,
    CheckEvaluation,
    DeterministicEvaluator,
    QualityDisposition,
    RetryPolicy,
    RunEvaluation,
    analyze_executed_pytest_assertions,
)
from asta.models import Project, validate_run_name_available
from asta.persistence import PersistenceManager, _is_sha256_hex
from asta.planner import Plan, PlanCheck
from asta.recommendation import ApprovalBinding, RecommendationReviewWorkflow
from asta.reporting import ReportComposer
from asta.schema import MAX_WORKERS_LIMIT
from asta.state_machine import AttemptState, CheckState, RunState, RunStateMachine
from asta.visual_diff import VisualDiffResult, compare_png_bytes, make_snapshot_key
from asta.worker.auth_session import (
    AUTH_HEADERS_CONTAINER_PATH,
    AUTH_HEADERS_FILENAME,
    STORAGE_STATE_CONTAINER_PATH,
    STORAGE_STATE_FILENAME,
    build_playwright_auth_headers_payload,
)
from asta.worker.auth_session import (
    contains_any_canary as _contains_any_canary,
)
from asta.worker.auth_session import (
    is_ephemeral_auth_file as _is_ephemeral_auth_file,
)
from asta.worker.auth_session import (
    record_blocked_credential_attempt as _record_blocked_credential_attempt,
)
from asta.worker.auth_session import (
    redact_api_worker_stdout as _redact_api_worker_stdout,
)
from asta.worker.auth_session import (
    resolve_api_credential as _resolve_api_credential,
)
from asta.worker.auth_session import (
    resolve_storage_state_material as _resolve_storage_state_material,
)
from asta.worker.auth_session import (
    write_private_file as _write_private_file,
)
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.env_prep import (
    IGNORED_HASH_DIRS,
)
from asta.worker.env_prep import (
    prepare_adapter_environments as _prepare_adapter_environments,
)
from asta.worker.preflight import (
    BlockedExecutionError,
    PreflightError,
    SecurityIntegrityError,
    validate_approval_and_execution_bindings,
)
from asta.worker.preflight import (
    check_docker_worker_ready as _check_docker_worker_ready_fn,
)
from asta.worker.preflight import (
    check_extra_adapter_images_ready as _check_extra_adapter_images_ready_fn,
)
from asta.worker.preflight import (
    check_target_prerequisites as _check_target_prerequisites_fn,
)
from asta.worker.result_parser import (
    COVERAGE_OUTPUT_FILES,
    RunExecutionSummary,
    attach_case_results,
    parse_coverage_bytes,
    write_run_json_summary,
)
from asta.worker.result_parser import (
    analyze_pytest_assertions as _analyze_pytest_assertions_fn,
)
from asta.worker.result_parser import (
    merge_axe_reports as _merge_axe_reports,
)
from asta.worker.result_parser import (
    parse_api_adapter_output as _parse_api_adapter_output_fn,
)
from asta.worker.result_parser import (
    parse_non_api_adapter_output as _parse_non_api_adapter_output_fn,
)
from asta.worker.result_parser import (
    serialize_adapter_output as _serialize_adapter_output,
)
from asta.worker.sandbox import ExecutionRequest, MountSpec, NetworkPolicy, ResourceLimits

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


_VITEST_RO_PRELOAD = """\
import fs, { mkdirSync, existsSync, promises as fsp } from 'node:fs';
import { register } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const cfgDir = '/workspace/outputs/.asta-vite-cfg';
const cacheDir = '/workspace/outputs/.asta-vite-cache';
mkdirSync(cfgDir, { recursive: true });
mkdirSync(cacheDir, { recursive: true });

const toPathStr = (p) => {
  if (typeof p === 'string') return p;
  if (p instanceof URL && p.protocol === 'file:') {
    try { return fileURLToPath(p); } catch { return null; }
  }
  return null;
};

const remapPath = (p) => {
  const s = toPathStr(p);
  if (!s || !s.startsWith('/workspace/source/')) return null;
  if (/\\.timestamp-.*\\.mjs$/.test(s)) {
    return `${cfgDir}/${s.replace(/[^a-zA-Z0-9._-]/g, '_')}`;
  }
  if (s.includes('/node_modules/.vite')) {
    return `${cacheDir}/${s.slice('/workspace/source/'.length)}`;
  }
  return null;
};

const origFsp = {
  writeFile: fsp.writeFile.bind(fsp),
  mkdir: fsp.mkdir.bind(fsp),
  readFile: fsp.readFile.bind(fsp),
  stat: fsp.stat.bind(fsp),
  unlink: fsp.unlink.bind(fsp),
};
fsp.writeFile = (file, data, opts) => origFsp.writeFile(remapPath(file) ?? file, data, opts);
fsp.mkdir = (dir, opts) => origFsp.mkdir(remapPath(dir) ?? dir, opts);
fsp.readFile = (file, opts) => origFsp.readFile(remapPath(file) ?? file, opts);
fsp.stat = (file, opts) => origFsp.stat(remapPath(file) ?? file, opts);
fsp.unlink = (file) => origFsp.unlink(remapPath(file) ?? file);

const origExistsSync = fs.existsSync.bind(fs);
const origMkdirSync = fs.mkdirSync.bind(fs);
const origUnlink = fs.unlink.bind(fs);
const origUnlinkSync = fs.unlinkSync.bind(fs);
fs.existsSync = (file) => origExistsSync(remapPath(file) ?? file);
fs.mkdirSync = (dir, opts) => origMkdirSync(remapPath(dir) ?? dir, opts);
fs.unlink = (file, cb) => origUnlink(remapPath(file) ?? file, cb);
fs.unlinkSync = (file) => origUnlinkSync(remapPath(file) ?? file);

const loaderSrc = `
import { existsSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
export async function resolve(specifier, context, nextResolve) {
  if (specifier.startsWith('file:///workspace/source/') && /\\\\.timestamp-.*\\\\.mjs$/.test(specifier)) {
    const rawPath = decodeURIComponent(new URL(specifier).pathname);
    const alt = '/workspace/outputs/.asta-vite-cfg/' + rawPath.replace(/[^a-zA-Z0-9._-]/g, '_');
    if (existsSync(alt)) return nextResolve(pathToFileURL(alt).href, context);
  }
  return nextResolve(specifier, context);
}
`;
register(`data:text/javascript,${encodeURIComponent(loaderSrc)}`, import.meta.url);
"""


def _stage_vitest_ro_preload(scratch_dir: Path) -> Path:
    """Write a Node `--import` preload in writable scratch so Vitest never writes to `:ro` source."""
    for sub in (".asta-vite-cfg", ".asta-vite-cache"):
        d = scratch_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o777)
        except OSError:
            pass
    preload_path = scratch_dir / ".asta-vitest-ro.mjs"
    preload_path.write_text(_VITEST_RO_PRELOAD, encoding="utf-8")
    try:
        os.chmod(preload_path, 0o644)
    except OSError:
        pass
    return preload_path


def compute_source_tree_hash(source_path: Path) -> str:
    """Compute a deterministic SHA-256 hash of the target source tree without modifying files."""
    root = Path(source_path).resolve()
    hasher = hashlib.sha256()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Source path is not an accessible directory: {root}")

    import stat as _stat

    entries: list[Path] = []
    for current_root, dirs, files in os.walk(root):
        # Record symlinked dirs (target swap = mutation) and never descend.
        kept_dirs = []
        for d in sorted(dirs):
            if d in IGNORED_HASH_DIRS:
                continue
            candidate = Path(current_root) / d
            if candidate.is_symlink():
                entries.append(candidate)
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs
        for filename in sorted(files):
            entries.append(Path(current_root) / filename)

    for file_path in sorted(entries, key=lambda p: p.relative_to(root).as_posix()):
        rel = file_path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        if file_path.is_symlink():
            hasher.update(b"SYMLINK:")
            hasher.update(os.readlink(file_path).encode("utf-8", errors="replace"))
        elif not _stat.S_ISREG(file_path.lstat().st_mode):
            # FIFO/socket/device: opening would block forever host-side.
            hasher.update(b"SPECIAL:")
            hasher.update(str(file_path.lstat().st_mode).encode())
        else:
            with file_path.open("rb") as handle:
                while chunk := handle.read(65536):
                    hasher.update(chunk)
        hasher.update(b"\x00")
    return hasher.hexdigest()


@dataclass(frozen=True)
class DraftDiagnosticResult:
    """Ephemeral Docker diagnostic outcome returned for self-healing (no run history)."""

    docker_ready: bool
    pytest_output: PytestExecutionOutput | None = None
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    timed_out: bool = False
    killed: bool = False
    sandbox_error: str | None = None
    assertion_analysis: AssertionAnalysisResult | None = None


@dataclass(frozen=True)
class FixRegressionResult:
    """Ephemeral Docker regression verification outcome for an isolated branch fix."""

    docker_ready: bool
    passed: bool = False
    exit_code: int | None = None
    duration_seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    killed: bool = False
    sandbox_error: str | None = None
    selectors_run: tuple[str, ...] = ()
    pytest_output: PytestExecutionOutput | None = None


@dataclass(frozen=True)
class VisualLayoutEvaluation:
    """Deterministic host-side visual diff and responsive layout audit outcome."""

    layout_defects: list[dict[str, Any]] = field(default_factory=list)
    visual_diffs: list[dict[str, Any]] = field(default_factory=list)
    visual_candidates: list[dict[str, Any]] = field(default_factory=list)
    visual_status: str | None = None
    raw_outcome_override: str | None = None
    reason_override: str | None = None


def evaluate_playwright_visual_and_layout(
    *,
    persistence: PersistenceManager,
    run_id: str,
    project_id: str | None,
    spec: dict[str, Any],
    layout_audit_bytes: bytes | None,
    visual_artifacts_by_filename: dict[str, dict[str, Any]],
    quarantined_filenames: set[str],
    artifact_refs: dict[str, Any],
    audit: AuditFacade | None = None,
    attempt_id: str | None = None,
) -> VisualLayoutEvaluation:
    """Compare expected Playwright visual captures against baselines and inspect layout defects."""
    visual_enabled = bool(spec.get("visual", False))
    responsive_enabled = bool(spec.get("responsive", False))
    fail_on_missing_baseline = bool(spec.get("fail_on_missing_baseline", False))
    default_browser = str(spec.get("browser") or "chromium").strip().lower()
    is_black_box = spec.get("execution_mode") == "black_box_web"

    if not visual_enabled and not responsive_enabled:
        # A stale/fixture layout_audit.json must not fail a check that did
        # not opt into responsive/visual auditing.
        return VisualLayoutEvaluation()

    try:
        max_diff_ratio = float(spec.get("max_diff_ratio", 0.005))
        channel_tolerance = int(spec.get("channel_tolerance", 8))
        if not (0.0 <= max_diff_ratio <= 1.0) or not (0 <= channel_tolerance <= 255):
            raise ValueError("Visual thresholds out of range")
    except (TypeError, ValueError) as exc:
        err_msg = f"Invalid visual comparison thresholds: {exc}"
        return VisualLayoutEvaluation(
            visual_diffs=(
                [
                    {
                        **VisualDiffResult(
                            snapshot_key="",
                            browser=default_browser,
                            viewport="",
                            theme="",
                            status="error",
                            reason=err_msg,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                ]
                if visual_enabled
                else []
            ),
            visual_status="error" if visual_enabled else None,
            raw_outcome_override="error",
            reason_override=err_msg,
        )

    if layout_audit_bytes is None:
        if visual_enabled:
            err_msg = "Required layout_audit.json evidence is missing for visual check"
            return VisualLayoutEvaluation(
                visual_diffs=[
                    {
                        **VisualDiffResult(
                            snapshot_key="",
                            browser=default_browser,
                            viewport="",
                            theme="",
                            status="error",
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=err_msg,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                ],
                visual_status="error",
                raw_outcome_override="error",
                reason_override=err_msg,
            )
        if responsive_enabled:
            return VisualLayoutEvaluation(
                raw_outcome_override="error",
                reason_override=(
                    "Required layout_audit.json evidence is missing for responsive check"
                    + ("" if is_black_box else " (responsive/visual auditing requires black-box execution)")
                ),
            )
        return VisualLayoutEvaluation()

    try:
        parsed_audit = json.loads(layout_audit_bytes.decode("utf-8"))
        if not isinstance(parsed_audit, dict) or not isinstance(parsed_audit.get("entries"), list):
            raise ValueError("layout_audit.json must be an object with an 'entries' array")
        entries: list[Any] = parsed_audit["entries"]
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        err_msg = f"Required layout_audit.json evidence is malformed: {exc}"
        return VisualLayoutEvaluation(
            visual_diffs=(
                [
                    {
                        **VisualDiffResult(
                            snapshot_key="",
                            browser=default_browser,
                            viewport="",
                            theme="",
                            status="error",
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=err_msg,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                ]
                if visual_enabled
                else []
            ),
            visual_status="error" if visual_enabled else None,
            raw_outcome_override="error",
            reason_override=err_msg,
        )

    # Fail-closed evidence validation: malformed, duplicate, or
    # matrix-mismatched entries are an error, never a silent pass.
    from asta.visual_diff import canonical_viewport_name as _canon_vp

    def _evidence_error(message: str) -> VisualLayoutEvaluation:
        return VisualLayoutEvaluation(
            visual_diffs=(
                [
                    {
                        **VisualDiffResult(
                            snapshot_key="",
                            browser=default_browser,
                            viewport="",
                            theme="",
                            status="error",
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=message,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                ]
                if visual_enabled
                else []
            ),
            visual_status="error" if visual_enabled else None,
            raw_outcome_override="error",
            reason_override=message,
        )

    expected_viewports: set[str] = set()
    for vp in spec.get("viewports") or []:
        raw_vp = vp.get("name") if isinstance(vp, dict) else vp
        if isinstance(vp, dict) and vp.get("width") and vp.get("height"):
            raw_vp = f"{vp['width']}x{vp['height']}"
        try:
            expected_viewports.add(_canon_vp(str(raw_vp)))
        except ValueError:
            return _evidence_error(f"Invalid viewport in bound execution spec: {raw_vp!r}")
    expected_themes = {
        str(t).strip().lower() for t in (spec.get("themes") or []) if str(t).strip()
    }
    allowed_defect_kinds = {
        str(k).strip().lower()
        for k in (spec.get("responsive_checks") or [])
        if str(k).strip()
    }
    seen_matrix_keys: set[tuple[str, str, str, str]] = set()
    seen_filenames: set[str] = set()
    combos_by_snapshot: dict[str, set[tuple[str, str]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return _evidence_error("layout_audit.json contains a non-object entry")
        e_browser = str(entry.get("browser") or default_browser).strip().lower()
        if e_browser != default_browser:
            return _evidence_error(
                f"layout_audit.json browser {e_browser!r} does not match bound browser {default_browser!r}"
            )
        e_theme = str(entry.get("theme") or "light").strip().lower()
        if expected_themes and e_theme not in expected_themes:
            return _evidence_error(
                f"layout_audit.json theme {e_theme!r} is outside the bound matrix {sorted(expected_themes)}"
            )
        try:
            e_viewport = _canon_vp(str(entry.get("viewport") or "1280x720"))
        except ValueError:
            return _evidence_error(
                f"layout_audit.json viewport {entry.get('viewport')!r} is invalid"
            )
        if expected_viewports and e_viewport not in expected_viewports:
            return _evidence_error(
                f"layout_audit.json viewport {e_viewport!r} is outside the bound matrix {sorted(expected_viewports)}"
            )
        e_snapshot = str(entry.get("snapshot_key") or "").strip()
        if not e_snapshot and entry.get("url"):
            e_snapshot = make_snapshot_key(str(entry["url"]))
        matrix_key = (e_snapshot, e_browser, e_viewport, e_theme)
        if matrix_key in seen_matrix_keys:
            return _evidence_error(f"layout_audit.json has duplicate matrix entry {matrix_key}")
        seen_matrix_keys.add(matrix_key)
        combos_by_snapshot.setdefault(e_snapshot, set()).add((e_viewport, e_theme))
        e_filename = str(entry.get("filename") or "").strip()
        if e_filename:
            if e_filename in seen_filenames:
                return _evidence_error(
                    f"layout_audit.json reuses screenshot filename {e_filename!r} for multiple entries"
                )
            seen_filenames.add(e_filename)
        raw_defects_check = entry.get("defects", [])
        if not isinstance(raw_defects_check, list) or any(
            not isinstance(d, dict) for d in raw_defects_check
        ):
            return _evidence_error("layout_audit.json entry has malformed defects")
        for defect in raw_defects_check:
            kind = str(defect.get("kind") or "").strip().lower()
            if not kind or (allowed_defect_kinds and kind not in allowed_defect_kinds):
                return _evidence_error(
                    f"layout_audit.json defect kind {kind!r} is not in the bound responsive checks"
                )
    if (visual_enabled or responsive_enabled) and expected_viewports and expected_themes:
        expected_combos = {
            (vp, theme) for vp in expected_viewports for theme in expected_themes
        }
        for snapshot, combos in combos_by_snapshot.items():
            if combos != expected_combos:
                return _evidence_error(
                    "layout_audit.json matrix incomplete for snapshot "
                    f"{snapshot!r}: got {sorted(combos)}, expected {sorted(expected_combos)}"
                )

    layout_defects: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_defects = entry.get("defects")
        if not isinstance(raw_defects, list):
            continue
        for defect in raw_defects:
            if not isinstance(defect, dict):
                continue
            layout_defects.append(
                {
                    **defect,
                    "url": entry.get("url"),
                    "snapshot_key": entry.get("snapshot_key"),
                    "browser": entry.get("browser") or default_browser,
                    "viewport": entry.get("viewport"),
                    "theme": entry.get("theme"),
                }
            )

    visual_diffs: list[dict[str, Any]] = []
    visual_candidates: list[dict[str, Any]] = []

    if visual_enabled:
        if not entries:
            err_msg = "Visual check produced no expected capture entries in layout_audit.json"
            return VisualLayoutEvaluation(
                layout_defects=layout_defects,
                visual_diffs=[
                    {
                        **VisualDiffResult(
                            snapshot_key="",
                            browser=default_browser,
                            viewport="",
                            theme="",
                            status="error",
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=err_msg,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                ],
                visual_status="error",
                raw_outcome_override="error",
                reason_override=err_msg,
            )

        base_counter = 0
        diff_counter = 0
        artifacts_root = persistence.artifacts_dir.resolve()

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_url = str(entry.get("url") or "").strip()
            snapshot_key = str(entry.get("snapshot_key") or "").strip()
            if not snapshot_key and raw_url:
                snapshot_key = make_snapshot_key(raw_url)
            browser = str(entry.get("browser") or default_browser).strip().lower()
            viewport = str(entry.get("viewport") or "1280x720").strip().lower()
            theme = str(entry.get("theme") or "light").strip().lower()
            filename = str(entry.get("filename") or "").strip()
            dom_fp = (
                entry.get("dom_fingerprint")
                if isinstance(entry.get("dom_fingerprint"), list)
                else None
            )
            capture_error = entry.get("capture_error")

            if (
                capture_error
                or not filename
                or filename in quarantined_filenames
                or filename not in visual_artifacts_by_filename
            ):
                if filename and filename in quarantined_filenames:
                    err_reason = "Screenshot missing or quarantined for secret redaction"
                elif capture_error:
                    err_reason = f"Screenshot capture failed: {capture_error}"
                else:
                    err_reason = "Screenshot missing or quarantined for secret redaction"
                visual_diffs.append(
                    {
                        **VisualDiffResult(
                            snapshot_key=snapshot_key,
                            browser=browser,
                            viewport=viewport,
                            theme=theme,
                            status="error",
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=err_reason,
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": None,
                        "diff_artifact_id": None,
                    }
                )
                continue

            actual_info = visual_artifacts_by_filename[filename]
            ref_key = str(actual_info["ref_key"])
            actual_art = actual_info["artifact"]
            enriched_art = {
                **actual_art,
                "snapshot_key": snapshot_key,
                "browser": browser,
                "viewport": viewport,
                "theme": theme,
                "dom_fingerprint": dom_fp,
                "redaction_state": "checked_clean",
                **({"url": raw_url} if raw_url else {}),
            }
            artifact_refs[ref_key] = enriched_art
            visual_candidates.append(
                {
                    "snapshot_key": snapshot_key,
                    "browser": browser,
                    "viewport": viewport,
                    "theme": theme,
                    "artifact_id": actual_art["artifact_id"],
                    "content_hash": actual_art["content_hash"],
                    "dom_fingerprint": dom_fp,
                    "redaction_state": "checked_clean",
                }
            )

            if not project_id:
                visual_diffs.append(
                    {
                        **VisualDiffResult(
                            snapshot_key=snapshot_key,
                            browser=browser,
                            viewport=viewport,
                            theme=theme,
                            status="error",
                            actual_sha256=actual_art["content_hash"],
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason="Missing project_id for visual baseline lookup",
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": actual_art["artifact_id"],
                        "diff_artifact_id": None,
                    }
                )
                continue

            baseline = persistence.get_visual_baseline(
                project_id, snapshot_key, browser, viewport, theme
            )
            if baseline is None:
                visual_diffs.append(
                    {
                        **VisualDiffResult(
                            snapshot_key=snapshot_key,
                            browser=browser,
                            viewport=viewport,
                            theme=theme,
                            status="no_baseline",
                            actual_sha256=actual_art["content_hash"],
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason="No approved visual baseline found",
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": actual_art["artifact_id"],
                        "diff_artifact_id": None,
                    }
                )
                continue

            expected_hash = str(baseline.get("content_hash") or "")
            baseline_bytes: bytes | None = None
            baseline_err: str | None = None
            if not _is_sha256_hex(expected_hash):
                baseline_err = f"Invalid baseline content hash: {expected_hash!r}"
            else:
                hash_path = (
                    persistence.artifacts_dir
                    / "by_hash"
                    / expected_hash[:2]
                    / expected_hash[2:4]
                    / expected_hash
                )
                try:
                    if (
                        hash_path.is_symlink()
                        or not hash_path.is_file()
                        or not hash_path.resolve().is_relative_to(artifacts_root)
                    ):
                        baseline_err = "Baseline blob missing from artifact store"
                    else:
                        candidate_bytes = hash_path.read_bytes()
                        if hashlib.sha256(candidate_bytes).hexdigest() != expected_hash:
                            baseline_err = "Baseline blob SHA-256 integrity mismatch"
                        else:
                            baseline_bytes = candidate_bytes
                except OSError as exc:
                    baseline_err = f"Failed to read baseline blob: {exc}"

            if baseline_bytes is None:
                visual_diffs.append(
                    {
                        **VisualDiffResult(
                            snapshot_key=snapshot_key,
                            browser=browser,
                            viewport=viewport,
                            theme=theme,
                            status="error",
                            baseline_sha256=expected_hash or None,
                            actual_sha256=actual_art["content_hash"],
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=baseline_err or "Baseline blob missing or corrupt",
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": actual_art["artifact_id"],
                        "diff_artifact_id": None,
                    }
                )
                continue

            try:
                actual_bytes = persistence.artifact_manager.get_artifact(actual_art["artifact_id"])
            except (OSError, ValueError) as exc:
                actual_bytes = None
                actual_read_err = str(exc)
            else:
                actual_read_err = "Actual screenshot artifact is missing"

            if actual_bytes is None:
                visual_diffs.append(
                    {
                        **VisualDiffResult(
                            snapshot_key=snapshot_key,
                            browser=browser,
                            viewport=viewport,
                            theme=theme,
                            status="error",
                            baseline_sha256=expected_hash,
                            actual_sha256=actual_art["content_hash"],
                            max_diff_ratio=max_diff_ratio,
                            channel_tolerance=channel_tolerance,
                            reason=f"Actual screenshot artifact unreadable: {actual_read_err}",
                        ).model_dump(),
                        "baseline_artifact_id": None,
                        "actual_artifact_id": actual_art["artifact_id"],
                        "diff_artifact_id": None,
                    }
                )
                continue

            base_run_art = persistence.artifact_manager.store_run_artifact(
                run_id, "visual_baseline", baseline_bytes, redaction_state="checked_clean"
            )
            base_counter += 1
            base_key = "visual_baseline" if base_counter == 1 else f"visual_baseline_{base_counter}"
            artifact_refs[base_key] = {
                **base_run_art,
                "snapshot_key": snapshot_key,
                "browser": browser,
                "viewport": viewport,
                "theme": theme,
                "redaction_state": "checked_clean",
            }
            if audit is not None and attempt_id is not None:
                audit.artifact_created(
                    base_run_art["artifact_id"],
                    attempt_id,
                    "visual_baseline",
                    base_run_art["content_hash"],
                    base_run_art["size_bytes"],
                )

            diff_result, diff_png = compare_png_bytes(
                baseline_bytes,
                actual_bytes,
                max_diff_ratio=max_diff_ratio,
                channel_tolerance=channel_tolerance,
                snapshot_key=snapshot_key,
                browser=browser,
                viewport=viewport,
                theme=theme,
                baseline_dom_fp=baseline.get("dom_fingerprint"),
                actual_dom_fp=dom_fp,
            )
            diff_artifact_id: str | None = None
            if diff_png is not None:
                diff_art = persistence.artifact_manager.store_run_artifact(
                    run_id, "visual_diff", diff_png, redaction_state="checked_clean"
                )
                diff_artifact_id = diff_art["artifact_id"]
                diff_counter += 1
                diff_key = "visual_diff" if diff_counter == 1 else f"visual_diff_{diff_counter}"
                artifact_refs[diff_key] = {
                    **diff_art,
                    "snapshot_key": snapshot_key,
                    "browser": browser,
                    "viewport": viewport,
                    "theme": theme,
                    "redaction_state": "checked_clean",
                }
                if audit is not None and attempt_id is not None:
                    audit.artifact_created(
                        diff_art["artifact_id"],
                        attempt_id,
                        "visual_diff",
                        diff_art["content_hash"],
                        diff_art["size_bytes"],
                    )

            visual_diffs.append(
                {
                    **diff_result.model_dump(),
                    "baseline_artifact_id": base_run_art["artifact_id"],
                    "actual_artifact_id": actual_art["artifact_id"],
                    "diff_artifact_id": diff_artifact_id,
                }
            )

    error_diffs = [d for d in visual_diffs if d.get("status") == "error"]
    failed_diffs = [d for d in visual_diffs if d.get("status") == "failed"]
    missing_diffs = [d for d in visual_diffs if d.get("status") == "no_baseline"]

    if error_diffs:
        visual_status: str | None = "error"
    elif failed_diffs:
        visual_status = "failed"
    elif missing_diffs:
        visual_status = "no_baseline"
    elif visual_diffs:
        visual_status = "passed"
    else:
        visual_status = None

    raw_outcome_override: str | None = None
    reason_override: str | None = None
    if error_diffs:
        first_err = error_diffs[0].get("reason") or "Visual comparison error"
        raw_outcome_override = "error"
        reason_override = f"Visual comparison error ({len(error_diffs)} snapshot(s)): {first_err}"
    elif failed_diffs:
        first_fail = failed_diffs[0].get("reason") or "Visual diff exceeded threshold"
        raw_outcome_override = "visual_regression"
        reason_override = (
            f"Visual regression ({len(failed_diffs)} snapshot(s)): {first_fail}"
        )
    elif missing_diffs and fail_on_missing_baseline:
        raw_outcome_override = "visual_regression"
        reason_override = (
            f"Missing visual baseline(s) ({len(missing_diffs)} snapshot(s)) "
            "with fail_on_missing_baseline enabled"
        )
    elif layout_defects:
        seen_kinds: list[str] = []
        for defect in layout_defects:
            kind = str(defect.get("kind") or "layout_defect")
            if kind not in seen_kinds:
                seen_kinds.append(kind)
        raw_outcome_override = "layout_defect"
        reason_override = (
            f"Responsive layout defects ({len(layout_defects)}): "
            f"{', '.join(seen_kinds[:5])}"
        )

    return VisualLayoutEvaluation(
        layout_defects=layout_defects,
        visual_diffs=visual_diffs,
        visual_candidates=visual_candidates,
        visual_status=visual_status,
        raw_outcome_override=raw_outcome_override,
        reason_override=reason_override,
    )


def _resource_group_for_check(plan_check: PlanCheck) -> str | None:
    """Return exclusive resource group name for checks sharing mutable sidecar state."""
    spec = plan_check.execution_spec or {}
    sidecar_block = spec.get("sidecar") or spec.get("api_execution", {}).get("sidecar") or {}
    if (
        sidecar_block.get("enabled")
        or spec.get("service_sidecars")
        or spec.get("requires_mocks")
    ):
        return "sidecar"
    return None


@dataclass
class _RunExecutionContext:
    """Per-run isolated state so concurrent helpers never clobber WorkerRunner fields."""

    run_id: str
    worker_id: str
    source_path: Path
    max_workers: int = 1
    sidecar_config: dict[str, Any] | None = None
    sidecar_container: Any = None
    sidecar_network: str | None = None
    sidecar_health_url: str | None = None
    sidecar_port: int = 8000
    sidecar_started: bool = False
    service_sidecar_manager: Any = None
    service_connection_env: dict[str, str] = field(default_factory=dict)
    mock_config: dict[str, Any] | None = None
    mock_runtime_files: list[Path] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    fail_fast_event: threading.Event = field(default_factory=threading.Event)
    run_canaries: list[str] = field(default_factory=list)
    run_canaries_lock: threading.Lock = field(default_factory=threading.Lock)
    progress_lock: threading.Lock = field(default_factory=threading.Lock)
    cleanup_lock: threading.Lock = field(default_factory=threading.Lock)


class WorkerRunner:
    """Executes approved pytest checks exclusively through the isolated DockerSandbox."""

    def __init__(
        self,
        workspace_path: Path,
        *,
        sandbox_factory: Callable[..., DockerSandbox] | None = None,
        adapter_registry: AdapterRegistry | None = None,
        evaluator: DeterministicEvaluator | None = None,
        retry_policy: RetryPolicy | None = None,
        worker_image: str = DockerSandbox.DEFAULT_IMAGE,
        keyring_backend: Any = None,
    ) -> None:
        self.workspace_path = Path(workspace_path)
        self.persistence = PersistenceManager(self.workspace_path)
        self.state_machine = RunStateMachine(self.persistence.db_path)
        self.audit = AuditFacade(self.persistence.db_path)
        self.credential_manager = CredentialInjectionManager(
            self.persistence.db_path, self.audit, keyring_backend=keyring_backend
        )
        # Sweep ephemeral storageState files a killed host process may have
        # left in worker scratch (ASTA-214/C2) only when no live run is active.
        try:
            if not self.state_machine.engine.has_any_active_run():
                scratch_root = self.persistence.artifacts_dir / "worker_scratch"
                if scratch_root.is_dir():
                    for fname in (STORAGE_STATE_FILENAME, AUTH_HEADERS_FILENAME):
                        for stale in scratch_root.rglob(fname):
                            try:
                                stale.unlink(missing_ok=True)
                            except OSError:
                                pass
        except (OSError, sqlite3.OperationalError):
            pass
        self.adapter_registry = adapter_registry or AdapterRegistry()
        self.pytest_adapter = PytestAdapter()
        self.evaluator = evaluator or DeterministicEvaluator()
        self.retry_policy = retry_policy or RetryPolicy(max_retries=0)
        self.worker_image = worker_image
        self._sandbox_factory = sandbox_factory or self._default_sandbox_factory
        self._sidecar_config = None
        self._sidecar_container = None
        self._sidecar_network = None
        self._sidecar_health_url = None
        self._sidecar_started = False
        self._sidecar_port = 8000
        self._service_sidecar_manager = None

    ADAPTER_WORKER_IMAGES: dict[str, str] = {
        "pytest_adapter": DockerSandbox.DEFAULT_IMAGE,
        "httpx_adapter": DockerSandbox.DEFAULT_IMAGE,
        "schemathesis_adapter": DockerSandbox.DEFAULT_IMAGE,
        "jest_adapter": "asta-worker-node:1.1",
        "go_test_adapter": "asta-worker-go:1.1",
        "playwright_adapter": "asta-worker-playwright:1.1",
        "junit_adapter": "asta-worker-java:1.1",
        "dotnet_test_adapter": "asta-worker-dotnet:1.1",
        "security_adapter": "asta-worker-security:1.1",
        "mutmut_adapter": DockerSandbox.DEFAULT_IMAGE,
        "stryker_adapter": "asta-worker-node:1.1",
        "protocol_adapter": DockerSandbox.DEFAULT_IMAGE,
        "async_adapter": DockerSandbox.DEFAULT_IMAGE,
        "m5d_adapter": DockerSandbox.DEFAULT_IMAGE,
        "mobile_adapter": "asta-worker-android:1.0",
        "mobile_ios_adapter": DockerSandbox.DEFAULT_IMAGE,
    }

    def _image_for_adapter(self, adapter_id: str) -> str:
        """Resolve hardened Docker worker image for an execution adapter."""
        if adapter_id in {
            "pytest_adapter", "httpx_adapter", "schemathesis_adapter",
            "mutmut_adapter", "protocol_adapter", "async_adapter", "m5d_adapter",
            "mobile_ios_adapter",
        }:
            return self.worker_image
        return self.ADAPTER_WORKER_IMAGES.get(adapter_id, self.worker_image)

    def _create_sandbox(
        self,
        *,
        run_id: str,
        cancel_check: Callable[[], bool] | None = None,
        image: str | None = None,
        shared_network_name: str | None = None,
        extra_allowed_env_keys: set[str] | frozenset[str] | None = None,
    ) -> DockerSandbox:
        """Instantiate a sandbox via custom test factories or default DockerSandbox kwargs."""
        if self._sandbox_factory != self._default_sandbox_factory:
            try:
                return self._sandbox_factory(
                    run_id=run_id,
                    cancel_check=cancel_check,
                    image=image or self.worker_image,
                    shared_network_name=shared_network_name,
                    extra_allowed_env_keys=extra_allowed_env_keys,
                )
            except TypeError:
                # Legacy two-arg test factories: fall back explicitly so a
                # factory that cannot accept the new kwargs fails loudly in
                # tests rather than silently dropping env/network wiring.
                return self._sandbox_factory(run_id=run_id, cancel_check=cancel_check)
        return DockerSandbox(
            image=image or self.worker_image,
            artifact_dir=self.persistence.artifacts_dir / "worker_scratch",
            pull_policy="never",
            labels={"asta.run_id": run_id},
            extra_allowed_env_keys=extra_allowed_env_keys,
            shared_network_name=shared_network_name,
            cancel_check=cancel_check,
        )

    def _default_sandbox_factory(
        self,
        *,
        run_id: str,
        cancel_check: Callable[[], bool] | None = None,
    ) -> DockerSandbox:
        return DockerSandbox(
            image=self.worker_image,
            artifact_dir=self.persistence.artifacts_dir / "worker_scratch",
            pull_policy="never",
            labels={"asta.run_id": run_id},
            cancel_check=cancel_check,
        )

    def _check_docker_worker_ready(self, run_id: str) -> tuple[bool, str, dict[str, Any]]:
        return _check_docker_worker_ready_fn(self._create_sandbox, run_id, self.worker_image)

    def _check_extra_adapter_images_ready(
        self, run_id: str, checks: list[PlanCheck]
    ) -> tuple[bool, str]:
        """Verify availability of any non-default language worker images needed by checks."""
        return _check_extra_adapter_images_ready_fn(
            self._create_sandbox,
            self._image_for_adapter,
            self.worker_image,
            run_id,
            checks,
        )

    def _check_target_prerequisites(self, project: Project, checks: list[PlanCheck]) -> str | None:
        return _check_target_prerequisites_fn(
            project, checks, workspace_path=self.workspace_path
        )

    def _prepare_environments(
        self,
        project: Project,
        checks: list[PlanCheck],
        source_path: Path,
        progress_cb: Callable[[str], None] | None = None,
    ) -> dict[str, tuple[Path, dict[str, str]]]:
        """Phase 1: Prepare dependencies into persistent project-scoped .asta/env_cache/."""
        return _prepare_adapter_environments(
            workspace_path=self.workspace_path,
            project=project,
            checks=checks,
            source_path=source_path,
            image_resolver=self._image_for_adapter,
            sandbox_factory=self._create_sandbox,
            progress_cb=progress_cb,
        )

    def _start_sidecar(
        self,
        run_id: str,
        worker_id: str,
        source_path: Path,
        sidecar_config: dict[str, Any],
        progress_cb: Callable[[str], None] | None = None,
        service_env: dict[str, str] | None = None,
        existing_network_name: str | None = None,
    ) -> tuple:
        """Start an isolated app sidecar container reachable at alias 'sidecar' on an internal bridge."""
        start_cmd = sidecar_config.get("start_cmd")
        health_url = sidecar_config.get("health_url", "/health")
        sidecar_port = int(sidecar_config.get("port", 8000) or 8000)

        if not start_cmd:
            raise ValueError("Sidecar start_cmd is required")

        sandbox = self._create_sandbox(run_id=run_id)
        owns_network = existing_network_name is None
        if existing_network_name:
            network_name = existing_network_name
            try:
                network = sandbox._client.networks.get(network_name)
            except Exception as exc:
                raise RuntimeError(f"Failed to attach to sidecar network '{network_name}': {exc}") from exc
        else:
            network_name = f"asta-sidecar-{run_id}"
            try:
                network = sandbox._client.networks.create(
                    name=network_name,
                    driver="bridge",
                    internal=True,
                    enable_ipv6=False,
                    attachable=False,
                    labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "sidecar"},
                )
            except Exception as exc:
                raise RuntimeError(f"Failed to create sidecar network: {exc}") from exc

        try:
            import shlex

            limits = ResourceLimits(
                cpu_cores=2.0,
                memory_mb=1024,
                disk_mb=512,
                max_processes=50,
                wall_clock_seconds=300,
                output_mb=10,
            )
            start_argv = shlex.split(start_cmd)
            req = ExecutionRequest(
                command=start_argv,
                workdir="/workspace/source",
                env=service_env or {},
                resource_limits=limits,
                network_policy=NetworkPolicy(
                    enabled=True,
                    allowed_hosts=[],
                    allow_dns=False,
                    scoped_api_egress=False,
                ),
                mounts=[MountSpec(source=str(source_path), target="/workspace/source", read_only=True)],
                timeout_seconds=300,
            )

            sandbox._network_name = network_name
            sandbox._network = network
            sandbox._docker_mounts = sandbox._prepare_mounts(req.mounts)
            sandbox._prepared = True

            host_config = sandbox._build_host_config(req)
            # Register the "sidecar" DNS alias at container-create time
            # via networking_config (same fix as M5b mock sidecars).
            # Creating with network_mode=<net> and then calling
            # network.connect(aliases=["sidecar"]) fails with "already
            # exists in network"; swallowing that left "sidecar"
            # unresolvable, so protocol/async workers died with DNS
            # errors while the app itself was healthy (manual M5c
            # finding).  networking_config replaces network_mode.
            host_config.pop("network_mode", None)

            container = sandbox._client.api.create_container(
                image=sandbox._image,
                command=start_argv,
                working_dir=req.workdir,
                environment=service_env or {},
                host_config=host_config,
                networking_config={
                    "EndpointsConfig": {
                        network_name: {"Aliases": ["sidecar"]},
                    }
                },
                user="1000:1000",
                stdin_open=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "sidecar"},
            )
            sidecar_container = sandbox._client.containers.get(container["Id"])
            sidecar_container.start()

            health_path = health_url if str(health_url).startswith("/") else f"/{health_url}"
            self._sidecar_port = sidecar_port
            sidecar_health_url = f"http://127.0.0.1:{sidecar_port}{health_path}"
            return sidecar_container, network_name, sidecar_health_url
        except Exception as exc:
            if owns_network:
                try:
                    network.remove()
                except Exception:
                    pass
            raise RuntimeError(f"Failed to start sidecar: {exc}") from exc

    def _wait_for_sidecar_health(
        self,
        health_url: str,
        timeout: int = 60,
        interval: float = 2.0,
        *,
        container: Any = None,
    ) -> None:
        """Poll app sidecar readiness from inside the container network (internal=True safe).

        Uses POSIX shell (curl/wget) or a tiny helper container to avoid requiring
        Python inside the target app container image.
        """
        import shlex
        import time

        active_container = (
            container if container is not None else getattr(self, "_sidecar_container", None)
        )
        quoted_url = shlex.quote(health_url)
        probe_script = (
            f"if command -v curl >/dev/null 2>&1; then curl -fsS --max-time 3 {quoted_url} >/dev/null; "
            f"elif command -v wget >/dev/null 2>&1; then wget -q --timeout=3 --spider {quoted_url}; "
            "elif command -v python3 >/dev/null 2>&1; then "
            "python3 -c \"import sys, urllib.request; r = urllib.request.urlopen(sys.argv[1], timeout=3); "
            f"sys.exit(0 if 200 <= r.status < 400 else 1)\" {quoted_url}; "
            "else exit 1; fi"
        )
        start_time = time.time()
        last_error = None

        while time.time() - start_time < timeout:
            if active_container is not None and hasattr(active_container, "exec_run"):
                try:
                    res = active_container.exec_run(["sh", "-c", probe_script])
                    if res.exit_code == 0:
                        return
                    output = res.output.decode("utf-8", errors="replace") if isinstance(res.output, bytes) else str(res.output)
                    last_error = f"exec_run exit {res.exit_code}: {output.strip()}"
                except Exception as exc:
                    last_error = str(exc)
            else:
                import requests

                try:
                    # trust_env=False: sidecar health URLs are local; host
                    # proxy env must not reroute (or crash) the probe.
                    with requests.Session() as session:
                        session.trust_env = False
                        response = session.get(health_url, timeout=5)
                    if response.status_code == 200:
                        return
                    last_error = f"Health check returned {response.status_code}"
                except requests.exceptions.RequestException as exc:
                    last_error = str(exc)

            time.sleep(interval)

        raise RuntimeError(f"Sidecar health check failed after {timeout}s: {last_error}")

    def _cleanup_sidecar(self, container, network_name: str) -> None:
        """Stop and remove sidecar container and network."""
        if container:
            try:
                container.kill(signal="SIGTERM")
            except Exception:
                pass
            try:
                container.remove(v=True, force=True)
            except Exception:
                pass

        if network_name:
            try:
                client = self._sandbox_factory(run_id="cleanup")._client
                network = client.networks.get(network_name)
                network.remove()
            except Exception:
                pass

    def _resolve_api_credential(
        self, *, run_id: str, check_id: str, worker_id: str, execution_spec: dict[str, Any]
    ) -> tuple[str | None, str | None]:
        """Resolve one configured API credential for one approved check and target."""
        return _resolve_api_credential(
            self.credential_manager,
            run_id=run_id,
            check_id=check_id,
            worker_id=worker_id,
            execution_spec=execution_spec,
        )

    def _resolve_storage_state_material(
        self, *, run_id: str, check_id: str, worker_id: str, execution_spec: dict[str, Any]
    ) -> tuple[Any, str | None]:
        """Bootstrap ephemeral Playwright storageState material (ASTA-214)."""
        return _resolve_storage_state_material(
            self.credential_manager,
            run_id=run_id,
            check_id=check_id,
            worker_id=worker_id,
            execution_spec=execution_spec,
        )

    def _record_blocked_credential_attempt(
        self,
        *,
        run_id: str,
        worker_id: str,
        check_id: str,
        attempt_num: int,
        execution_spec: dict[str, Any],
        reason: str,
    ) -> tuple[AttemptEvaluation, dict[str, Any]]:
        """Persist a blocked result and non-secret evidence without starting a container."""
        return _record_blocked_credential_attempt(
            state_machine=self.state_machine,
            persistence=self.persistence,
            audit=self.audit,
            evaluator=self.evaluator,
            run_id=run_id,
            worker_id=worker_id,
            check_id=check_id,
            attempt_num=attempt_num,
            execution_spec=execution_spec,
            reason=reason,
        )

    def _record_blocked_run(
        self,
        *,
        run_id: str,
        project: Project,
        plan: Plan,
        binding: ApprovalBinding,
        selected_types: list[str],
        checks: list[PlanCheck],
        blocked_reason: str,
        source_hash: str,
        run_name: str | None = None,
    ) -> RunExecutionSummary:
        started_at = utc_now_iso()
        sm_checks = [
            {
                "check_id": f"chk_{hashlib.sha256(f'{run_id}:{idx}:{c.key}:{c.capability_id}'.encode()).hexdigest()[:12]}",
                "check_key": c.key,
                "capability_id": c.capability_id,
            }
            for idx, c in enumerate(checks)
        ]
        self.state_machine.start_run(
            run_id=run_id,
            project_id=project.id,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            scope_types=selected_types,
            risk_approval=project.scope.risk_approval,
            checks=sm_checks,
            run_name=run_name,
        )
        check_results: list[dict[str, Any]] = []
        for idx, c in enumerate(checks):
            cid = sm_checks[idx]["check_id"]
            self.state_machine.engine.transition_check(
                cid, CheckState.BLOCKED, actor="system", reason=blocked_reason
            )
            check_results.append(
                {
                    "check_id": cid,
                    "check_key": c.key,
                    "capability_id": c.capability_id,
                    "status": AttemptStatus.BLOCKED.value,
                    "reason": blocked_reason,
                    "attempts": [],
                }
            )
        worker_id = f"preflight-{uuid.uuid4().hex[:8]}"
        self.state_machine.start_worker(run_id, worker_id)
        self.state_machine.start_checks(run_id, worker_id)
        self.state_machine.complete_run(run_id, worker_id, False)
        self.state_machine.snapshot(run_id)
        self.audit.logger.log_event(
            event_type=AuditEventType.RUN_FAILED,
            severity=AuditSeverity.WARNING,
            actor_type=AuditActorType.SYSTEM,
            actor_id="preflight",
            actor_source="worker_runner",
            entity_type="run",
            entity_id=run_id,
            action="block_execution",
            reason=blocked_reason,
            outcome="failure",
            metadata={"worker_started": False, "project_id": project.id},
        )
        completed_at = utc_now_iso()
        summary = RunExecutionSummary(
            run_id=run_id,
            project_id=project.id,
            project_name=project.name,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            binding_id=binding.binding_id,
            status="blocked",
            verdict="No result",
            quality_disposition="Needs review",
            started_at=started_at,
            completed_at=completed_at,
            scope_types=selected_types,
            checks_total=len(checks),
            passed_count=0,
            failed_count=0,
            flaky_count=0,
            skipped_count=0,
            blocked_count=len(checks),
            unsupported_count=0,
            inconclusive_count=0,
            error_count=0,
            source_hash_before=source_hash,
            source_hash_after=source_hash,
            source_unchanged=True,
            worker_started=False,
            cleanup={"cleanup_ok": True, "worker_started": False},
            unmeasured={"coverage": "not measured", "mutation_score": "not measured"},
            checks=check_results,
            exit_code=2,
            run_name=run_name,
        )
        attach_case_results(summary, plan)
        write_run_json_summary(self.workspace_path, project, summary.to_dict())
        return summary

    def _record_flake_check_noop(
        self,
        *,
        project: Project,
        plan: Plan,
        binding: ApprovalBinding,
        selected_types: list[str],
        prior_run_id: str | None,
        run_name: str | None,
    ) -> RunExecutionSummary:
        """Record a no-op run when flake_check finds no flaky checks to rerun."""
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        started_at = utc_now_iso()
        completed_at = utc_now_iso()

        source_path = Path(project.source_path).resolve()
        source_hash = compute_source_tree_hash(source_path)

        # Create minimal run in state machine for tracking
        self.state_machine.start_run(
            run_id=run_id,
            project_id=project.id,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            scope_types=selected_types,
            risk_approval=project.scope.risk_approval,
            checks=[],
            run_name=run_name,
        )

        summary = RunExecutionSummary(
            run_id=run_id,
            project_id=project.id,
            project_name=project.name,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            binding_id=binding.binding_id,
            status=RunState.COMPLETED.value,
            verdict="Passed in tested scope",
            quality_disposition="Accepted",
            started_at=started_at,
            completed_at=completed_at,
            scope_types=selected_types,
            checks_total=0,
            passed_count=0,
            failed_count=0,
            flaky_count=0,
            skipped_count=0,
            blocked_count=0,
            unsupported_count=0,
            inconclusive_count=0,
            error_count=0,
            source_hash_before=source_hash,
            source_hash_after=source_hash,
            source_unchanged=True,
            worker_started=False,
            cleanup={"cleanup_ok": True, "worker_started": False},
            unmeasured={"coverage": "not measured", "mutation_score": "not measured"},
            checks=[],
            exit_code=0,
            run_name=run_name,
            prior_run_id=prior_run_id,
            flake_check=True,
        )
        try:
            self.state_machine.start_worker(run_id, "flake-check")
            self.state_machine.start_checks(run_id, "flake-check")
            self.state_machine.complete_run(run_id, "flake-check", True)
        except Exception:
            pass
        attach_case_results(summary, plan)
        write_run_json_summary(self.workspace_path, project, summary.to_dict())
        return summary

    def _start_run_sidecars(
        self,
        run_ctx: _RunExecutionContext,
        included_checks: list[PlanCheck],
        progress_cb: Callable[[str], None] | None = None,
    ) -> None:
        """Start infra service sidecars FIRST, then optional app sidecar on one shared run network."""
        requested_services: list[str] = []
        run_ctx.sidecar_config = None
        run_ctx.mock_config = None
        for check in included_checks:
            spec = check.execution_spec or {}
            sidecar_block = spec.get("sidecar") or spec.get("api_execution", {}).get("sidecar") or {}
            if sidecar_block.get("enabled") and run_ctx.sidecar_config is None:
                run_ctx.sidecar_config = sidecar_block
            for svc in spec.get("service_sidecars") or []:
                svc_name = str(svc).strip().lower()
                if svc_name and svc_name not in requested_services:
                    requested_services.append(svc_name)
            if spec.get("mocks") and run_ctx.mock_config is None:
                run_ctx.mock_config = dict(spec["mocks"])
        if "kafka" in requested_services and "zookeeper" not in requested_services:
            requested_services.insert(0, "zookeeper")

        try:
            if requested_services or run_ctx.mock_config:
                from asta.worker.sidecars import SidecarManager

                svc_mgr = SidecarManager(network_name=run_ctx.sidecar_network, run_id=run_ctx.run_id)
                if not run_ctx.sidecar_network:
                    run_ctx.sidecar_network = svc_mgr.create_network(
                        f"asta-sidecar-{run_ctx.run_id}", internal=True
                    )
                else:
                    try:
                        svc_mgr.attach_existing_network(run_ctx.sidecar_network)
                    except Exception:
                        pass
                run_ctx.service_sidecar_manager = svc_mgr
                # M5b mocks first: approved stubs from the hash-bound
                # plan spec, internal network only, no host ports.
                if run_ctx.mock_config:
                    self._start_mock_sidecars(run_ctx, svc_mgr, progress_cb)
                for svc_name in requested_services:
                    if progress_cb:
                        progress_cb(f"Starting service sidecar '{svc_name}'...")
                    svc_mgr.start_sidecar(svc_name)
                    if not svc_mgr.wait_for_healthy(svc_name, timeout=60):
                        raise RuntimeError(
                            f"Service sidecar '{svc_name}' failed to become healthy within 60s"
                        )
                    svc_mgr.run_init_script(svc_name)
                build_mock_env = getattr(svc_mgr, "build_mock_env", None)
                run_ctx.service_connection_env = {
                    **svc_mgr.build_connection_env(),
                    **(build_mock_env() if callable(build_mock_env) else {}),
                }

            if run_ctx.sidecar_config:
                if progress_cb:
                    progress_cb(
                        f"Starting sidecar: {run_ctx.sidecar_config.get('start_cmd', 'unknown')}..."
                    )
                run_ctx.sidecar_container, run_ctx.sidecar_network, run_ctx.sidecar_health_url = (
                    self._start_sidecar(
                        run_id=run_ctx.run_id,
                        worker_id=run_ctx.worker_id,
                        source_path=run_ctx.source_path,
                        sidecar_config=run_ctx.sidecar_config,
                        progress_cb=progress_cb,
                        service_env=run_ctx.service_connection_env,
                        existing_network_name=run_ctx.sidecar_network,
                    )
                )
                run_ctx.sidecar_port = int(run_ctx.sidecar_config.get("port", 8000) or 8000)
                run_ctx.sidecar_started = True
                if progress_cb:
                    progress_cb(
                        f"Waiting for sidecar health check at {run_ctx.sidecar_health_url}..."
                    )
                self._wait_for_sidecar_health(
                    run_ctx.sidecar_health_url,
                    timeout=60,
                    container=run_ctx.sidecar_container,
                )
        except Exception:
            self._cleanup_run_sidecars(run_ctx, progress_cb=progress_cb)
            raise

    def _start_mock_sidecars(
        self, run_ctx: _RunExecutionContext, svc_mgr: Any,
        progress_cb: Callable[[str], None] | None = None,
    ) -> None:
        from asta.mocks.config import MockPlanConfig, wiremock_mappings
        from asta.worker.sidecars import http_mock_spec, wiremock_spec

        config = MockPlanConfig.model_validate(run_ctx.mock_config)
        runtime_dir = (
            self.workspace_path / ".asta" / "mock_runtime" / run_ctx.run_id
        )
        runtime_dir.mkdir(parents=True, exist_ok=True)
        for service in config.requires_mocks:
            stubs = config.stubs_for(service)
            if progress_cb:
                label = (
                    "WireMock (opt-in)" if config.runtime == "wiremock"
                    else "http_mock"
                )
                progress_cb(f"Starting mock sidecar '{service}' ({label})...")
            if config.runtime == "wiremock":
                mappings_dir = runtime_dir / f"wiremock-{service}"
                mappings_dir.mkdir(parents=True, exist_ok=True)
                for idx, mapping in enumerate(wiremock_mappings(stubs)):
                    target = mappings_dir / f"mapping-{idx:03d}.json"
                    target.write_text(json.dumps(mapping, indent=2),
                                      encoding="utf-8")
                    run_ctx.mock_runtime_files.append(target)
                spec = wiremock_spec(service, str(mappings_dir.resolve()))
                name = f"wiremock:{service}"
            else:
                stubs_file = runtime_dir / f"stubs-{service}.json"
                stubs_file.write_text(json.dumps({
                    "service": service,
                    "stubs": [s.model_dump() for s in stubs],
                }, indent=2), encoding="utf-8")
                run_ctx.mock_runtime_files.append(stubs_file)
                spec = http_mock_spec(service, str(stubs_file.resolve()))
                name = f"http_mock:{service}"
            svc_mgr.start_sidecar(name, spec=spec)
            if not svc_mgr.wait_for_healthy(name, timeout=60):
                raise RuntimeError(
                    f"Mock sidecar '{service}' failed to become healthy "
                    "within 60s (is the worker image rebuilt / WireMock "
                    "image pre-pulled?)"
                )

    def _fetch_mock_verification(
        self, run_ctx: _RunExecutionContext | None
    ) -> dict[str, Any] | None:
        if run_ctx is None or not run_ctx.mock_config:
            return None
        from asta.mocks.config import MockPlanConfig
        from asta.mocks.verification import verify_journal

        config = MockPlanConfig.model_validate(run_ctx.mock_config)
        journals: dict[str, list[dict]] = {}
        fetch_errors: dict[str, str] = {}
        mgr = run_ctx.service_sidecar_manager
        for service in config.requires_mocks:
            try:
                if mgr is None:
                    raise RuntimeError("mock sidecar manager unavailable")
                journals[service] = mgr.fetch_mock_journal(
                    service, runtime=config.runtime)
            except Exception as exc:
                fetch_errors[service] = str(exc)
        return verify_journal(
            requires_mocks=list(config.requires_mocks),
            expected_calls=list(config.expected_calls),
            journals=journals,
            runtime=config.runtime,
            fetch_errors=fetch_errors,
        )

    def _cleanup_run_sidecars(
        self,
        run_ctx: _RunExecutionContext,
        progress_cb: Callable[[str], None] | None = None,
    ) -> None:
        """Idempotently tear down app sidecar and infrastructure sidecars for one run."""
        with run_ctx.cleanup_lock:
            svc_mgr = run_ctx.service_sidecar_manager
            run_ctx.service_sidecar_manager = None
            sc_started = run_ctx.sidecar_started
            sc_container = run_ctx.sidecar_container
            sc_network = run_ctx.sidecar_network
            run_ctx.sidecar_started = False
            run_ctx.sidecar_container = None
            run_ctx.sidecar_network = None

        # Detach/stop app sidecar FIRST so SidecarManager can remove the shared network.
        if sc_started:
            if progress_cb:
                progress_cb("Cleaning up sidecar...")
            self._cleanup_sidecar(sc_container, "" if svc_mgr is not None else (sc_network or ""))
        if svc_mgr is not None:
            if progress_cb:
                progress_cb("Cleaning up service sidecars...")
            svc_mgr.cleanup_all()
        for runtime_file in list(run_ctx.mock_runtime_files):
            try:
                runtime_file.unlink(missing_ok=True)
            except OSError:
                pass
        run_ctx.mock_runtime_files = []

    def _build_check_detail_record(
        self,
        *,
        check_id: str,
        plan_check: PlanCheck,
        chk_eval: CheckEvaluation,
        attempt_records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        detail = {
            "check_id": check_id,
            "check_key": plan_check.key,
            "capability_id": plan_check.capability_id,
            "test_type": plan_check.test_type,
            "domain": plan_check.domain,
            "target": (plan_check.execution_spec or {}).get("target") or plan_check.target,
            "tool_versions": (plan_check.execution_spec or {}).get("tool_versions")
            or plan_check.tool_versions,
            "expectation_source": (plan_check.execution_spec or {}).get(
                "expectation_source", "not recorded"
            ),
            "status": chk_eval.status.value,
            "reason": chk_eval.reason,
            "attempts": attempt_records,
        }
        browser_val = (plan_check.execution_spec or {}).get("browser")
        if browser_val:
            detail["browser"] = str(browser_val)
        return detail

    def _make_skipped_check_result(
        self,
        *,
        check_id: str,
        plan_check: PlanCheck,
        actor: str,
        reason: str,
        prior_evals: list[AttemptEvaluation] | None = None,
        prior_records: list[dict[str, Any]] | None = None,
    ) -> tuple[CheckEvaluation, dict[str, Any], list[dict[str, Any]]]:
        cur_state = self.state_machine.engine.get_check_state(check_id)
        if cur_state and cur_state["state"] in (
            CheckState.PENDING.value,
            CheckState.QUEUED.value,
            CheckState.RUNNING.value,
        ):
            ok, tr_msg = self.state_machine.engine.transition_check(
                check_id,
                CheckState.SKIPPED,
                actor=actor,
                reason=reason,
            )
            if not ok:
                raise RuntimeError(
                    f"Failed to mark check {check_id} Skipped ({reason}): {tr_msg}"
                )
        ev = self.evaluator.evaluate_attempt(
            adapter_output=None,
            expectation_source=plan_check.execution_spec.get("expectation_source"),
            cancelled_before_start=True,
        )
        attempts = [*(prior_evals or ()), ev]
        chk_eval = self.evaluator.evaluate_check_attempts(
            check_id=check_id,
            check_key=plan_check.key,
            capability_id=plan_check.capability_id,
            attempts=attempts,
        )
        return (
            chk_eval,
            self._build_check_detail_record(
                check_id=check_id,
                plan_check=plan_check,
                chk_eval=chk_eval,
                attempt_records=list(prior_records or ()),
            ),
            [],
        )

    def _execute_one_leased_check(
        self,
        *,
        run_ctx: _RunExecutionContext,
        check_worker_id: str,
        check_id: str,
        lease_id: str,
        resource_group: str | None,
        plan_check: PlanCheck,
        prepared_caches: dict[str, tuple[Path, dict[str, str]]],
        image_prov: dict[str, Any],
        explicit_timeout_assertion: bool,
        timeout_override: int | None,
        keep_artifacts_on_fail: bool,
        fail_fast: bool,
        is_cancel_requested: Callable[[], bool],
        progress_cb: Callable[[str], None] | None = None,
        prior_evals: list[AttemptEvaluation] | None = None,
        prior_records: list[dict[str, Any]] | None = None,
        pending_attempt_id: str | None = None,
        start_attempt_num: int = 1,
        max_attempts_override: int | None = None,
        is_resume: bool = False,
    ) -> tuple[CheckEvaluation, dict[str, Any], list[dict[str, Any]], bool]:
        """Run one check under an active worker_leases row with heartbeat and safe cleanup."""
        hb_stop = threading.Event()

        def _hb_loop() -> None:
            while not hb_stop.wait(timeout=30.0):
                try:
                    ok_hb = self.state_machine.engine.heartbeat_check_lease(lease_id)
                    if not ok_hb:
                        logger.warning("Lease heartbeat returned False for lease %s (check %s)", lease_id, check_id)
                except Exception as exc:
                    logger.warning("Lease heartbeat error for lease %s: %s", lease_id, exc)

        hb_thread = threading.Thread(target=_hb_loop, daemon=True)
        hb_thread.start()

        def _emit(msg: str) -> None:
            if progress_cb:
                with run_ctx.progress_lock:
                    progress_cb(msg)

        def _abort_probe() -> bool:
            return is_cancel_requested() or run_ctx.fail_fast_event.is_set()

        attempt_evals: list[AttemptEvaluation] = list(prior_evals or ())
        attempt_records: list[dict[str, Any]] = list(prior_records or ())
        local_cleanups: list[dict[str, Any]] = []
        cancelled_here = False
        fail_fast_aborted = False
        try:
            cur_chk = self.state_machine.engine.get_check_state(check_id)
            if cur_chk and cur_chk["state"] == CheckState.PENDING.value:
                self.state_machine.engine.transition_check(
                    check_id, CheckState.QUEUED, actor=check_worker_id
                )
            ok_run_tr, run_tr_msg = self.state_machine.engine.transition_check(
                check_id,
                CheckState.RUNNING,
                actor=check_worker_id,
                reason=(
                    "Resuming check"
                    if is_resume
                    else f"Starting isolated {plan_check.adapter_id} check"
                ),
            )
            if not ok_run_tr:
                if is_cancel_requested() or "cancelled" in run_tr_msg.lower():
                    chk_eval, detail, _ = self._make_skipped_check_result(
                        check_id=check_id,
                        plan_check=plan_check,
                        actor=check_worker_id,
                        reason="Run cancelled before check started",
                        prior_evals=prior_evals,
                        prior_records=prior_records,
                    )
                    return chk_eval, detail, local_cleanups, True
                raise RuntimeError(f"Failed to transition check {check_id} to RUNNING: {run_tr_msg}")
            if not is_resume:
                self.audit.check_started(
                    run_ctx.run_id, check_id, check_worker_id, plan_check.capability_id
                )

            max_attempts = (
                max_attempts_override
                if max_attempts_override is not None
                else (start_attempt_num + self.retry_policy.max_retries)
            )
            for attempt_num in range(start_attempt_num, max_attempts + 1):
                if is_cancel_requested():
                    cancelled_here = True
                    break
                if run_ctx.fail_fast_event.is_set():
                    fail_fast_aborted = True
                    break

                if is_resume:
                    _emit(f"Rerunning {plan_check.capability_id} (attempt {attempt_num})...")
                else:
                    _emit(
                        f"Running {plan_check.capability_id} (attempt {attempt_num}/{max_attempts})..."
                    )

                credential = None
                auth_material = None
                try:
                    credential_reason = None
                    _exec_spec = plan_check.execution_spec or {}
                    _pw_auth_mode = (_exec_spec.get("auth_session") or {}).get("mode")
                    _is_bb_pw_header_auth = (
                        plan_check.adapter_id == "playwright_adapter"
                        and _exec_spec.get("execution_mode") == "black_box_web"
                        and _pw_auth_mode in {"header_token", "token_exchange"}
                    )
                    if (
                        plan_check.adapter_id in {
                            "httpx_adapter", "schemathesis_adapter",
                            "protocol_adapter", "async_adapter", "m5d_adapter",
                            "mobile_adapter", "mobile_ios_adapter",
                        }
                        or _is_bb_pw_header_auth
                    ):
                        credential, credential_reason = self._resolve_api_credential(
                            run_id=run_ctx.run_id,
                            check_id=check_id,
                            worker_id=check_worker_id,
                            execution_spec=_exec_spec,
                        )
                        if not credential and not credential_reason and _is_bb_pw_header_auth:
                            credential_reason = (
                                f"Playwright '{_pw_auth_mode}' auth requires a resolved credential_reference; "
                                "check blocked before worker execution."
                            )
                        if credential:
                            with run_ctx.run_canaries_lock:
                                run_ctx.run_canaries.append(credential)
                    if not credential_reason:
                        auth_material, ss_reason = self._resolve_storage_state_material(
                            run_id=run_ctx.run_id,
                            check_id=check_id,
                            worker_id=check_worker_id,
                            execution_spec=_exec_spec,
                        )
                        if ss_reason:
                            credential_reason = ss_reason
                        elif auth_material is not None:
                            with run_ctx.run_canaries_lock:
                                run_ctx.run_canaries.extend(auth_material.canaries)
                    if credential_reason:
                        attempt_eval, attempt_rec = self._record_blocked_credential_attempt(
                            run_id=run_ctx.run_id,
                            worker_id=check_worker_id,
                            check_id=check_id,
                            attempt_num=attempt_num,
                            execution_spec=_exec_spec,
                            reason=credential_reason,
                        )
                        c_report: dict[str, Any] = {}
                    else:
                        cache_entry = prepared_caches.get(plan_check.adapter_id)
                        check_uses_sidecars = resource_group == "sidecar"
                        attempt_eval, attempt_rec, c_report = self._execute_single_attempt(
                            run_id=run_ctx.run_id,
                            worker_id=check_worker_id,
                            check_id=check_id,
                            attempt_num=attempt_num,
                            plan_check=plan_check,
                            source_path=run_ctx.source_path,
                            image_prov=image_prov,
                            explicit_timeout_assertion=explicit_timeout_assertion,
                            cancel_check=_abort_probe,
                            project_id=plan_check.execution_spec.get("project_id"),
                            credential=credential,
                            auth_material=auth_material,
                            reuse_attempt_id=(
                                pending_attempt_id if attempt_num == start_attempt_num else None
                            ),
                            timeout_override=timeout_override,
                            keep_artifacts_on_fail=keep_artifacts_on_fail,
                            env_cache_dir=cache_entry[0] if cache_entry else None,
                            env_cache_vars=cache_entry[1] if cache_entry else None,
                            service_env=(
                                run_ctx.service_connection_env if check_uses_sidecars else None
                            ),
                            shared_network_name=(
                                run_ctx.sidecar_network if check_uses_sidecars else None
                            ),
                            sidecar_network_for_proxy=(
                                run_ctx.sidecar_network if run_ctx.sidecar_started else None
                            ),
                        )
                finally:
                    self.credential_manager.cleanup_injections(
                        run_id=run_ctx.run_id, check_id=check_id
                    )
                    credential = None
                    if auth_material is not None:
                        auth_material.wipe()
                        auth_material = None
                    if resource_group == "sidecar" and run_ctx.service_sidecar_manager is not None:
                        for svc_name in (plan_check.execution_spec or {}).get("service_sidecars") or []:
                            run_ctx.service_sidecar_manager.reset_sidecar(svc_name)

                local_cleanups.append(c_report)
                attempt_evals.append(attempt_eval)
                attempt_records.append(attempt_rec)

                if attempt_rec.get("cancelled"):
                    if is_cancel_requested():
                        cancelled_here = True
                    else:
                        fail_fast_aborted = True
                    break
                if attempt_eval.status != AttemptStatus.FAILED:
                    break

            if fail_fast_aborted and not cancelled_here and not attempt_evals:
                chk_eval, detail, _ = self._make_skipped_check_result(
                    check_id=check_id,
                    plan_check=plan_check,
                    actor=check_worker_id,
                    reason="Aborted due to fail_fast",
                    prior_evals=prior_evals,
                    prior_records=prior_records,
                )
                return chk_eval, detail, local_cleanups, False

            if cancelled_here and not attempt_evals:
                chk_eval, detail, _ = self._make_skipped_check_result(
                    check_id=check_id,
                    plan_check=plan_check,
                    actor=check_worker_id,
                    reason="Run cancelled before check started",
                    prior_evals=prior_evals,
                    prior_records=prior_records,
                )
                return chk_eval, detail, local_cleanups, True

            chk_eval = self.evaluator.evaluate_check_attempts(
                check_id=check_id,
                check_key=plan_check.key,
                capability_id=plan_check.capability_id,
                attempts=attempt_evals,
            )
            detail = self._build_check_detail_record(
                check_id=check_id,
                plan_check=plan_check,
                chk_eval=chk_eval,
                attempt_records=attempt_records,
            )

            if fail_fast and chk_eval.status in (AttemptStatus.FAILED, AttemptStatus.ERROR):
                if not run_ctx.fail_fast_event.is_set():
                    _emit(
                        f"fail_fast triggered: stopping after {plan_check.capability_id} ({chk_eval.status.value})"
                    )
                    run_ctx.fail_fast_event.set()

            if cancelled_here:
                cur_state = self.state_machine.engine.get_check_state(check_id)
                if cur_state and cur_state["state"] == CheckState.RUNNING.value:
                    self.state_machine.engine.transition_check(
                        check_id,
                        CheckState.CANCELLED,
                        actor=check_worker_id,
                        reason="Cancelled during execution",
                    )
            else:
                target_check_state = (
                    CheckState.FAILED
                    if chk_eval.status in (AttemptStatus.FAILED, AttemptStatus.ERROR)
                    else (
                        CheckState.BLOCKED
                        if chk_eval.status == AttemptStatus.BLOCKED
                        else CheckState.COMPLETED
                    )
                )
                self.state_machine.engine.transition_check(
                    check_id, target_check_state, actor=check_worker_id, reason=chk_eval.reason
                )
                if not is_resume:
                    self.audit.check_completed(
                        run_ctx.run_id,
                        check_id,
                        target_check_state.value,
                        check_worker_id,
                        int(sum(a.get("duration_seconds", 0) for a in attempt_records)),
                    )
            return chk_eval, detail, local_cleanups, cancelled_here
        finally:
            hb_stop.set()
            hb_thread.join(timeout=1.0)
            self.state_machine.engine.release_check_lease(lease_id, check_id=check_id)

    def _execute_checks_pool(
        self,
        *,
        run_ctx: _RunExecutionContext,
        project_id: str,
        work_items: list[dict[str, Any]],
        prepared_caches: dict[str, tuple[Path, dict[str, str]]],
        image_prov: dict[str, Any],
        explicit_timeout_assertion: bool,
        timeout_override: int | None,
        keep_artifacts_on_fail: bool,
        fail_fast: bool,
        progress_cb: Callable[[str], None] | None = None,
    ) -> tuple[list[CheckEvaluation], list[dict[str, Any]], list[dict[str, Any]], bool]:
        """Schedule checks across 1..max_workers threads using durable per-check worker leases."""
        total = len(work_items)
        results: list[tuple[CheckEvaluation, dict[str, Any], list[dict[str, Any]]] | None] = [
            None
        ] * total
        cancelled = False

        last_poll = 0.0
        cached_cancel = False

        def _is_cancel_requested() -> bool:
            nonlocal last_poll, cached_cancel
            if run_ctx.cancel_event.is_set():
                return True
            now = time.monotonic()
            if now - last_poll >= 0.05:
                st = self.state_machine.get_run_status(run_ctx.run_id)
                cached_cancel = bool(st and st.get("state") == RunState.CANCELLED.value)
                if cached_cancel:
                    run_ctx.cancel_event.set()
                last_poll = now
            return cached_cancel

        def _attach_project_id(plan_check: PlanCheck) -> PlanCheck:
            if (plan_check.execution_spec or {}).get("project_id") == project_id:
                return plan_check
            copied_spec = dict(plan_check.execution_spec or {})
            copied_spec["project_id"] = project_id
            return PlanCheck(
                **{
                    **plan_check.__dict__,
                    "execution_spec": copied_spec,
                }
            )

        runnable: deque[dict[str, Any]] = deque()
        for item in work_items:
            if item.get("already_terminal"):
                results[item["idx"]] = (
                    item["chk_eval"],
                    item["detail"],
                    [],
                )
            else:
                runnable.append(
                    {
                        **item,
                        "plan_check": _attach_project_id(item["plan_check"]),
                        "resource_group": _resource_group_for_check(item["plan_check"]),
                    }
                )

        pool_size = max(1, min(MAX_WORKERS_LIMIT, int(run_ctx.max_workers), max(1, len(runnable))))

        if not runnable:
            return (
                [r[0] for r in results if r is not None],
                [r[1] for r in results if r is not None],
                [c for r in results if r is not None for c in r[2]],
                False,
            )

        def _run_item(
            item: dict[str, Any], lease_id: str, check_worker_id: str
        ) -> tuple[CheckEvaluation, dict[str, Any], list[dict[str, Any]], bool]:
            return self._execute_one_leased_check(
                run_ctx=run_ctx,
                check_worker_id=check_worker_id,
                check_id=item["check_id"],
                lease_id=lease_id,
                resource_group=item["resource_group"],
                plan_check=item["plan_check"],
                prepared_caches=prepared_caches,
                image_prov=image_prov,
                explicit_timeout_assertion=explicit_timeout_assertion,
                timeout_override=timeout_override,
                keep_artifacts_on_fail=keep_artifacts_on_fail,
                fail_fast=fail_fast,
                is_cancel_requested=_is_cancel_requested,
                progress_cb=progress_cb,
                prior_evals=item.get("prior_evals"),
                prior_records=item.get("prior_records"),
                pending_attempt_id=item.get("pending_attempt_id"),
                start_attempt_num=int(item.get("start_attempt_num", 1)),
                max_attempts_override=item.get("max_attempts_override"),
                is_resume=bool(item.get("is_resume", False)),
            )

        if pool_size == 1:
            while runnable:
                item = runnable.popleft()
                if _is_cancel_requested() or cancelled:
                    cancelled = True
                    res_tuple = self._make_skipped_check_result(
                        check_id=item["check_id"],
                        plan_check=item["plan_check"],
                        actor=run_ctx.worker_id,
                        reason="Run cancelled before check started",
                        prior_evals=item.get("prior_evals"),
                        prior_records=item.get("prior_records"),
                    )
                    results[item["idx"]] = res_tuple
                    continue
                if run_ctx.fail_fast_event.is_set():
                    res_tuple = self._make_skipped_check_result(
                        check_id=item["check_id"],
                        plan_check=item["plan_check"],
                        actor=run_ctx.worker_id,
                        reason="Skipped due to fail_fast",
                        prior_evals=item.get("prior_evals"),
                        prior_records=item.get("prior_records"),
                    )
                    results[item["idx"]] = res_tuple
                    continue
                ok, lease_msg, lease_id = self.state_machine.engine.acquire_check_lease(
                    run_ctx.run_id,
                    item["check_id"],
                    run_ctx.worker_id,
                    max_workers=1,
                    resource_group=item["resource_group"],
                )
                if not ok or lease_id is None:
                    if _is_cancel_requested() or "cancelled" in lease_msg.lower() or "terminal" in lease_msg.lower():
                        cancelled = True
                        results[item["idx"]] = self._make_skipped_check_result(
                            check_id=item["check_id"],
                            plan_check=item["plan_check"],
                            actor=run_ctx.worker_id,
                            reason="Run cancelled before check started",
                            prior_evals=item.get("prior_evals"),
                            prior_records=item.get("prior_records"),
                        )
                        continue
                    raise RuntimeError(
                        f"Failed to acquire check lease for {item['check_id']}: {lease_msg}"
                    )
                chk_eval, detail, cleanups, was_cancelled = _run_item(
                    item, lease_id, run_ctx.worker_id
                )
                results[item["idx"]] = (chk_eval, detail, cleanups)
                if was_cancelled:
                    cancelled = True
        else:
            in_flight: dict[Future[tuple[CheckEvaluation, dict[str, Any], list[dict[str, Any]], bool]], dict[str, Any]] = {}
            with ThreadPoolExecutor(
                max_workers=pool_size, thread_name_prefix=f"asta-{run_ctx.run_id}"
            ) as executor:
                try:
                    while runnable or in_flight:
                        if _is_cancel_requested():
                            cancelled = True
                        if cancelled or run_ctx.fail_fast_event.is_set():
                            skip_reason = (
                                "Run cancelled before check started"
                                if cancelled
                                else "Skipped due to fail_fast"
                            )
                            while runnable:
                                skipped = runnable.popleft()
                                results[skipped["idx"]] = self._make_skipped_check_result(
                                    check_id=skipped["check_id"],
                                    plan_check=skipped["plan_check"],
                                    actor=run_ctx.worker_id,
                                    reason=skip_reason,
                                    prior_evals=skipped.get("prior_evals"),
                                    prior_records=skipped.get("prior_records"),
                                )
                        else:
                            active_groups = {
                                it.get("resource_group")
                                for it in in_flight.values()
                                if it.get("resource_group") is not None
                            }
                            deferred: deque[dict[str, Any]] = deque()
                            while runnable and len(in_flight) < pool_size:
                                item = runnable.popleft()
                                r_group = item.get("resource_group")
                                if r_group is not None and r_group in active_groups:
                                    deferred.append(item)
                                    continue
                                check_worker_id = f"{run_ctx.worker_id}-t{item['idx']}"
                                ok, lease_msg, lease_id = (
                                    self.state_machine.engine.acquire_check_lease(
                                        run_ctx.run_id,
                                        item["check_id"],
                                        check_worker_id,
                                        max_workers=pool_size,
                                        resource_group=r_group,
                                    )
                                )
                                if ok and lease_id is not None:
                                    fut = executor.submit(
                                        _run_item, item, lease_id, check_worker_id
                                    )
                                    in_flight[fut] = item
                                    if r_group is not None:
                                        active_groups.add(r_group)
                                elif "busy" in lease_msg.lower():
                                    deferred.append(item)
                                elif "capacity" in lease_msg.lower():
                                    deferred.appendleft(item)
                                    break
                                elif _is_cancel_requested() or "cancelled" in lease_msg.lower() or "terminal" in lease_msg.lower():
                                    cancelled = True
                                    results[item["idx"]] = self._make_skipped_check_result(
                                        check_id=item["check_id"],
                                        plan_check=item["plan_check"],
                                        actor=run_ctx.worker_id,
                                        reason="Run cancelled before check started",
                                        prior_evals=item.get("prior_evals"),
                                        prior_records=item.get("prior_records"),
                                    )
                                    break
                                else:
                                    raise RuntimeError(
                                        f"Failed to acquire check lease for {item['check_id']}: {lease_msg}"
                                    )
                            runnable = deferred + runnable

                        if not in_flight:
                            if runnable and not cancelled and not run_ctx.fail_fast_event.is_set():
                                time.sleep(0.05)
                            continue

                        done, _pending = futures_wait(
                            list(in_flight.keys()), timeout=0.1, return_when=FIRST_COMPLETED
                        )
                        for fut in done:
                            finished_item = in_flight.pop(fut)
                            chk_eval, detail, cleanups, was_cancelled = fut.result()
                            results[finished_item["idx"]] = (chk_eval, detail, cleanups)
                            if was_cancelled:
                                cancelled = True
                except BaseException:
                    run_ctx.cancel_event.set()
                    raise

        ordered_evals: list[CheckEvaluation] = []
        ordered_details: list[dict[str, Any]] = []
        ordered_cleanups: list[dict[str, Any]] = []
        for entry in results:
            if entry is not None:
                ordered_evals.append(entry[0])
                ordered_details.append(entry[1])
                ordered_cleanups.extend(entry[2])
        return ordered_evals, ordered_details, ordered_cleanups, bool(cancelled or _is_cancel_requested())

    @staticmethod
    def _narrow_to_case_nodes(
        plan: Plan,
        included_checks: list[PlanCheck],
        case_node_selectors: list[str],
        retest: dict[str, Any] | None,
    ) -> list[PlanCheck]:
        """Scope execution to exact generated nodes from the approved plan.

        Refuses any selector that is not a generated node bound in the
        plan's test_cases payload, so retest can never execute code
        outside the approved scope. The narrowed check is a copy; the
        persisted plan and its approval binding are untouched.
        """
        nodes = list(dict.fromkeys(case_node_selectors))
        if not nodes:
            raise PreflightError(
                "Retest selection is empty; no generated nodes to execute."
            )
        provenance = plan.provenance
        payload = (
            provenance.get("test_cases")
            if isinstance(provenance, dict)
            else getattr(provenance, "test_cases", None)
        ) or {}
        generated = payload.get("generated") or {}
        approved_nodes = {
            str(g.get("node_id"))
            for g in generated.values()
            if isinstance(g, dict) and g.get("node_id")
            and g.get("status") == "applied"
        }
        # M5c: protocol/async spec checks are retestable through their
        # spec-bound node ids ("graphql:g1", "async:a1"); the spec hash
        # is part of the approved plan, so narrowing to a subset stays
        # inside approved scope exactly like generated nodes.
        spec_nodes: dict[str, str] = {}
        if isinstance(provenance, dict):
            for section in ("protocol", "async_checks", "mobile"):
                section_payload = provenance.get(section) or {}
                for spec_check in section_payload.get("checks") or []:
                    if isinstance(spec_check, dict) and spec_check.get("case_id"):
                        kind = str(spec_check.get("kind")
                                   or spec_check.get("platform") or "async")
                        spec_nodes[f"{kind}:{spec_check.get('id')}"] = str(
                            spec_check.get("id"))
        pytest_nodes = [n for n in nodes if n in approved_nodes]
        selected_spec_nodes = [n for n in nodes if n in spec_nodes]
        unapproved = [
            n for n in nodes
            if n not in approved_nodes and n not in spec_nodes
        ]
        if unapproved:
            raise PreflightError(
                "Retest selector(s) are not generated nodes bound in "
                f"the approved plan: {', '.join(unapproved)}. Re-plan "
                "with 'asta plan --from-cases' and re-approve."
            )
        narrowed: list[PlanCheck] = []
        if selected_spec_nodes:
            wanted_ids = {spec_nodes[n] for n in selected_spec_nodes}
            for check in included_checks:
                if check.adapter_id not in ("protocol_adapter", "async_adapter", "m5d_adapter", "mobile_adapter", "mobile_ios_adapter"):
                    continue
                spec = dict(check.execution_spec or {})
                checks = [
                    c for c in spec.get("checks") or []
                    if isinstance(c, dict) and str(c.get("id")) in wanted_ids
                ]
                if not checks:
                    continue
                spec["checks"] = checks
                spec["retest"] = dict(retest or {})
                narrowed.append(replace(check, execution_spec=spec))
            if not narrowed:
                raise PreflightError(
                    "No included protocol/async check in the approved "
                    "plan can execute the selected spec checks. Re-plan "
                    "with --protocol-check/--async-check and re-approve."
                )
        if pytest_nodes:
            pytest_checks = [
                c for c in included_checks if c.adapter_id == "pytest_adapter"
            ]
            if not pytest_checks:
                raise PreflightError(
                    "No included pytest check in the approved plan can "
                    "execute the generated retest nodes. Re-plan with "
                    "'asta plan --from-cases' (unit type) and re-approve."
                )
            check = sorted(
                pytest_checks,
                key=lambda c: (c.capability_id != "pytest_unit", c.capability_id),
            )[0]
            spec = dict(check.execution_spec or {})
            coverage = "--cov=." in list(spec.get("command_argv") or [])
            # Exact nodes only; drop marker/ignore narrowing from the full
            # plan so a selected node can never be silently deselected.
            argv = PytestAdapter().build_command(
                selectors=pytest_nodes, ignore_paths=[], coverage=coverage
            )
            spec.update({
                "command_argv": argv,
                "selectors": list(pytest_nodes),
                "ignore_paths": [],
                "generated_case_nodes": list(pytest_nodes),
                "retest": dict(retest or {}),
            })
            spec.pop("changed_since", None)
            narrowed.append(replace(check, execution_spec=spec))
        return narrowed

    def execute_run(
        self,
        *,
        project: Project,
        selected_types: list[str],
        explicit_timeout_assertion: bool = False,
        progress_cb: Callable[[str], None] | None = None,
        fail_fast: bool = False,
        timeout_override: int | None = None,
        keep_artifacts_on_fail: bool = False,
        plan_selector: int | str | None = None,
        run_name: str | None = None,
        explicit_check_keys: set[str] | None = None,
        prior_run_id: str | None = None,
        flake_check: bool = False,
        max_workers: int | None = None,
        run_id: str | None = None,
        case_node_selectors: list[str] | None = None,
        retest: dict[str, Any] | None = None,
    ) -> RunExecutionSummary:
        """Validate approvals & isolation gate, execute approved checks in Docker, evaluate, and persist.

        If explicit_check_keys is provided, only checks with keys in that set will be executed.
        If flake_check is True, prior_run_id and flake_check are recorded in the run summary.

        G4 retest: ``case_node_selectors`` narrows execution to exact
        generated pytest nodes. Every selector must be a generated
        node bound in the approved plan payload (subset of approved
        scope, like flake-check check filtering); approval binding
        validation runs against the unmodified plan first, so the
        existing approval is reused and nothing outside the approved
        nodes can execute.
        """
        from asta.capability import CapabilityRegistry

        effective_max_workers = (
            max_workers if max_workers is not None else project.config.max_workers
        )
        if (
            isinstance(effective_max_workers, bool)
            or not isinstance(effective_max_workers, int)
            or effective_max_workers < 1
            or effective_max_workers > MAX_WORKERS_LIMIT
        ):
            raise PreflightError(
                f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}, got {effective_max_workers!r}.",
                exit_code=2,
            )

        try:
            normalized_run_name = validate_run_name_available(
                self.workspace_path, project, run_name
            )
        except ValueError as exc:
            raise PreflightError(str(exc), exit_code=2) from exc

        plan = project.get_plan(self.workspace_path, plan_selector)
        if plan is None:
            if plan_selector is not None:
                raise PreflightError(
                    f"Plan '{plan_selector}' not found for project '{project.name}'. Run 'asta plan --list' to inspect plans."
                )
            raise PreflightError(
                "No saved plan found. Run 'asta plan <path> --types unit,integration' before running."
            )

        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), self.workspace_path)
        binding = workflow.binding_manager.get_binding_for_plan(
            project.name, plan.plan_revision, plan.content_hash
        )
        included_checks = validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=selected_types,
            adapter_registry=self.adapter_registry,
            plan_override_explicit=plan_selector is not None,
        )
        assert binding is not None

        # G4 retest: narrow to exact generated nodes (approved subset).
        if case_node_selectors is not None:
            included_checks = self._narrow_to_case_nodes(
                plan, included_checks, case_node_selectors, retest
            )

        # Filter checks if explicit_check_keys provided (used for flake_check and resume)
        if explicit_check_keys is not None:
            included_checks = [c for c in included_checks if c.key in explicit_check_keys]
            if not included_checks and flake_check:
                # No flaky checks to run - return early with clean status
                if progress_cb:
                    progress_cb(f"No flaky checks found in prior run {prior_run_id}")
                return self._record_flake_check_noop(
                    project=project,
                    plan=plan,
                    binding=binding,
                    selected_types=selected_types,
                    prior_run_id=prior_run_id,
                    run_name=normalized_run_name,
                )

        if run_id is not None:
            if not re.fullmatch(r"run_[a-f0-9]{12}", run_id):
                raise PreflightError(
                    f"Invalid run_id format '{run_id}'. Expected 'run_' followed by 12 lowercase hex chars.",
                    exit_code=2,
                )
            resolved_run_id = run_id
        else:
            resolved_run_id = f"run_{uuid.uuid4().hex[:12]}"
        run_id = resolved_run_id
        worker_id = f"worker_{uuid.uuid4().hex[:10]}"
        source_path = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(source_path)

        run_ctx = _RunExecutionContext(
            run_id=run_id,
            worker_id=worker_id,
            source_path=source_path,
            max_workers=effective_max_workers,
        )

        # Preflight prerequisites & worker isolation check BEFORE starting any worker/sidecar.
        prereq_blocker = self._check_target_prerequisites(project, included_checks)
        if prereq_blocker:
            summary = self._record_blocked_run(
                run_id=run_id,
                project=project,
                plan=plan,
                binding=binding,
                selected_types=selected_types,
                checks=included_checks,
                blocked_reason=prereq_blocker,
                source_hash=source_hash_before,
                run_name=normalized_run_name,
            )
            raise BlockedExecutionError(prereq_blocker, run_id=summary.run_id, exit_code=2)

        worker_ok, worker_reason, image_prov = self._check_docker_worker_ready(run_id)
        if worker_ok:
            extra_ok, extra_reason = self._check_extra_adapter_images_ready(run_id, included_checks)
            if not extra_ok:
                worker_ok, worker_reason = False, extra_reason
        if not worker_ok:
            summary = self._record_blocked_run(
                run_id=run_id,
                project=project,
                plan=plan,
                binding=binding,
                selected_types=selected_types,
                checks=included_checks,
                blocked_reason=worker_reason,
                source_hash=source_hash_before,
                run_name=normalized_run_name,
            )
            raise BlockedExecutionError(worker_reason, run_id=summary.run_id, exit_code=2)

        # Phase 1: Prepare environment caches (read-write install -> read-only execution)
        if progress_cb:
            progress_cb("Preparing test environments (installing dependencies)...")

        prepared_caches = self._prepare_environments(
            project, included_checks, source_path, progress_cb
        )

        # Phase 1.5: Start infrastructure service sidecars FIRST, then app sidecar
        self._start_run_sidecars(run_ctx, included_checks, progress_cb)

        finalized = False
        try:
            started_at = utc_now_iso()
            sm_checks = [
                {
                    "check_id": f"chk_{hashlib.sha256(f'{run_id}:{idx}:{c.key}:{c.capability_id}'.encode()).hexdigest()[:12]}",
                    "check_key": c.key,
                    "capability_id": c.capability_id,
                }
                for idx, c in enumerate(included_checks)
            ]
            if not self.state_machine.start_run(
                run_id=run_id,
                project_id=project.id,
                plan_revision=plan.plan_revision,
                content_hash=plan.content_hash,
                scope_types=selected_types,
                risk_approval=project.scope.risk_approval,
                checks=sm_checks,
                run_name=normalized_run_name,
            ):
                raise RuntimeError(f"Failed to create run {run_id}")

            ok, msg = self.state_machine.start_worker(run_id, worker_id)
            if not ok:
                raise RuntimeError(f"Cannot start worker for {run_id}: {msg}")
            if not self.state_machine.start_checks(run_id, worker_id):
                raise RuntimeError(f"Failed to transition run {run_id} to RUNNING")

            self.audit.run_started(
                run_id, project.id, worker_id, selected_types, project.scope.risk_approval
            )
            self.state_machine.snapshot(run_id)

            work_items = [
                {
                    "idx": idx,
                    "plan_check": plan_check,
                    "check_id": sm_checks[idx]["check_id"],
                }
                for idx, plan_check in enumerate(included_checks)
            ]
            check_evaluations, check_details, cleanup_reports, cancelled = (
                self._execute_checks_pool(
                    run_ctx=run_ctx,
                    project_id=project.id,
                    work_items=work_items,
                    prepared_caches=prepared_caches,
                    image_prov=image_prov,
                    explicit_timeout_assertion=explicit_timeout_assertion,
                    timeout_override=timeout_override,
                    keep_artifacts_on_fail=keep_artifacts_on_fail,
                    fail_fast=fail_fast,
                    progress_cb=progress_cb,
                )
            )

            source_hash_after = compute_source_tree_hash(source_path)
            source_unchanged = source_hash_before == source_hash_after
            if not source_unchanged:
                raise SecurityIntegrityError(
                    f"Target source hash changed during execution! before={source_hash_before} after={source_hash_after}"
                )

            finalized = True
            return self._finalize_execution_summary(
                run_id=run_id,
                worker_id=worker_id,
                project=project,
                plan=plan,
                binding=binding,
                selected_types=selected_types,
                source_path=source_path,
                source_hash_before=source_hash_before,
                source_hash_after=source_hash_after,
                started_at=started_at,
                check_evaluations=check_evaluations,
                check_details=check_details,
                cleanup_reports=cleanup_reports,
                cancelled=cancelled,
                run_canaries=run_ctx.run_canaries,
                progress_cb=progress_cb,
                run_name=normalized_run_name,
                prior_run_id=prior_run_id,
                flake_check=flake_check,
                retest=retest,
                run_ctx=run_ctx,
            )
        except BaseException as exc:
            if not finalized:
                try:
                    self.state_machine.mark_partial(
                        run_id, worker_id, f"Execution aborted: {type(exc).__name__}: {exc}"
                    )
                except Exception:
                    pass
                try:
                    self.state_machine.engine.release_worker_slot(worker_id)
                except Exception:
                    pass
            raise
        finally:
            if not finalized:
                self._cleanup_run_sidecars(run_ctx, progress_cb=progress_cb)

    def _analyze_pytest_assertions(
        self,
        *,
        source_path: Path,
        check_details: list[dict[str, Any]],
        extra_roots: Sequence[str | Path] = (),
    ) -> AssertionAnalysisResult | None:
        """Analyze executed pytest cases statically to detect assertion-free tests."""
        return _analyze_pytest_assertions_fn(
            source_path=source_path,
            check_details=check_details,
            extra_roots=extra_roots,
        )

    def _finalize_execution_summary(
        self,
        *,
        run_id: str,
        worker_id: str,
        project: Project,
        plan: Plan,
        binding: ApprovalBinding,
        selected_types: list[str],
        source_path: Path,
        source_hash_before: str,
        source_hash_after: str,
        started_at: str,
        check_evaluations: list[CheckEvaluation],
        check_details: list[dict[str, Any]],
        cleanup_reports: list[dict[str, Any]],
        cancelled: bool,
        run_canaries: list[str] | None = None,
        progress_cb: Callable[[str], None] | None = None,
        run_name: str | None = None,
        prior_run_id: str | None = None,
        flake_check: bool = False,
        retest: dict[str, Any] | None = None,
        run_ctx: _RunExecutionContext | None = None,
    ) -> RunExecutionSummary:
        """Evaluate check outputs, generate reports atomically, and handle Partial recovery."""
        _prov = plan.provenance
        extra_draft_roots: list[Path] = []
        for plan_chk in getattr(plan, "checks", []) or []:
            chk_spec = getattr(plan_chk, "execution_spec", None) or {}
            d_dir = chk_spec.get("draft_dir")
            if isinstance(d_dir, str) and d_dir:
                d_path = Path(d_dir)
                if d_path not in extra_draft_roots:
                    extra_draft_roots.append(d_path)
        prov_binding = (
            _prov.get("draft_binding")
            if isinstance(_prov, dict)
            else getattr(_prov, "draft_binding", None)
        )
        if isinstance(prov_binding, dict) and isinstance(prov_binding.get("draft_dir"), str):
            d_path = Path(prov_binding["draft_dir"])
            if d_path not in extra_draft_roots:
                extra_draft_roots.append(d_path)
        prov_draft_dir = (
            _prov.get("draft_dir")
            if isinstance(_prov, dict)
            else getattr(_prov, "draft_dir", None)
        )
        if isinstance(prov_draft_dir, str) and prov_draft_dir:
            d_path = Path(prov_draft_dir)
            if d_path not in extra_draft_roots:
                extra_draft_roots.append(d_path)
        assertion_analysis = self._analyze_pytest_assertions(
            source_path=source_path,
            check_details=check_details,
            extra_roots=extra_draft_roots,
        )
        # Aggregate measured coverage from attempt records (ASTA-210). Absent
        # or malformed coverage stays unmeasured — never estimated.
        attempt_coverages: list[CoverageReport] = []
        for detail in check_details:
            for attempt in detail.get("attempts", []) if isinstance(detail, dict) else []:
                raw_cov = attempt.get("coverage") if isinstance(attempt, dict) else None
                if isinstance(raw_cov, dict):
                    try:
                        attempt_coverages.append(CoverageReport.from_dict(raw_cov))
                    except (KeyError, TypeError, ValueError):
                        continue
        run_coverage = merge_coverage_reports(attempt_coverages)
        # Quality gates come from the approved plan provenance (bound into
        # the content hash at plan time), never the mutable config at run
        # time — loosening asta.toml after approval cannot change verdicts.
        if isinstance(_prov, dict):
            gates_config = dict(_prov.get("quality_gates") or {})
        else:
            gates_config = dict(getattr(_prov, "quality_gates", None) or {})
        # Security findings (ASTA-213) ride attempt records into the summary.
        security_findings: list[dict[str, Any]] = []
        for detail in check_details:
            if not isinstance(detail, dict):
                continue
            for attempt in detail.get("attempts", []) or []:
                if not isinstance(attempt, dict):
                    continue
                for finding in attempt.get("security_findings", []) or []:
                    if isinstance(finding, dict):
                        enriched = dict(finding)
                        enriched.setdefault("capability_id", detail.get("capability_id"))
                        security_findings.append(enriched)
        # Mutation results (M5b) ride attempt records; latest attempt per
        # check wins.  Survivors become proposed test cases (never
        # defects) before reports are generated so reports can list them.
        mutation_results: list[Any] = []
        mutation_test_type = "unit"
        for detail in check_details:
            if not isinstance(detail, dict):
                continue
            latest_mutation = None
            for attempt in detail.get("attempts", []) or []:
                if isinstance(attempt, dict) and isinstance(
                    attempt.get("mutation"), dict
                ):
                    latest_mutation = attempt["mutation"]
            if latest_mutation is None:
                continue
            try:
                from asta.mutation.models import MutationResult

                parsed = MutationResult.model_validate(latest_mutation)
            except Exception:
                continue
            parsed.run_id = run_id
            parsed.project_id = project.id
            parsed.capability_id = (
                parsed.capability_id or str(detail.get("capability_id") or "")
            )
            parsed.check_key = str(detail.get("key") or detail.get("check_key") or "")
            if detail.get("test_type") in {"unit", "integration"}:
                mutation_test_type = str(detail["test_type"])
            mutation_results.append(parsed)
        run_mutation: dict[str, Any] | None = None
        if mutation_results and not cancelled:
            try:
                from asta.mutation.service import suggest_cases_for_survivors
                from asta.mutation.storage import record_mutation_result

                suggest_cases_for_survivors(
                    self.workspace_path, project.id, mutation_results,
                    test_type=mutation_test_type,
                )
                for parsed in mutation_results:
                    record_mutation_result(
                        self.workspace_path, project.id, parsed
                    )
            except Exception:
                logger.warning(
                    "Mutation survivor suggestion/storage failed for run %s",
                    run_id, exc_info=True,
                )
        if mutation_results:
            from asta.mutation.models import aggregate_results

            aggregate = aggregate_results(mutation_results)
            # Only a measured aggregate enters the summary/evaluator;
            # otherwise mutation_score stays "not measured".
            if aggregate is not None and aggregate.get("measured"):
                run_mutation = aggregate
        from asta.protocols.reporting import summarize_protocol_async

        run_protocol_async = summarize_protocol_async(check_details)
        from asta.m5d.reporting import summarize_m5d

        run_m5d = summarize_m5d(check_details)
        from asta.mobile.reporting import summarize_mobile

        run_mobile = summarize_mobile(check_details)
        # Journal fetched while mock sidecars are still up; cleanup
        # happens in the finally paths below / execute_run finally.
        run_mocks = self._fetch_mock_verification(run_ctx)
        run_eval: RunEvaluation = self.evaluator.evaluate_run(
            check_evaluations,
            tested_scope=selected_types,
            assertion_analysis=assertion_analysis,
            coverage=run_coverage,
            quality_gates=gates_config or None,
            mutation=run_mutation,
            mocks=run_mocks,
        )
        cleanup_summary = {
            "cleanup_ok": all(r.get("cleanup_ok", False) for r in cleanup_reports),
            "attempts": cleanup_reports,
        }
        included_cap_ids = {c.capability_id for c in plan.get_included_checks()}
        excluded_checks = sorted(
            {
                *[
                    c.key if c.capability_id in included_cap_ids else c.capability_id
                    for c in plan.get_excluded_checks()
                ],
                *(getattr(binding, "excluded_checks", None) or []),
            }
        )
        source_unchanged = source_hash_before == source_hash_after

        if cancelled:
            try:
                self.state_machine.cancel_run(run_id, reason="Run cancelled during execution")
                summary = RunExecutionSummary(
                    run_id=run_id,
                    project_id=project.id,
                    project_name=project.name,
                    plan_revision=plan.plan_revision,
                    content_hash=plan.content_hash,
                    binding_id=binding.binding_id,
                    status=RunState.CANCELLED.value,
                    verdict=run_eval.overall_verdict.value,
                    quality_disposition=run_eval.quality_disposition.value,
                    started_at=started_at,
                    completed_at=utc_now_iso(),
                    scope_types=selected_types,
                    checks_total=len(check_evaluations),
                    passed_count=run_eval.status_counts[AttemptStatus.PASSED.value],
                    failed_count=run_eval.status_counts[AttemptStatus.FAILED.value],
                    flaky_count=run_eval.status_counts[AttemptStatus.FLAKY.value],
                    skipped_count=run_eval.status_counts[AttemptStatus.SKIPPED.value],
                    blocked_count=run_eval.status_counts[AttemptStatus.BLOCKED.value],
                    unsupported_count=run_eval.status_counts[AttemptStatus.UNSUPPORTED.value],
                    inconclusive_count=run_eval.status_counts[AttemptStatus.INCONCLUSIVE.value],
                    error_count=run_eval.status_counts[AttemptStatus.ERROR.value],
                    source_hash_before=source_hash_before,
                    source_hash_after=source_hash_after,
                    source_unchanged=source_unchanged,
                    worker_started=True,
                    cleanup=cleanup_summary,
                    unmeasured=run_eval.unmeasured,
                    checks=check_details,
                    excluded_checks=excluded_checks,
                    quality_reason=run_eval.quality_reason,
                    partial_reason=None,
                    exit_code=3,
                    coverage=run_eval.coverage.to_dict() if run_eval.coverage else None,
                    quality_gates=run_eval.quality_gates,
                    security_findings=security_findings,
                    mutation=run_eval.mutation,
                    mocks=run_eval.mocks,
                    protocol_async=run_protocol_async,
                    m5d=run_m5d,
                    mobile=run_mobile,
                    run_name=run_name,
                    prior_run_id=prior_run_id,
                    flake_check=flake_check,
                    retest=retest,
                )
                self.state_machine.snapshot(run_id)
                attach_case_results(summary, plan)
                write_run_json_summary(self.workspace_path, project, summary.to_dict())
                if run_canaries is not None:
                    run_canaries.clear()
                return summary
            finally:
                from asta.worker.result_parser import set_transient_run_canaries

                set_transient_run_canaries(run_id, ())
                if run_ctx is not None:
                    self._cleanup_run_sidecars(run_ctx, progress_cb=progress_cb)

        run_success = run_eval.overall_verdict.value in ("Passed in tested scope", "No result")
        blocked_count = run_eval.status_counts[AttemptStatus.BLOCKED.value]
        total_checks = len(check_evaluations)
        if total_checks == 0:
            provisional_status = RunState.NO_RESULT.value
        elif blocked_count == total_checks and not run_success:
            provisional_status = RunState.BLOCKED.value
        elif run_success:
            provisional_status = RunState.COMPLETED.value
        else:
            provisional_status = RunState.FAILED.value

        exit_code = (
            0
            if run_eval.overall_verdict.value == "Passed in tested scope"
            else (1 if run_eval.overall_verdict.value == "Failures found" else 2)
        )
        # Quality-gate breach with fail_on_gate_breach (default) forces exit 1
        # even when every check passed (ASTA-210 confirmed decision 3).
        if run_eval.quality_gates and run_eval.quality_gates.get("exit_code") == 1:
            exit_code = 1
        summary = RunExecutionSummary(
            run_id=run_id,
            project_id=project.id,
            project_name=project.name,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            binding_id=binding.binding_id,
            status=provisional_status,
            verdict=run_eval.overall_verdict.value,
            quality_disposition=run_eval.quality_disposition.value,
            started_at=started_at,
            completed_at=utc_now_iso(),
            scope_types=selected_types,
            checks_total=total_checks,
            passed_count=run_eval.status_counts[AttemptStatus.PASSED.value],
            failed_count=run_eval.status_counts[AttemptStatus.FAILED.value],
            flaky_count=run_eval.status_counts[AttemptStatus.FLAKY.value],
            skipped_count=run_eval.status_counts[AttemptStatus.SKIPPED.value],
            blocked_count=blocked_count,
            unsupported_count=run_eval.status_counts[AttemptStatus.UNSUPPORTED.value],
            inconclusive_count=run_eval.status_counts[AttemptStatus.INCONCLUSIVE.value],
            error_count=run_eval.status_counts[AttemptStatus.ERROR.value],
            source_hash_before=source_hash_before,
            source_hash_after=source_hash_after,
            source_unchanged=source_unchanged,
            worker_started=True,
            cleanup=cleanup_summary,
            unmeasured=run_eval.unmeasured,
            checks=check_details,
            excluded_checks=excluded_checks,
            quality_reason=run_eval.quality_reason,
            partial_reason=None,
            exit_code=exit_code,
            coverage=run_eval.coverage.to_dict() if run_eval.coverage else None,
            quality_gates=run_eval.quality_gates,
            security_findings=security_findings,
            mutation=run_eval.mutation,
            mocks=run_eval.mocks,
            protocol_async=run_protocol_async,
                    m5d=run_m5d,
                    mobile=run_mobile,
            run_name=run_name,
            prior_run_id=prior_run_id,
            flake_check=flake_check,
            retest=retest,
        )
        if run_eval.coverage is not None:
            try:
                self.persistence.store_coverage_metrics(run_id, summary.coverage or {})
            except Exception:
                pass  # metrics table is supplementary; run summary remains authoritative

        canary_tuple = tuple(c for c in (run_canaries or []) if c)
        from asta.worker.result_parser import set_transient_run_canaries

        set_transient_run_canaries(run_id, canary_tuple)
        try:
            attach_case_results(summary, plan)
            write_run_json_summary(self.workspace_path, project, summary.to_dict())
            ReportComposer(self.workspace_path).generate(
                summary.to_dict(),
                project.to_dict(),
                extra_canaries=canary_tuple,
            )
            ok_complete, complete_msg = self.state_machine.complete_run(
                run_id, worker_id, run_success
            )
            if not ok_complete:
                raise RuntimeError(f"State transition to final state failed: {complete_msg}")
            db_row = self.state_machine.get_run_status(run_id)
            actual_status = db_row["state"] if db_row else provisional_status
            if actual_status != summary.status:
                summary.status = actual_status
                attach_case_results(summary, plan)
                write_run_json_summary(self.workspace_path, project, summary.to_dict())
            snap_id = self.state_machine.snapshot(run_id)
            if not snap_id:
                raise RuntimeError(f"Failed to record post-run snapshot for {run_id}")
            self.audit.run_completed(
                run_id,
                summary.status,
                total_checks,
                run_eval.status_counts[AttemptStatus.PASSED.value],
                run_eval.status_counts[AttemptStatus.FAILED.value],
                worker_id,
            )
        except Exception as exc:
            cur_row = self.state_machine.get_run_status(run_id)
            if cur_row and cur_row.get("state") == RunState.CANCELLED.value:
                summary.status = RunState.CANCELLED.value
                summary.exit_code = 3
                try:
                    attach_case_results(summary, plan)
                    write_run_json_summary(self.workspace_path, project, summary.to_dict())
                except Exception:
                    pass
            else:
                partial_reason = f"Post-run reporting/persistence failed: {type(exc).__name__}: {exc}"
                ok_partial, partial_msg = self.state_machine.mark_partial(
                    run_id, worker_id, partial_reason
                )
                if not ok_partial:
                    partial_reason = f"{partial_reason} (mark_partial fallback: {partial_msg})"
                summary.status = RunState.PARTIAL.value
                summary.quality_disposition = QualityDisposition.NEEDS_REVIEW.value
                summary.partial_reason = partial_reason
                summary.exit_code = 2
                self.audit.logger.log_event(
                    event_type=AuditEventType.RUN_PARTIAL,
                    severity=AuditSeverity.WARNING,
                    actor_type=AuditActorType.SYSTEM,
                    actor_id=worker_id,
                    actor_source="worker_runner",
                    entity_type="run",
                    entity_id=run_id,
                    action="mark_partial",
                    reason=partial_reason,
                    outcome="failure",
                    metadata={
                        "project_id": project.id,
                        "verdict": summary.verdict,
                        "quality_disposition": summary.quality_disposition,
                    },
                )
                try:
                    self.state_machine.snapshot(run_id)
                except Exception:
                    pass
                try:
                    attach_case_results(summary, plan)
                    write_run_json_summary(self.workspace_path, project, summary.to_dict())
                except Exception:
                    pass
        finally:
            set_transient_run_canaries(run_id, ())
            if run_ctx is not None:
                self._cleanup_run_sidecars(run_ctx, progress_cb=progress_cb)
            else:
                if self._service_sidecar_manager is not None:
                    if progress_cb:
                        progress_cb("Cleaning up service sidecars...")
                    self._service_sidecar_manager.cleanup_all()
                    self._service_sidecar_manager = None
                if self._sidecar_started:
                    if progress_cb:
                        progress_cb("Cleaning up sidecar...")
                    self._cleanup_sidecar(self._sidecar_container, self._sidecar_network)
                    self._sidecar_started = False
        if run_canaries is not None:
            run_canaries.clear()
        return summary

    def rerun_project(
        self,
        *,
        project: Project,
        selected_types: list[str],
        prior_run_id: str | None = None,
        progress_cb: Callable[[str], None] | None = None,
        flake_check: bool = False,
        plan_selector: int | str | None = None,
        run_name: str | None = None,
        **kwargs: Any,
    ) -> RunExecutionSummary:
        """Revalidate approvals and rerun a paused or completed project without overwriting prior history.

        If flake_check=True, only rerun checks that were marked as Flaky in the prior run.
        """
        from asta.capability import CapabilityRegistry

        try:
            normalized_run_name = validate_run_name_available(
                self.workspace_path, project, run_name
            )
        except ValueError as exc:
            raise PreflightError(str(exc), exit_code=2) from exc

        plan = project.get_plan(self.workspace_path, plan_selector)
        if plan is None:
            if plan_selector is not None:
                raise PreflightError(
                    f"Plan '{plan_selector}' not found for project '{project.name}'. Run 'asta plan --list' to inspect plans."
                )
            raise PreflightError(
                "No saved plan found. Run 'asta plan <path> --types unit,integration' before rerunning."
            )

        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), self.workspace_path)
        binding = workflow.binding_manager.get_binding_for_plan(
            project.name, plan.plan_revision, plan.content_hash
        )
        included_checks = validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=selected_types,
            adapter_registry=self.adapter_registry,
            plan_override_explicit=plan_selector is not None,
        )
        assert binding is not None

        latest_db_run = self.state_machine.engine.get_latest_run(project.id)
        if (
            prior_run_id
            and latest_db_run
            and latest_db_run["run_id"] == prior_run_id
            and latest_db_run["state"] == RunState.PAUSED.value
        ):
            return self._resume_paused_run(
                project=project,
                plan=plan,
                binding=binding,
                selected_types=selected_types,
                included_checks=included_checks,
                run_id=prior_run_id,
                progress_cb=progress_cb,
                max_workers=kwargs.get("max_workers"),
            )

        # If flake_check mode, load prior run and filter to only flaky checks
        if flake_check and prior_run_id:
            included_checks = self._filter_flaky_checks(prior_run_id, included_checks)
            if progress_cb:
                progress_cb(f"Flake check mode: rerunning {len(included_checks)} flaky check(s) from run {prior_run_id}")

        self.audit.logger.log_event(
            event_type=AuditEventType.RERUN_REQUESTED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="cli-user",
            actor_source="cli",
            entity_type="project",
            entity_id=project.id,
            action="rerun",
            reason="User requested rerun; prior run and attempt history preserved",
            metadata={"prior_run_id": prior_run_id, "plan_revision": plan.plan_revision, "flake_check": flake_check},
        )
        summary = self.execute_run(
            project=project,
            selected_types=selected_types,
            progress_cb=progress_cb,
            plan_selector=plan_selector,
            run_name=normalized_run_name,
            fail_fast=bool(kwargs.get("fail_fast", False)),
            timeout_override=kwargs.get("timeout_override"),
            keep_artifacts_on_fail=bool(kwargs.get("keep_artifacts_on_fail", False)),
            explicit_check_keys=(
                {c.key for c in included_checks} if flake_check and prior_run_id else None
            ),
            prior_run_id=prior_run_id,
            flake_check=flake_check,
            max_workers=kwargs.get("max_workers"),
            case_node_selectors=kwargs.get("case_node_selectors"),
            retest=kwargs.get("retest"),
        )
        # Annotate link to prior run in persisted JSON without altering prior run files.
        summary_dict = summary.to_dict()
        summary_dict["prior_run_id"] = prior_run_id
        summary_dict["flake_check"] = flake_check
        if kwargs.get("retest") is not None:
            summary_dict["retest"] = kwargs["retest"]
        try:
            write_run_json_summary(self.workspace_path, project, summary_dict)
        except Exception:
            pass
        return summary

    def _filter_flaky_checks(self, prior_run_id: str, included_checks: list[PlanCheck]) -> list[PlanCheck]:
        """Filter checks to only those that were Flaky in the prior run."""
        flaky_check_keys = set()

        # Check SQLite state machine for flaky checks
        prior_checks = self.state_machine.engine.get_checks_for_run(prior_run_id)
        for check in prior_checks:
            if check.get("state") == "Flaky" or check.get("status") == "Flaky":
                flaky_check_keys.add(check.get("check_key"))

        # Also check persisted JSON summary for flaky checks (status == "Flaky")
        runs_dir = self.workspace_path / ".asta" / "projects"
        for project_dir in runs_dir.iterdir():
            if not project_dir.is_dir():
                continue
            run_file = project_dir / "runs" / f"run_{prior_run_id}.json"
            if run_file.exists():
                try:
                    import json
                    run_data = json.loads(run_file.read_text())
                    for check in run_data.get("checks", []):
                        if check.get("status") == "Flaky":
                            flaky_check_keys.add(check.get("check_key"))
                except (OSError, json.JSONDecodeError):
                    pass

        if not flaky_check_keys:
            # No flaky checks found, return empty list
            return []

        return [c for c in included_checks if c.key in flaky_check_keys]

    def _resume_paused_run(
        self,
        *,
        project: Project,
        plan: Plan,
        binding: ApprovalBinding,
        selected_types: list[str],
        included_checks: list[PlanCheck],
        run_id: str,
        progress_cb: Callable[[str], None] | None = None,
        max_workers: int | None = None,
    ) -> RunExecutionSummary:
        effective_max_workers = (
            max_workers if max_workers is not None else project.config.max_workers
        )
        if (
            isinstance(effective_max_workers, bool)
            or not isinstance(effective_max_workers, int)
            or effective_max_workers < 1
            or effective_max_workers > MAX_WORKERS_LIMIT
        ):
            raise PreflightError(
                f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}, got {effective_max_workers!r}.",
                exit_code=2,
            )

        source_path = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(source_path)

        prereq_blocker = self._check_target_prerequisites(project, included_checks)
        if prereq_blocker:
            raise BlockedExecutionError(prereq_blocker, run_id=run_id, exit_code=2)
        worker_ok, worker_reason, image_prov = self._check_docker_worker_ready(run_id)
        if not worker_ok:
            raise BlockedExecutionError(worker_reason, run_id=run_id, exit_code=2)

        # Phase 1: Prepare environment caches (read-write install -> read-only execution)
        if progress_cb:
            progress_cb("Preparing test environments (installing dependencies)...")

        prepared_caches = self._prepare_environments(
            project, included_checks, source_path, progress_cb
        )

        worker_id = f"worker_{uuid.uuid4().hex[:10]}"
        run_ctx = _RunExecutionContext(
            run_id=run_id,
            worker_id=worker_id,
            source_path=source_path,
            max_workers=effective_max_workers,
        )
        self._start_run_sidecars(run_ctx, included_checks, progress_cb)

        finalized = False
        try:
            ok, msg, _info = self.state_machine.resume(run_id, worker_id)
            if not ok:
                raise RuntimeError(f"Failed to resume paused run {run_id}: {msg}")
            if not self.state_machine.start_checks(run_id, worker_id):
                raise RuntimeError(f"Failed to transition resumed run {run_id} to RUNNING")

            self.audit.logger.log_event(
                event_type=AuditEventType.RUN_RESUMED,
                severity=AuditSeverity.INFO,
                actor_type=AuditActorType.USER,
                actor_id="cli-user",
                actor_source="cli",
                entity_type="run",
                entity_id=run_id,
                action="resume",
                reason="Resuming paused run from preserved checkpoint",
            )

            check_by_key = {c.key: c for c in included_checks}
            check_by_cap = {c.capability_id: c for c in included_checks}
            db_checks = self.state_machine.engine.get_checks_for_run(run_id)
            run_row = self.state_machine.get_run_status(run_id)
            prior_run_name = (run_row or {}).get("run_name")

            work_items: list[dict[str, Any]] = []
            for idx, db_chk in enumerate(db_checks):
                cid = db_chk["check_id"]
                cap_id = db_chk["capability_id"]
                plan_check = check_by_key.get(db_chk.get("check_key")) or check_by_cap.get(cap_id)
                if plan_check is None:
                    continue

                prior_attempts = self.state_machine.engine.get_attempts_for_check(cid)
                pending_att = next(
                    (
                        att
                        for att in reversed(prior_attempts)
                        if att["state"] == AttemptState.PENDING.value
                    ),
                    None,
                )
                completed_prior = [
                    att for att in prior_attempts if att["state"] != AttemptState.PENDING.value
                ]
                prior_evals = [
                    AttemptEvaluation(
                        status=(
                            AttemptStatus(att["state"])
                            if att["state"] in {s.value for s in AttemptStatus}
                            else AttemptStatus.ERROR
                        ),
                        expectation_source=self.evaluator.evaluate_attempt(
                            adapter_output=None,
                            expectation_source=plan_check.execution_spec.get("expectation_source"),
                        ).expectation_source,
                        reason=att.get("error_message")
                        or f"Prior attempt {att['attempt_number']}: {att['state']}",
                        evidence_verified=bool(att.get("evidence_hash")),
                        authoritative_oracle=True,
                    )
                    for att in completed_prior
                ]
                attempt_records = [
                    {
                        "attempt_id": att["attempt_id"],
                        "attempt_number": att["attempt_number"],
                        "status": att["state"],
                        "exit_code": att.get("exit_code"),
                        "duration_seconds": att.get("duration_seconds", 0),
                    }
                    for att in completed_prior
                ]
                if db_chk["state"] in (CheckState.QUEUED.value, CheckState.PENDING.value):
                    next_num = (
                        int(pending_att["attempt_number"])
                        if pending_att is not None
                        else len(completed_prior) + 1
                    )
                    work_items.append(
                        {
                            "idx": idx,
                            "check_id": cid,
                            "plan_check": plan_check,
                            "prior_evals": prior_evals,
                            "prior_records": attempt_records,
                            "pending_attempt_id": pending_att["attempt_id"] if pending_att else None,
                            "start_attempt_num": next_num,
                            "max_attempts_override": next_num,
                            "is_resume": True,
                        }
                    )
                else:
                    chk_eval = self.evaluator.evaluate_check_attempts(
                        check_id=cid,
                        check_key=plan_check.key,
                        capability_id=cap_id,
                        attempts=prior_evals,
                    )
                    work_items.append(
                        {
                            "idx": idx,
                            "already_terminal": True,
                            "chk_eval": chk_eval,
                            "detail": self._build_check_detail_record(
                                check_id=cid,
                                plan_check=plan_check,
                                chk_eval=chk_eval,
                                attempt_records=attempt_records,
                            ),
                        }
                    )

            check_evaluations, check_details, cleanup_reports, cancelled = (
                self._execute_checks_pool(
                    run_ctx=run_ctx,
                    project_id=project.id,
                    work_items=work_items,
                    prepared_caches=prepared_caches,
                    image_prov=image_prov,
                    explicit_timeout_assertion=False,
                    timeout_override=None,
                    keep_artifacts_on_fail=False,
                    fail_fast=False,
                    progress_cb=progress_cb,
                )
            )

            source_hash_after = compute_source_tree_hash(source_path)
            if source_hash_before != source_hash_after:
                raise SecurityIntegrityError("Target source hash changed during resumed execution")

            run_row = self.state_machine.get_run_status(run_id)
            finalized = True
            return self._finalize_execution_summary(
                run_id=run_id,
                worker_id=worker_id,
                project=project,
                plan=plan,
                binding=binding,
                selected_types=selected_types,
                source_path=source_path,
                source_hash_before=source_hash_before,
                source_hash_after=source_hash_after,
                started_at=(run_row or {}).get("started_at") or utc_now_iso(),
                check_evaluations=check_evaluations,
                check_details=check_details,
                cleanup_reports=cleanup_reports,
                cancelled=cancelled,
                run_canaries=run_ctx.run_canaries,
                progress_cb=progress_cb,
                run_name=prior_run_name,
                run_ctx=run_ctx,
            )
        except BaseException as exc:
            if not finalized:
                try:
                    self.state_machine.mark_partial(
                        run_id, worker_id, f"Resumed execution aborted: {type(exc).__name__}: {exc}"
                    )
                except Exception:
                    pass
                try:
                    self.state_machine.engine.release_worker_slot(worker_id)
                except Exception:
                    pass
            raise
        finally:
            if not finalized:
                self._cleanup_run_sidecars(run_ctx, progress_cb=progress_cb)

    def _preserve_failed_scratch(
        self,
        scratch_dir: Path,
        *,
        run_id: str,
        attempt_id: str,
        extra_canaries: tuple[str, ...] = (),
    ) -> Path | None:
        """Copy non-symlink scratch outputs on failure before sandbox cleanup deletes them."""
        import shutil

        dest_dir = self.workspace_path / ".asta" / "artifacts" / "failed_scratch" / run_id / attempt_id
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            for item in scratch_dir.rglob("*"):
                if item.is_symlink() or not item.is_file():
                    continue
                if _is_ephemeral_auth_file(item):
                    continue  # ASTA-214: session material is never persisted
                if extra_canaries:
                    # C2: any preserved file embedding session material is
                    # quarantined; oversized files are not copied either.
                    try:
                        if item.stat().st_size > 25 * 1024 * 1024:
                            continue
                        if _contains_any_canary(item.read_bytes(), extra_canaries):
                            continue
                    except OSError:
                        continue
                rel = item.relative_to(scratch_dir)
                target = dest_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
            return dest_dir
        except OSError as exc:
            logger.warning("Failed to preserve failed scratch for %s: %s", attempt_id, exc)
            return None

    def _parse_non_api_adapter_output(
        self,
        *,
        plan_check: PlanCheck,
        exit_code: int,
        duration_seconds: float,
        stdout: str,
        stderr: str,
        junit_xml_bytes: bytes | None,
        timed_out: bool,
        killed: bool,
        cancelled: bool,
        worker_meta_bytes: bytes | None,
        artifact_refs: dict[str, Any],
        axe_json_bytes: bytes | None = None,
        scan_json_bytes: bytes | None = None,
        jest_json_bytes: bytes | None = None,
        mutation_json_bytes: bytes | None = None,
    ) -> Any:
        """Dispatch raw execution evidence to the approved non-API language adapter."""
        return _parse_non_api_adapter_output_fn(
            pytest_adapter=self.pytest_adapter,
            plan_check=plan_check,
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
            axe_json_bytes=axe_json_bytes,
            scan_json_bytes=scan_json_bytes,
            jest_json_bytes=jest_json_bytes,
            mutation_json_bytes=mutation_json_bytes,
        )

    def _start_playwright_egress_proxy(
        self,
        *,
        run_id: str,
        attempt_id: str,
        network_cfg: dict[str, Any],
        shared_network_name: str | None = None,
    ) -> tuple[Any, str, Any, Any, str, DockerSandbox]:
        """Start an allowlisted HTTP/CONNECT proxy bridging an internal browser network.

        If shared_network_name is provided, the proxy will be attached to that network
        instead of creating a new internal network, allowing Playwright to reach both
        internal sidecar services and allowlisted external targets.
        """
        proxy_sandbox = self._create_sandbox(run_id=run_id, image=self.worker_image)
        client = proxy_sandbox._client
        internal_net_name = f"asta-pw-{attempt_id}"
        egress_net_name = f"asta-pw-egress-{attempt_id}"
        internal_net = None
        attach_net = None
        egress_net = None
        proxy_container = None
        try:
            if shared_network_name:
                # Borrow the existing run-scoped sidecar network for internal browser <-> proxy/sidecar traffic,
                # while keeping a dedicated external egress bridge so external targets still resolve.
                try:
                    attach_net = client.networks.get(shared_network_name)
                    internal_net_name = shared_network_name
                except Exception:
                    internal_net = client.networks.create(
                        name=internal_net_name,
                        driver="bridge",
                        internal=True,
                        enable_ipv6=False,
                        attachable=False,
                        labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "playwright-net"},
                    )
                    attach_net = internal_net
            else:
                internal_net = client.networks.create(
                    name=internal_net_name,
                    driver="bridge",
                    internal=True,
                    enable_ipv6=False,
                    attachable=False,
                    labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "playwright-net"},
                )
                attach_net = internal_net
            egress_net = client.networks.create(
                name=egress_net_name,
                driver="bridge",
                internal=False,
                enable_ipv6=False,
                attachable=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "playwright-egress"},
            )
            allow_loopback = bool(network_cfg.get("allow_loopback_targets", False))
            req = ExecutionRequest(
                command=[
                    "python",
                    "-m",
                    "asta.worker.egress",
                    "--proxy-config",
                    "/workspace/outputs/proxy_policy.json",
                ],
                workdir="/workspace/outputs",
                env={},
                resource_limits=ResourceLimits(cpu_cores=0.5, memory_mb=256, disk_mb=64, max_processes=32),
                network_policy=NetworkPolicy(enabled=True, allow_loopback_targets=allow_loopback),
                mounts=[],
                timeout_seconds=300,
                extra_hosts={"host.docker.internal": "host-gateway"} if allow_loopback else None,
            )
            proxy_sandbox._network_name = egress_net_name
            proxy_sandbox._docker_mounts = proxy_sandbox._prepare_mounts([])
            assert proxy_sandbox.scratch_dir is not None
            (proxy_sandbox.scratch_dir / "proxy_policy.json").write_text(
                json.dumps(
                    {
                        "allowed_targets": list(network_cfg.get("allowed_targets") or []),
                        "allowed_hosts": list(network_cfg.get("allowed_hosts") or []),
                        "allow_private_targets": bool(network_cfg.get("allow_private_targets", False)),
                        "allow_loopback_targets": allow_loopback,
                        "translate_loopback_to_host_gateway": allow_loopback,
                    }
                ),
                encoding="utf-8",
            )
            host_cfg = proxy_sandbox._build_host_config(req)
            created = client.api.create_container(
                image=self.worker_image,
                command=req.command,
                working_dir=req.workdir,
                environment=proxy_sandbox._build_allowlisted_env({}),
                host_config=host_cfg,
                user="1000:1000",
                stdin_open=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "egress-proxy"},
            )
            proxy_alias = f"egress-proxy-{attempt_id}"
            proxy_container = client.containers.get(created["Id"])
            assert attach_net is not None
            attach_net.connect(proxy_container, aliases=[proxy_alias])
            proxy_container.start()
            # Wait briefly until the proxy listener binds :8888 so fast browser
            # workers do not race container startup with ERR_PROXY_CONNECTION_FAILED.
            import time as _time

            for _i in range(30):
                probe = proxy_container.exec_run(
                    [
                        "python",
                        "-c",
                        "import socket; s=socket.create_connection(('127.0.0.1', 8888), 0.3); s.close()",
                    ]
                )
                if getattr(probe, "exit_code", 1) == 0:
                    break
                _time.sleep(0.2)
            else:
                raise RuntimeError("Playwright egress proxy failed to bind port 8888 within timeout")
            return proxy_container, internal_net_name, internal_net, egress_net, f"http://{proxy_alias}:8888", proxy_sandbox
        except Exception:
            for obj in (proxy_container, internal_net, egress_net):
                if obj is not None:
                    try:
                        if hasattr(obj, "remove"):
                            obj.remove(force=True) if hasattr(obj, "kill") else obj.remove()
                    except Exception:
                        pass
            proxy_sandbox.cleanup()
            raise

    def _execute_single_attempt(
        self,
        *,
        run_id: str,
        worker_id: str,
        check_id: str,
        attempt_num: int,
        plan_check: PlanCheck,
        source_path: Path,
        image_prov: dict[str, Any],
        explicit_timeout_assertion: bool,
        cancel_check: Callable[[], bool],
        project_id: str | None = None,
        credential: str | None = None,
        auth_material: Any = None,
        reuse_attempt_id: str | None = None,
        timeout_override: int | None = None,
        keep_artifacts_on_fail: bool = False,
        env_cache_dir: Path | None = None,
        env_cache_vars: dict[str, str] | None = None,
        service_env: dict[str, str] | None = None,
        shared_network_name: str | None = None,
        sidecar_network_for_proxy: str | None = None,
    ) -> tuple[AttemptEvaluation, dict[str, Any], dict[str, Any]]:
        if reuse_attempt_id:
            attempt_id = reuse_attempt_id
            with self.state_machine.engine._db_transaction() as conn:
                conn.execute(
                    "UPDATE attempt_state_machine SET state = ?, worker_id = ?, started_at = ? WHERE attempt_id = ?",
                    (AttemptState.RUNNING.value, worker_id, utc_now_iso(), attempt_id),
                )
        else:
            attempt_id = f"att_{uuid.uuid4().hex[:14]}"
            self.state_machine.engine.create_attempt(attempt_id, check_id, attempt_num, worker_id)

        spec = plan_check.execution_spec
        limits_cfg = spec.get("limits", {})
        bound_timeout = int(limits_cfg.get("timeout_seconds", 300))
        effective_timeout = (
            min(bound_timeout, max(1, int(timeout_override)))
            if timeout_override is not None
            else bound_timeout
        )
        limits = ResourceLimits(
            cpu_cores=float(limits_cfg.get("cpu_cores", 2.0)),
            memory_mb=int(limits_cfg.get("memory_mb", 2048)),
            disk_mb=int(limits_cfg.get("disk_mb", 512)),
            max_processes=int(limits_cfg.get("max_processes", 50)),
            wall_clock_seconds=effective_timeout,
            output_mb=int(limits_cfg.get("output_mb", 5)),
        )
        is_api_check = plan_check.adapter_id in {
            "httpx_adapter", "schemathesis_adapter",
            "protocol_adapter", "async_adapter", "m5d_adapter",
            "mobile_adapter", "mobile_ios_adapter",
        }
        is_playwright = plan_check.adapter_id == "playwright_adapter"
        network_cfg = spec.get("network_policy", {})

        mounts = [MountSpec(source=str(source_path), target="/workspace/source", read_only=True)]
        if env_cache_dir is not None and env_cache_dir.exists():
            mounts.append(
                MountSpec(source=str(env_cache_dir), target="/workspace/env_cache", read_only=True)
            )
        draft_dir_raw = spec.get("draft_dir")
        if draft_dir_raw:
            draft_path = Path(str(draft_dir_raw))
            try:
                load_and_verify_draft_dir(
                    draft_path,
                    expected_hashes=spec.get("draft_file_hashes"),
                    expected_bundle_sha256=spec.get("draft_bundle_sha256"),
                )
            except (ValueError, OSError) as exc:
                raise PreflightError(
                    f"Draft integrity check failed before container launch for '{plan_check.capability_id}': {exc}",
                    exit_code=2,
                ) from exc
            mounts.append(
                MountSpec(
                    source=str(draft_path.resolve()),
                    target="/workspace/drafts",
                    read_only=True,
                )
            )

        req_env: dict[str, str] = {}
        if credential and is_api_check:
            req_env["ASTA_API_CREDENTIAL"] = credential
        if env_cache_vars:
            req_env.update(env_cache_vars)
        if service_env:
            req_env.update(service_env)
        if is_playwright:
            req_env["PLAYWRIGHT_JUNIT_OUTPUT_NAME"] = "/workspace/outputs/junit.xml"
            if spec.get("execution_mode") != "black_box_web":
                if spec.get("browser"):
                    req_env["ASTA_BROWSER"] = str(spec["browser"])
                if spec.get("viewports") is not None:
                    req_env["ASTA_VIEWPORTS"] = json.dumps(spec["viewports"])
                if spec.get("themes") is not None:
                    req_env["ASTA_THEMES"] = json.dumps(spec["themes"])
                if "responsive" in spec:
                    req_env["ASTA_RESPONSIVE"] = "true" if spec.get("responsive") else "false"
        if plan_check.adapter_id == "pytest_adapter":
            # coverage.py erases/writes its data file in CWD; /workspace/source
            # is read-only, so keep the data file in the outputs scratch.
            req_env["COVERAGE_FILE"] = "/workspace/outputs/.coverage"
            if draft_dir_raw or "PYTHONPATH" in req_env:
                raw_py = [seg for seg in req_env.get("PYTHONPATH", "").split(":") if seg]
                for seg in ("/workspace/source", "/workspace/drafts", "/opt/asta"):
                    if seg == "/workspace/drafts" and not draft_dir_raw:
                        continue
                    if seg not in raw_py:
                        raw_py.append(seg)
                req_env["PYTHONPATH"] = ":".join(raw_py)
        if plan_check.adapter_id == "mutmut_adapter":
            # Mutated code must be imported from the sandbox copy, never
            # from the read-only original mount.
            raw_py = [
                seg for seg in req_env.get("PYTHONPATH", "").split(":")
                if seg and seg != "/workspace/source"
            ]
            for seg in ("/workspace/env_cache/py", "/opt/asta"):
                if seg not in raw_py:
                    raw_py.append(seg)
            req_env["PYTHONPATH"] = ":".join(raw_py)
        if plan_check.adapter_id == "stryker_adapter":
            # Mutation worker imports ASTA from /opt/asta in the Node
            # image; original source must not shadow the mutated copy.
            raw_py = [
                seg for seg in req_env.get("PYTHONPATH", "").split(":")
                if seg and seg != "/workspace/source"
            ]
            if "/opt/asta" not in raw_py:
                raw_py.append("/opt/asta")
            req_env["PYTHONPATH"] = ":".join(raw_py)
        if plan_check.adapter_id == "mobile_adapter":
            # The sandbox allowlist env replaces the image ENV, so the
            # Android image PATH/ANDROID_HOME never reach the worker:
            # adb/emulator/maestro/avdmanager (installed by sdkmanager
            # under /opt/android-sdk) were "not found" despite being in
            # the image. Pass them explicitly (mirrors Dockerfile.android).
            req_env["PATH"] = (
                "/opt/android-sdk/cmdline-tools/latest/bin:"
                "/opt/android-sdk/platform-tools:/opt/android-sdk/emulator:"
                "/opt/maestro/bin:/usr/local/bin:/usr/bin:/bin"
            )
            req_env["ANDROID_HOME"] = "/opt/android-sdk"
            req_env["ANDROID_SDK_ROOT"] = "/opt/android-sdk"
            req_env["ANDROID_AVD_HOME"] = "/workspace/outputs/.android/avd"
            req_env["ANDROID_USER_HOME"] = "/workspace/outputs/.android"
            req_env["HOME"] = "/workspace/outputs"
            req_env["JAVA_HOME"] = "/usr/lib/jvm/java-17-openjdk-amd64"
        if plan_check.adapter_id == "go_test_adapter":
            # /tmp tmpfs may be mounted noexec in hardened Docker engines; keep
            # compiled Go test binaries and build cache inside writable outputs.
            req_env.setdefault("GOCACHE", "/workspace/outputs/.gocache")
            req_env["GOTMPDIR"] = "/workspace/outputs/.gotmp"
        if plan_check.adapter_id == "jest_adapter":
            req_env["JEST_JUNIT_OUTPUT_DIR"] = "/workspace/outputs"
            req_env["JEST_JUNIT_OUTPUT_NAME"] = "junit.xml"
        if plan_check.adapter_id == "jest_adapter" and spec.get("runner") == "vitest":
            # Vite writes bundled config temp files (`vitest.config.ts.timestamp-*.mjs`)
            # and cache files under `/workspace/source/...`; redirect those writes into
            # writable `/workspace/outputs/` so `/workspace/source` remains strictly `:ro`.
            existing_node_opts = req_env.get("NODE_OPTIONS", "").strip()
            import_flag = "--import=/workspace/outputs/.asta-vitest-ro.mjs"
            req_env["NODE_OPTIONS"] = (
                f"{existing_node_opts} {import_flag}".strip() if existing_node_opts else import_flag
            )
        if auth_material is not None and getattr(auth_material, "storage_state", None):
            # Path only — the session contents travel in the 0o600 scratch
            # file written below, never in env values or the spec (ASTA-214).
            req_env["ASTA_STORAGE_STATE"] = STORAGE_STATE_CONTAINER_PATH
        if plan_check.adapter_id == "security_adapter" and spec.get("tool") == "osv-scanner":
            # osv-scanner 1.9.2 caches its offline DB under $HOME; point it at
            # the Phase-1-synced read-only env cache, or fall back to the
            # image-baked offline DB when no cache is mounted.
            req_env["HOME"] = (
                "/workspace/env_cache/osv-home"
                if (env_cache_dir is not None and env_cache_dir.exists())
                else "/opt/asta-vuln/osv-home"
            )

        allow_loopback = bool(network_cfg.get("allow_loopback_targets", False))
        if is_api_check and allow_loopback:
            req_env["ASTA_HOST_GATEWAY"] = "host.docker.internal"

        workdir = str(spec.get("workdir") or "/workspace/source")
        if (
            not workdir.startswith(("/workspace/source", "/workspace/outputs"))
            or ".." in Path(workdir).parts
        ):
            workdir = "/workspace/source"

        req = ExecutionRequest(
            command=list(spec["command_argv"]),
            workdir=workdir,
            env=req_env,
            resource_limits=limits,
            network_policy=(
                NetworkPolicy(
                    enabled=bool(network_cfg.get("enabled", True)),
                    allowed_hosts=list(network_cfg.get("allowed_hosts", [])),
                    allow_dns=True,
                    scoped_api_egress=True,
                    allow_loopback_targets=allow_loopback,
                )
                if (is_api_check or is_playwright)
                else NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False)
            ),
            mounts=mounts,
            timeout_seconds=effective_timeout,
            output_format="json" if is_api_check else None,
            extra_hosts=(
                {**({"host.docker.internal": "host-gateway"}
                    if (is_api_check and allow_loopback) else {}),
                 # Emulator modem/netsim resolve localhost/::1 during
                 # boot; network=none containers may lack the entry
                 # (m6a-run-10 modem resolution failure).
                 **({"localhost": "127.0.0.1"}
                    if plan_check.adapter_id == "mobile_adapter"
                    else {})}
                or None
            ),
            # Always request /dev/kvm for mobile: on Windows the host has
            # no /dev/kvm path, but the Docker Desktop/WSL2 Linux VM may
            # provide it to containers. DockerSandbox retries without the
            # device if create/start rejects it (software accel fallback).
            devices=(
                ("/dev/kvm",)
                if plan_check.adapter_id == "mobile_adapter"
                else ()
            ),
        )

        sandbox_error: str | None = None
        proxy_state = None
        effective_shared_net = shared_network_name
        if (
            is_playwright
            and not effective_shared_net
            and self._sandbox_factory == self._default_sandbox_factory
        ):
            try:
                proxy_state = self._start_playwright_egress_proxy(
                    run_id=run_id,
                    attempt_id=attempt_id,
                    network_cfg=network_cfg,
                    shared_network_name=(
                        sidecar_network_for_proxy
                        if sidecar_network_for_proxy is not None
                        else (self._sidecar_network if self._sidecar_started else None)
                    ),
                )
                effective_shared_net = proxy_state[1]
                proxy_url = proxy_state[4]
                req_env["HTTP_PROXY"] = proxy_url
                req_env["HTTPS_PROXY"] = proxy_url
                if not allow_loopback:
                    req_env["NO_PROXY"] = "localhost,127.0.0.1"
            except Exception as exc:
                sandbox_error = f"Playwright egress proxy setup failed: {exc}"

        extra_keys = set(req_env.keys()) - {"ASTA_API_CREDENTIAL"}
        sandbox = self._create_sandbox(
            run_id=run_id,
            cancel_check=cancel_check,
            image=self._image_for_adapter(plan_check.adapter_id),
            shared_network_name=effective_shared_net,
            extra_allowed_env_keys=extra_keys or None,
        )
        junit_bytes: bytes | None = None
        jest_json_bytes: bytes | None = None
        worker_meta_bytes: bytes | None = None
        coverage_bytes: bytes | None = None
        measured_coverage: CoverageReport | None = None
        pw_media: list[tuple[str, str, bytes]] = []
        visual_eval = VisualLayoutEvaluation()
        axe_bytes: bytes | None = None
        scan_bytes: bytes | None = None
        mutation_bytes: bytes | None = None
        storage_state_scratch: Path | None = None
        auth_headers_scratch: Path | None = None
        attempt_canaries: tuple[str, ...] = tuple(
            c
            for c in ([credential] if credential else [])
            + list(getattr(auth_material, "canaries", ()) or ())
            if c
        )
        exec_result = None
        cleanup_report: dict[str, Any] = {}

        try:
            sandbox.prepare(req)
            if auth_material is not None and getattr(auth_material, "storage_state", None):
                scratch_root = getattr(sandbox, "scratch_dir", None)
                if scratch_root is not None:
                    storage_state_scratch = Path(scratch_root) / STORAGE_STATE_FILENAME
                    try:
                        _write_private_file(
                            storage_state_scratch, auth_material.storage_state_text()
                        )
                    except OSError:
                        pass
            if is_api_check:
                scratch_dir = sandbox.scratch_dir
                if scratch_dir is None:
                    raise RuntimeError("API worker has no isolated output workspace")
                cached_spec_name = spec.get("openapi_cached_file")
                if cached_spec_name:
                    if not project_id:
                        raise RuntimeError("Project ID is required to stage cached OpenAPI spec.")
                    spec_name = str(cached_spec_name)
                    if "/" in spec_name or "\\" in spec_name or ".." in spec_name:
                        raise SecurityIntegrityError(
                            f"Unsafe cached OpenAPI snapshot filename: {spec_name!r}"
                        )
                    cached_src = (
                        self.workspace_path
                        / ".asta"
                        / "projects"
                        / project_id
                        / "runs"
                        / spec_name
                    )
                    if not cached_src.is_file():
                        raise RuntimeError(
                            f"Bound OpenAPI snapshot '{spec_name}' is missing; regenerate plan."
                        )
                    cached_raw = cached_src.read_bytes()
                    if hashlib.sha256(cached_raw).hexdigest() != spec.get("openapi_sha256"):
                        raise SecurityIntegrityError(
                            f"Bound OpenAPI snapshot '{spec_name}' hash mismatch; regenerate plan."
                        )
                    (scratch_dir / "openapi_cached.json").write_bytes(cached_raw)
                api_input = scratch_dir / "api_input.json"
                api_input.write_text(
                    json.dumps({"spec": spec}, sort_keys=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                try:
                    os.chmod(api_input, 0o600)
                except OSError:
                    pass
            elif is_playwright and spec.get("execution_mode") == "black_box_web":
                scratch_dir = sandbox.scratch_dir
                if scratch_dir is None:
                    raise RuntimeError("Black-box Playwright worker has no isolated output workspace")
                from asta.worker.black_box_web_worker import stage_black_box_web_inputs

                if not project_id:
                    raise RuntimeError("Project ID is required to stage black-box Playwright inputs.")
                auth_cfg = spec.get("auth_session") if isinstance(spec.get("auth_session"), dict) else {}
                auth_headers_path_arg: str | None = None
                if auth_cfg.get("mode") in {"header_token", "token_exchange"} and credential:
                    auth_payload = build_playwright_auth_headers_payload(auth_cfg, credential)
                    auth_headers_scratch = Path(scratch_dir) / AUTH_HEADERS_FILENAME
                    _write_private_file(
                        auth_headers_scratch,
                        json.dumps(auth_payload, sort_keys=True, separators=(",", ":")),
                    )
                    auth_headers_path_arg = AUTH_HEADERS_CONTAINER_PATH
                stage_black_box_web_inputs(
                    scratch_dir=scratch_dir,
                    workspace_path=self.workspace_path,
                    project_id=project_id,
                    spec=spec,
                    storage_state_container_path=(
                        STORAGE_STATE_CONTAINER_PATH
                        if (auth_material is not None and getattr(auth_material, "storage_state", None))
                        else None
                    ),
                    auth_headers_container_path=auth_headers_path_arg,
                )
            elif plan_check.adapter_id in {"mutmut_adapter", "stryker_adapter"}:
                scratch_dir = sandbox.scratch_dir
                if scratch_dir is None:
                    raise RuntimeError("Mutation worker has no isolated output workspace")
                mutation_input = Path(scratch_dir) / "mutation_input.json"
                mutation_input.write_text(
                    json.dumps(
                        spec.get("mutation_input") or {},
                        sort_keys=True, separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                try:
                    os.chmod(mutation_input, 0o600)
                except OSError:
                    pass
            elif plan_check.adapter_id == "go_test_adapter" and getattr(sandbox, "scratch_dir", None):
                (Path(sandbox.scratch_dir) / ".gotmp").mkdir(parents=True, exist_ok=True)
                (Path(sandbox.scratch_dir) / ".gocache").mkdir(parents=True, exist_ok=True)
            elif (
                plan_check.adapter_id == "jest_adapter"
                and spec.get("runner") == "vitest"
                and getattr(sandbox, "scratch_dir", None)
            ):
                _stage_vitest_ro_preload(Path(sandbox.scratch_dir))
            exec_result = sandbox.execute(req)
            for _ephemeral in (storage_state_scratch, auth_headers_scratch):
                if _ephemeral is not None:
                    # Session material dies with the attempt: unlink before any
                    # preserve/collect path can see it.
                    try:
                        _ephemeral.unlink(missing_ok=True)
                    except OSError:
                        pass
            if not is_api_check and plan_check.adapter_id not in {
                "go_test_adapter",
                "security_adapter",
                "mutmut_adapter",
                "stryker_adapter",
            }:
                if plan_check.adapter_id == "dotnet_test_adapter":
                    try:
                        trx_name = next(
                            (a for a in (exec_result.artifacts or []) if a.endswith(".trx")),
                            "test_results.trx",
                        )
                        junit_bytes = sandbox.read_output_file(trx_name, max_bytes=10 * 1024 * 1024)
                    except ValueError as exc:
                        sandbox_error = str(exc)
                elif plan_check.adapter_id == "jest_adapter":
                    try:
                        junit_bytes = sandbox.read_output_file(
                            "junit.xml", max_bytes=10 * 1024 * 1024
                        )
                    except ValueError:
                        junit_bytes = None
                    try:
                        jest_json_bytes = sandbox.read_output_file(
                            "jest_results.json", max_bytes=10 * 1024 * 1024
                        )
                    except ValueError as exc:
                        if junit_bytes is None:
                            sandbox_error = str(exc)
                elif plan_check.adapter_id == "junit_adapter":
                    try:
                        junit_bytes = sandbox.read_output_file(
                            "junit.xml", max_bytes=10 * 1024 * 1024
                        )
                    except ValueError:
                        xml_parts: list[str] = []
                        for rel_art in sorted(exec_result.artifacts or []):
                            if rel_art.endswith(".xml") and (
                                rel_art.startswith("surefire-reports/")
                                or rel_art.startswith("test-results/")
                            ):
                                try:
                                    part_bytes = sandbox.read_output_file(
                                        rel_art, max_bytes=5 * 1024 * 1024
                                    )
                                except ValueError:
                                    continue
                                if re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", part_bytes, re.IGNORECASE):
                                    continue
                                try:
                                    elem = ET.fromstring(part_bytes.decode("utf-8"))
                                except (UnicodeDecodeError, ET.ParseError):
                                    continue
                                if elem.tag == "testsuites":
                                    for child in list(elem):
                                        xml_parts.append(ET.tostring(child, encoding="unicode"))
                                elif elem.tag == "testsuite":
                                    xml_parts.append(ET.tostring(elem, encoding="unicode"))
                        if xml_parts:
                            junit_bytes = (
                                "<testsuites>" + "".join(xml_parts) + "</testsuites>"
                            ).encode("utf-8")
                        else:
                            sandbox_error = "Required output file '/workspace/outputs/junit.xml' not found"
                else:
                    try:
                        junit_bytes = sandbox.read_output_file(
                            "junit.xml", max_bytes=10 * 1024 * 1024
                        )
                    except ValueError as exc:
                        sandbox_error = str(exc)
            try:
                worker_meta_bytes = sandbox.read_output_file(
                    "worker_meta.json", max_bytes=64 * 1024
                )
            except ValueError:
                pass
            coverage_rel = COVERAGE_OUTPUT_FILES.get(plan_check.adapter_id)
            if coverage_rel and not is_api_check:
                try:
                    coverage_bytes = sandbox.read_output_file(
                        coverage_rel, max_bytes=10 * 1024 * 1024
                    )
                except ValueError:
                    coverage_bytes = None
                if coverage_bytes is not None:
                    measured_coverage = parse_coverage_bytes(
                        plan_check.adapter_id, coverage_bytes
                    )
            # Playwright media evidence (ASTA-211 / M5a): collect layout audit,
            # screenshots, traces, videos, and axe JSON within per-kind and
            # 50 MB total check media caps. JSON evidence is ordered first so
            # large binaries never evict layout_audit.json or axe reports.
            if plan_check.adapter_id == "playwright_adapter" and exec_result is not None:
                media_caps = {
                    "screenshot": 10 * 1024 * 1024,
                    "trace": 25 * 1024 * 1024,
                    "video": 25 * 1024 * 1024,
                    "axe_results": 5 * 1024 * 1024,
                    "layout_audit": 5 * 1024 * 1024,
                }
                max_total_media_bytes = 50 * 1024 * 1024
                collected_media_bytes = 0
                pw_candidates: list[tuple[int, str, str]] = []
                for rel in sorted(exec_result.artifacts or []):
                    if not rel.startswith("pw_artifacts/"):
                        continue
                    if rel.endswith("storageState.json"):
                        continue  # ephemeral auth material is never evidence (ASTA-214)
                    lower = rel.lower()
                    if lower == "pw_artifacts/layout_audit.json":
                        kind = "layout_audit"
                        priority = 0
                    elif lower.startswith("pw_artifacts/visual__") and lower.endswith(".png"):
                        kind = "screenshot"
                        priority = 1
                    elif "axe" in lower and lower.endswith(".json"):
                        kind = "axe_results"
                        priority = 2
                    elif lower.endswith(".png"):
                        kind = "screenshot"
                        priority = 3
                    elif lower.endswith(".zip"):
                        kind = "trace"
                        priority = 4
                    elif lower.endswith(".webm"):
                        kind = "video"
                        priority = 5
                    else:
                        continue
                    pw_candidates.append((priority, rel, kind))
                for _priority, rel, kind in sorted(pw_candidates):
                    try:
                        media_bytes = sandbox.read_output_file(rel, max_bytes=media_caps[kind])
                    except ValueError:
                        continue
                    if media_bytes is None:
                        continue
                    if collected_media_bytes + len(media_bytes) > max_total_media_bytes:
                        logger.warning(
                            "Skipping %s (%d bytes): exceeds 50 MB total media cap for attempt %s",
                            rel,
                            len(media_bytes),
                            attempt_id,
                        )
                        continue
                    collected_media_bytes += len(media_bytes)
                    pw_media.append((rel, kind, media_bytes))
            if plan_check.adapter_id == "mobile_adapter" and exec_result is not None:
                collected = 0
                for rel in sorted(exec_result.artifacts or []):
                    if not rel.startswith("mobile_artifacts/") \
                            or not rel.lower().endswith(".png"):
                        continue
                    if len(pw_media) >= 50:
                        break
                    try:
                        media_bytes = sandbox.read_output_file(
                            rel, max_bytes=10 * 1024 * 1024)
                    except ValueError:
                        continue
                    if media_bytes is None or collected + len(media_bytes) > 50 * 1024 * 1024:
                        continue
                    collected += len(media_bytes)
                    pw_media.append((rel, "screenshot", media_bytes))
            if plan_check.adapter_id == "security_adapter" and not is_api_check:
                scan_rel = str(spec.get("output_path") or "")
                if scan_rel.startswith("/workspace/outputs/"):
                    scan_rel = scan_rel[len("/workspace/outputs/") :]
                else:
                    scan_rel = ""
                if scan_rel and ".." not in scan_rel.split("/"):
                    try:
                        scan_bytes = sandbox.read_output_file(
                            scan_rel, max_bytes=10 * 1024 * 1024
                        )
                    except ValueError:
                        scan_bytes = None
            if plan_check.adapter_id in {"mutmut_adapter", "stryker_adapter"} and not is_api_check:
                try:
                    mutation_bytes = sandbox.read_output_file(
                        "mutation.json", max_bytes=10 * 1024 * 1024
                    )
                except ValueError:
                    mutation_bytes = None
        except Exception as exc:
            sandbox_error = str(exc)
        finally:
            for _ephemeral in (storage_state_scratch, auth_headers_scratch):
                if _ephemeral is not None:
                    try:
                        _ephemeral.unlink(missing_ok=True)
                    except OSError:
                        pass
            if keep_artifacts_on_fail:
                failed_exec = (
                    exec_result is None
                    or exec_result.exit_code != 0
                    or exec_result.timed_out
                    or exec_result.killed
                )
                scratch_dir = getattr(sandbox, "scratch_dir", None)
                if failed_exec and scratch_dir is not None and scratch_dir.exists():
                    self._preserve_failed_scratch(
                        scratch_dir,
                        run_id=run_id,
                        attempt_id=attempt_id,
                        extra_canaries=attempt_canaries,
                    )
            sandbox.cleanup()
            if proxy_state is not None:
                proxy_container, _, internal_net, egress_net, _, proxy_sandbox = proxy_state
                cleanup_fns = [
                    lambda: proxy_container.kill(signal="SIGTERM"),
                    lambda: proxy_container.remove(v=True, force=True),
                ]
                if internal_net is not None:
                    cleanup_fns.append(lambda: internal_net.remove())
                if egress_net is not None:
                    cleanup_fns.append(lambda: egress_net.remove())
                cleanup_fns.append(proxy_sandbox.cleanup)
                for fn in cleanup_fns:
                    try:
                        fn()
                    except Exception:
                        pass
            # Drop the duplicate environment reference as soon as the container is gone.
            # The manager also wipes its per-check credential record in the outer finally.
            req.env.clear()
            cleanup_report = sandbox.last_cleanup_report
            self.audit.logger.log_event(
                event_type=(
                    AuditEventType.RUN_CANCELLED
                    if (exec_result and exec_result.cancelled)
                    else AuditEventType.ATTEMPT_COMPLETED
                ),
                severity=(
                    AuditSeverity.INFO if cleanup_report.get("cleanup_ok") else AuditSeverity.ERROR
                ),
                actor_type=AuditActorType.SYSTEM,
                actor_id=worker_id,
                actor_source="docker_sandbox",
                entity_type="attempt",
                entity_id=attempt_id,
                action="cleanup",
                reason="Sandbox cleanup verification",
                outcome="success" if cleanup_report.get("cleanup_ok") else "failure",
                metadata=cleanup_report,
            )

        stdout_text = exec_result.stdout if exec_result else ""
        stderr_text = exec_result.stderr if exec_result else (sandbox_error or "")
        secret_canaries = attempt_canaries
        if is_api_check:
            redacted_stdout, stdout_redacted = _redact_api_worker_stdout(
                stdout_text, extra_canaries=secret_canaries
            )
        else:
            redacted_stdout, stdout_redacted = SecretRedactor.redact_text(
                stdout_text, extra_canaries=secret_canaries
            )
        redacted_stderr, stderr_redacted = SecretRedactor.redact_text(
            stderr_text, extra_canaries=secret_canaries
        )
        redacted_junit: bytes | None = None
        junit_redacted: list[str] = []
        if junit_bytes is not None:
            redacted_junit, junit_redacted = SecretRedactor.redact_bytes(
                junit_bytes, extra_canaries=secret_canaries
            )
        redacted_jest_json: bytes | None = None
        jest_json_redacted: list[str] = []
        if jest_json_bytes is not None:
            redacted_jest_json, jest_json_redacted = SecretRedactor.redact_bytes(
                jest_json_bytes, extra_canaries=secret_canaries
            )

        artifact_refs: dict[str, Any] = {}
        evidence_persisted = True
        evidence_integrity_ok = True
        try:
            stdout_art = self.persistence.artifact_manager.store_artifact(
                attempt_id,
                "stdout",
                redacted_stdout.encode("utf-8"),
                redaction_state="redacted" if stdout_redacted else "checked_clean",
            )
            stderr_art = self.persistence.artifact_manager.store_artifact(
                attempt_id,
                "stderr",
                redacted_stderr.encode("utf-8"),
                redaction_state="redacted" if stderr_redacted else "checked_clean",
            )
            artifact_refs["stdout"] = stdout_art
            artifact_refs["stderr"] = stderr_art
            self.audit.artifact_created(
                stdout_art["artifact_id"],
                attempt_id,
                "stdout",
                stdout_art["content_hash"],
                stdout_art["size_bytes"],
            )
            self.audit.artifact_created(
                stderr_art["artifact_id"],
                attempt_id,
                "stderr",
                stderr_art["content_hash"],
                stderr_art["size_bytes"],
            )
            if redacted_junit is not None:
                junit_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id,
                    "junit_xml",
                    redacted_junit,
                    redaction_state="redacted" if junit_redacted else "checked_clean",
                )
                artifact_refs["junit_xml"] = junit_art
                self.audit.artifact_created(
                    junit_art["artifact_id"],
                    attempt_id,
                    "junit_xml",
                    junit_art["content_hash"],
                    junit_art["size_bytes"],
                )
            if redacted_jest_json is not None:
                jest_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id,
                    "jest_json",
                    redacted_jest_json,
                    redaction_state="redacted" if jest_json_redacted else "checked_clean",
                )
                artifact_refs["jest_json"] = jest_art
                self.audit.artifact_created(
                    jest_art["artifact_id"],
                    attempt_id,
                    "jest_json",
                    jest_art["content_hash"],
                    jest_art["size_bytes"],
                )
            def _redact_json_bytes(raw: bytes) -> bytes:
                # worker_meta/coverage are target-writable scratch files:
                # redact structurally before storage, never persist verbatim.
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    redacted, _ = SecretRedactor.redact_bytes(
                        raw, extra_canaries=secret_canaries
                    )
                    return redacted
                redacted_text, _ = SecretRedactor.redact_json_text(
                    text, extra_canaries=secret_canaries
                )
                return redacted_text.encode("utf-8")

            if worker_meta_bytes is not None:
                meta_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id,
                    "worker_meta",
                    _redact_json_bytes(worker_meta_bytes),
                    redaction_state="redacted",
                )
                artifact_refs["worker_meta"] = meta_art
            if coverage_bytes is not None and measured_coverage is not None:
                cov_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id,
                    "coverage",
                    _redact_json_bytes(coverage_bytes),
                    redaction_state="redacted",
                )
                artifact_refs["coverage"] = cov_art
                self.audit.artifact_created(
                    cov_art["artifact_id"],
                    attempt_id,
                    "coverage",
                    cov_art["content_hash"],
                    cov_art["size_bytes"],
                )
                measured_coverage = CoverageReport(
                    line_rate=measured_coverage.line_rate,
                    branch_rate=measured_coverage.branch_rate,
                    per_file=measured_coverage.per_file,
                    tool=measured_coverage.tool,
                    artifact_id=cov_art["artifact_id"],
                )
            media_counters: dict[str, int] = {}
            axe_contents: list[bytes] = []
            layout_audit_bytes: bytes | None = None
            visual_artifacts_by_filename: dict[str, dict[str, Any]] = {}
            quarantined_filenames: set[str] = set()
            for rel, kind, media_bytes in pw_media:
                filename = rel.rsplit("/", 1)[-1]
                if kind not in {"axe_results", "layout_audit"} and _contains_any_canary(
                    media_bytes, secret_canaries
                ):
                    # Quarantine (C2): authenticated traces/screenshots can embed
                    # session secrets; binary evidence containing a known
                    # canary is never persisted byte-for-byte.
                    logger.warning(
                        "Quarantined %s media containing session material for attempt %s",
                        kind,
                        attempt_id,
                    )
                    quarantined_filenames.add(filename)
                    continue
                content = media_bytes
                redaction_state = "checked_clean"
                if kind == "axe_results":
                    axe_text = media_bytes.decode("utf-8", errors="replace")
                    redacted_axe, axe_hits = SecretRedactor.redact_json_text(
                        axe_text, extra_canaries=secret_canaries
                    )
                    content = redacted_axe.encode("utf-8")
                    if axe_hits:
                        redaction_state = "redacted"
                    axe_contents.append(content)
                elif kind == "layout_audit":
                    layout_text = media_bytes.decode("utf-8", errors="replace")
                    redacted_layout, layout_hits = SecretRedactor.redact_json_text(
                        layout_text, extra_canaries=secret_canaries
                    )
                    content = redacted_layout.encode("utf-8")
                    if layout_hits:
                        redaction_state = "redacted"
                    layout_audit_bytes = content
                media_counters[kind] = media_counters.get(kind, 0) + 1
                suffix = media_counters[kind]
                ref_key = kind if suffix == 1 else f"{kind}_{suffix}"
                media_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id, kind, content, redaction_state=redaction_state
                )
                artifact_refs[ref_key] = media_art
                if (
                    kind == "screenshot"
                    and rel.count("/") == 1
                    and rel.lower().startswith("pw_artifacts/")
                    and filename.startswith("visual__")
                ):
                    visual_artifacts_by_filename[filename] = {
                        "ref_key": ref_key,
                        "artifact": media_art,
                    }
                self.audit.artifact_created(
                    media_art["artifact_id"],
                    attempt_id,
                    kind,
                    media_art["content_hash"],
                    media_art["size_bytes"],
                )
            if axe_contents:
                axe_bytes = _merge_axe_reports(axe_contents)

            if is_playwright and (
                spec.get("visual") or spec.get("responsive") or layout_audit_bytes is not None
            ):
                visual_eval = evaluate_playwright_visual_and_layout(
                    persistence=self.persistence,
                    run_id=run_id,
                    project_id=project_id,
                    spec=spec,
                    layout_audit_bytes=layout_audit_bytes,
                    visual_artifacts_by_filename=visual_artifacts_by_filename,
                    quarantined_filenames=quarantined_filenames,
                    artifact_refs=artifact_refs,
                    audit=self.audit,
                    attempt_id=attempt_id,
                )

            if scan_bytes is not None:
                # Scanner reports can contain secret material (e.g. gitleaks
                # matches); redact structurally before storage or parsing.
                try:
                    scan_text = scan_bytes.decode("utf-8")
                    redacted_scan_text, _ = SecretRedactor.redact_json_text(
                        scan_text, extra_canaries=secret_canaries
                    )
                    scan_bytes = redacted_scan_text.encode("utf-8")
                except (UnicodeDecodeError, ValueError):
                    scan_bytes, _ = SecretRedactor.redact_bytes(
                        scan_bytes, extra_canaries=secret_canaries
                    )
                scan_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id, "scan_report", scan_bytes, redaction_state="redacted"
                )
                artifact_refs["scan_report"] = scan_art
                self.audit.artifact_created(
                    scan_art["artifact_id"],
                    attempt_id,
                    "scan_report",
                    scan_art["content_hash"],
                    scan_art["size_bytes"],
                )

            if mutation_bytes is not None:
                try:
                    mutation_text = mutation_bytes.decode("utf-8")
                    redacted_mutation_text, _ = SecretRedactor.redact_json_text(
                        mutation_text, extra_canaries=secret_canaries
                    )
                    mutation_bytes = redacted_mutation_text.encode("utf-8")
                except (UnicodeDecodeError, ValueError):
                    mutation_bytes, _ = SecretRedactor.redact_bytes(
                        mutation_bytes, extra_canaries=secret_canaries
                    )
                mutation_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id, "mutation_report", mutation_bytes,
                    redaction_state="redacted",
                )
                artifact_refs["mutation_report"] = mutation_art
                self.audit.artifact_created(
                    mutation_art["artifact_id"],
                    attempt_id,
                    "mutation_report",
                    mutation_art["content_hash"],
                    mutation_art["size_bytes"],
                )

            for ref in artifact_refs.values():
                if not self.persistence.artifact_manager.verify_artifact_integrity(
                    ref["artifact_id"]
                ):
                    evidence_integrity_ok = False
        except Exception:
            evidence_persisted = False
            evidence_integrity_ok = False

        if exec_result is None:
            adapter_output: PytestExecutionOutput | None = None
            attempt_eval = self.evaluator.evaluate_attempt(
                adapter_output=None,
                expectation_source=spec.get("expectation_source"),
                evidence_persisted=evidence_persisted,
                evidence_integrity_ok=evidence_integrity_ok,
            )
            if sandbox_error:
                attempt_eval = AttemptEvaluation(
                    status=AttemptStatus.ERROR,
                    expectation_source=attempt_eval.expectation_source,
                    reason=sandbox_error,
                    evidence_verified=attempt_eval.evidence_verified,
                    authoritative_oracle=attempt_eval.authoritative_oracle,
                )
            duration = 0.0
            exit_code = -1
        else:
            if is_api_check:
                adapter_output = self._parse_api_adapter_output(
                    plan_check=plan_check,
                    exit_code=exec_result.exit_code,
                    stdout=redacted_stdout,
                    stderr=redacted_stderr,
                    duration_seconds=exec_result.duration_seconds,
                    timed_out=exec_result.timed_out,
                    killed=exec_result.killed,
                    cancelled=exec_result.cancelled,
                    artifact_refs=artifact_refs,
                )
            else:
                adapter_output = self._parse_non_api_adapter_output(
                    plan_check=plan_check,
                    exit_code=exec_result.exit_code,
                    duration_seconds=exec_result.duration_seconds,
                    stdout=redacted_stdout,
                    stderr=redacted_stderr,
                    junit_xml_bytes=redacted_junit,
                    timed_out=exec_result.timed_out,
                    killed=exec_result.killed,
                    cancelled=exec_result.cancelled,
                    worker_meta_bytes=worker_meta_bytes,
                    artifact_refs=artifact_refs,
                    axe_json_bytes=axe_bytes,
                    scan_json_bytes=scan_bytes,
                    jest_json_bytes=redacted_jest_json,
                    mutation_json_bytes=mutation_bytes,
                )
                if is_playwright and hasattr(adapter_output, "layout_defects"):
                    updates: dict[str, Any] = {}
                    if visual_eval.layout_defects:
                        updates["layout_defects"] = visual_eval.layout_defects
                    if visual_eval.visual_diffs:
                        updates["visual_diffs"] = visual_eval.visual_diffs
                    if visual_eval.raw_outcome_override == "error" and adapter_output.raw_outcome in {
                        "passed",
                        "failed",
                        "accessibility_violations",
                        "layout_defect",
                        "visual_regression",
                    }:
                        updates["raw_outcome"] = "error"
                        updates["failure_reason"] = visual_eval.reason_override
                    elif visual_eval.raw_outcome_override == "visual_regression":
                        if adapter_output.raw_outcome == "passed":
                            updates["raw_outcome"] = "visual_regression"
                            updates["failure_reason"] = visual_eval.reason_override
                        elif (
                            adapter_output.raw_outcome == "failed"
                            and visual_eval.reason_override
                        ):
                            base_reason = (adapter_output.failure_reason or "").strip()
                            if visual_eval.reason_override not in base_reason:
                                updates["failure_reason"] = (
                                    f"{base_reason}; visual regression: {visual_eval.reason_override}"
                                    if base_reason
                                    else visual_eval.reason_override
                                )
                    elif visual_eval.raw_outcome_override == "layout_defect":
                        if adapter_output.raw_outcome == "passed":
                            updates["raw_outcome"] = "layout_defect"
                            updates["failure_reason"] = visual_eval.reason_override
                        elif adapter_output.raw_outcome == "failed" and adapter_output.cases:
                            failed_cases = [
                                c
                                for c in adapter_output.cases
                                if isinstance(c, dict) and c.get("outcome") == "failed"
                            ]
                            if failed_cases and all(
                                str(c.get("name") or "").startswith("responsive_layout [")
                                for c in failed_cases
                            ):
                                updates["raw_outcome"] = "layout_defect"
                                updates["failure_reason"] = visual_eval.reason_override
                    if updates:
                        adapter_output = replace(adapter_output, **updates)
            attempt_eval = self.evaluator.evaluate_attempt(
                adapter_output=adapter_output,
                expectation_source=spec.get("expectation_source"),
                evidence_persisted=evidence_persisted,
                evidence_integrity_ok=evidence_integrity_ok,
                explicit_timeout_assertion=explicit_timeout_assertion,
            )
            duration = exec_result.duration_seconds
            exit_code = exec_result.exit_code

        evidence_hash = (
            artifact_refs.get("junit_xml", {}).get("content_hash")
            or artifact_refs.get("stdout", {}).get("content_hash")
            or ""
        )
        saved = self.state_machine.engine.complete_attempt(
            attempt_id=attempt_id,
            state=attempt_eval.status.value,
            exit_code=exit_code,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            duration_seconds=int(round(duration)),
            evidence_hash=evidence_hash,
            error_message=(
                None if attempt_eval.status == AttemptStatus.PASSED else attempt_eval.reason
            ),
        )
        if not saved:
            persisted_attempt = self.state_machine.engine.get_attempt_state(attempt_id)
            persisted_state = (persisted_attempt or {}).get("state")
            persisted_status = (
                AttemptStatus(persisted_state)
                if persisted_state in {status.value for status in AttemptStatus}
                else AttemptStatus.ERROR
            )
            attempt_eval = AttemptEvaluation(
                status=persisted_status,
                expectation_source=attempt_eval.expectation_source,
                reason=(
                    (persisted_attempt or {}).get("error_message")
                    or "Attempt result was not persisted because its state had already changed"
                ),
                evidence_verified=attempt_eval.evidence_verified,
                authoritative_oracle=attempt_eval.authoritative_oracle,
            )

        record = {
            "attempt_id": attempt_id,
            "attempt_number": attempt_num,
            "status": attempt_eval.status.value,
            "reason": attempt_eval.reason,
            "exit_code": exit_code,
            "duration_seconds": round(duration, 3),
            "cancelled": bool(exec_result.cancelled) if exec_result else False,
            "timed_out": bool(exec_result.timed_out) if exec_result else False,
            "image": image_prov,
            "adapter_output": _serialize_adapter_output(adapter_output),
            "artifacts": artifact_refs,
        }
        if measured_coverage is not None:
            record["coverage"] = measured_coverage.to_dict()
        if is_playwright and (
            spec.get("browser")
            or spec.get("viewports")
            or spec.get("themes")
            or visual_eval.visual_diffs
            or visual_eval.layout_defects
            or visual_eval.visual_candidates
            or visual_eval.visual_status is not None
        ):
            if spec.get("browser"):
                record["browser"] = str(spec["browser"])
            if spec.get("viewports"):
                record["viewports"] = spec["viewports"]
            if spec.get("themes"):
                record["themes"] = spec["themes"]
            if visual_eval.visual_status is not None:
                record["visual_status"] = visual_eval.visual_status
            if visual_eval.visual_diffs:
                record["visual_diffs"] = visual_eval.visual_diffs
            if visual_eval.layout_defects:
                record["layout_defects"] = visual_eval.layout_defects
            if visual_eval.visual_candidates:
                record["visual_candidates"] = visual_eval.visual_candidates
        serialized = record.get("adapter_output") or {}
        if isinstance(serialized, dict) and serialized.get("findings"):
            record["security_findings"] = serialized["findings"]
        if isinstance(serialized, dict) and serialized.get("mutation"):
            record["mutation"] = serialized["mutation"]
        return attempt_eval, record, cleanup_report

    def _parse_api_adapter_output(
        self,
        *,
        plan_check: PlanCheck,
        exit_code: int,
        stdout: str,
        stderr: str = "",
        duration_seconds: float,
        timed_out: bool,
        killed: bool,
        cancelled: bool,
        artifact_refs: dict[str, Any],
    ) -> dict[str, Any]:
        """Parse and validate the fixed API worker's JSON result contract."""
        return _parse_api_adapter_output_fn(
            adapter_registry=self.adapter_registry,
            plan_check=plan_check,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=duration_seconds,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            artifact_refs=artifact_refs,
        )

    def execute_draft_diagnostic(
        self,
        *,
        project: Project,
        draft_dir: Path,
        draft_file_paths: Sequence[str],
        timeout_seconds: int = 120,
        prepare_env: bool = True,
    ) -> DraftDiagnosticResult:
        """Execute draft pytest files in an isolated read-only Docker worker without writing run history."""
        diag_id = f"diag_{uuid.uuid4().hex[:12]}"
        ready, ready_reason, _ = self._check_docker_worker_ready(diag_id)
        if not ready:
            return DraftDiagnosticResult(docker_ready=False, sandbox_error=ready_reason)

        source_path = Path(project.source_path).resolve()
        raw_draft = Path(draft_dir)
        if raw_draft.is_symlink() or not raw_draft.exists() or not raw_draft.is_dir():
            return DraftDiagnosticResult(
                docker_ready=True,
                sandbox_error=f"Invalid draft directory for diagnostic execution: {raw_draft}",
            )
        draft_path = raw_draft.resolve()
        if (draft_path / DRAFT_MANIFEST_FILENAME).exists():
            try:
                load_and_verify_draft_dir(draft_path)
            except (ValueError, OSError) as exc:
                return DraftDiagnosticResult(docker_ready=True, sandbox_error=str(exc))

        draft_selectors: list[str] = []
        for rel in draft_file_paths:
            norm_rel = rel.replace("\\", "/").strip()
            candidate = (draft_path / norm_rel).resolve()
            if not norm_rel or candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                candidate.relative_to(draft_path)
            except ValueError:
                return DraftDiagnosticResult(
                    docker_ready=True,
                    sandbox_error=f"Draft file escapes draft directory: {rel}",
                )
            draft_selectors.append(validate_draft_selector(f"/workspace/drafts/{norm_rel}"))

        if not draft_selectors:
            return DraftDiagnosticResult(
                docker_ready=True,
                sandbox_error="No executable Python draft files found in draft directory",
            )

        from asta.evaluator import _discover_python_subroots
        from asta.planner_selectors import resolve_subproject_dir

        pkg_rel = resolve_subproject_dir(
            source_path,
            ("pyproject.toml", "pytest.ini", "requirements.txt", "setup.py", "setup.cfg"),
        )
        env_cache_dir: Path | None = None
        env_cache_vars: dict[str, str] = {}
        if prepare_env:
            prep_check = PlanCheck(
                key="pytest:unit:diag",
                title="Draft diagnostic env preparation",
                description="Prepare optional dependency cache for draft diagnostics",
                capability_id="pytest_unit",
                test_type="unit",
                adapter_id="pytest_adapter",
                risk_level="low",
                state="included",
                reason="Draft diagnostic dependency preparation",
                execution_spec={"package_dir": pkg_rel or "."},
            )
            try:
                prepared = self._prepare_environments(project, [prep_check], source_path)
                if "pytest_adapter" in prepared:
                    env_cache_dir, env_cache_vars = prepared["pytest_adapter"]
            except Exception as exc:
                logger.warning("Draft diagnostic env preparation skipped (%s).", exc)

        command_argv = self.pytest_adapter.build_command(
            selectors=[],
            draft_selectors=draft_selectors,
            flags=["-v", "--tb=short"],
            coverage=False,
        )
        mounts = [
            MountSpec(source=str(source_path), target="/workspace/source", read_only=True),
            MountSpec(source=str(draft_path), target="/workspace/drafts", read_only=True),
        ]
        if env_cache_dir is not None and env_cache_dir.exists():
            mounts.append(
                MountSpec(source=str(env_cache_dir), target="/workspace/env_cache", read_only=True)
            )

        req_env: dict[str, str] = {"COVERAGE_FILE": "/workspace/outputs/.coverage"}
        if env_cache_vars:
            req_env.update(env_cache_vars)
        py_parts = [seg for seg in req_env.get("PYTHONPATH", "").split(":") if seg]
        subroot_entries: list[str] = []
        if pkg_rel and pkg_rel != ".":
            subroot_entries.append(f"/workspace/source/{pkg_rel}")
        for subroot in _discover_python_subroots(source_path):
            try:
                rel_sub = subroot.relative_to(source_path).as_posix()
            except ValueError:
                continue
            if rel_sub and rel_sub != ".":
                subroot_entries.append(f"/workspace/source/{rel_sub}")
        for seg in ("/workspace/source", *subroot_entries, "/workspace/drafts", "/opt/asta"):
            if seg not in py_parts:
                py_parts.append(seg)
        req_env["PYTHONPATH"] = ":".join(py_parts)

        effective_timeout = max(5, int(timeout_seconds))
        req = ExecutionRequest(
            command=command_argv,
            workdir="/workspace/source",
            env=req_env,
            resource_limits=ResourceLimits(
                cpu_cores=2.0,
                memory_mb=2048,
                disk_mb=512,
                max_processes=50,
                wall_clock_seconds=effective_timeout,
                output_mb=5,
            ),
            network_policy=NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False),
            mounts=mounts,
            timeout_seconds=effective_timeout,
        )

        extra_env_keys = set(req_env.keys()) - {"ASTA_API_CREDENTIAL"}
        sandbox = self._create_sandbox(
            run_id=diag_id,
            image=self.worker_image,
            extra_allowed_env_keys=extra_env_keys or None,
        )
        try:
            sandbox.prepare(req)
            exec_res = sandbox.execute(req)
            junit_bytes = sandbox.read_output_file("junit.xml")
            worker_meta_bytes = sandbox.read_output_file("worker_meta.json")
        except Exception as exc:
            return DraftDiagnosticResult(docker_ready=True, sandbox_error=str(exc))
        finally:
            req.env.clear()
            sandbox.cleanup()

        redacted_stdout, _ = SecretRedactor.redact_text(exec_res.stdout or "")
        redacted_stderr, _ = SecretRedactor.redact_text(exec_res.stderr or "")
        redacted_junit = (
            SecretRedactor.redact_bytes(junit_bytes)[0] if junit_bytes is not None else None
        )
        pytest_out = self.pytest_adapter.parse_output(
            exit_code=exec_res.exit_code,
            duration_seconds=exec_res.duration_seconds,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            junit_xml_bytes=redacted_junit,
            timed_out=exec_res.timed_out,
            killed=exec_res.killed,
            cancelled=exec_res.cancelled,
            worker_meta_bytes=worker_meta_bytes,
        )
        analysis = (
            analyze_executed_pytest_assertions(
                source_path, pytest_out.cases, extra_roots=(draft_path,)
            )
            if pytest_out.cases
            else None
        )
        return DraftDiagnosticResult(
            docker_ready=True,
            pytest_output=pytest_out,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            duration_seconds=exec_res.duration_seconds,
            timed_out=exec_res.timed_out,
            killed=exec_res.killed,
            assertion_analysis=analysis,
        )

    def execute_source_fix_regression(
        self,
        *,
        project: Project,
        isolated_source_dir: Path,
        selectors: Sequence[str],
        timeout_seconds: int = 120,
        prepare_env: bool = True,
    ) -> FixRegressionResult:
        """Re-run impacted checks in DockerSandbox against an isolated patched branch copy."""
        reg_id = f"fixreg_{uuid.uuid4().hex[:12]}"
        ready, ready_reason, _ = self._check_docker_worker_ready(reg_id)
        if not ready:
            return FixRegressionResult(docker_ready=False, sandbox_error=ready_reason)

        raw_iso = Path(isolated_source_dir)
        if raw_iso.is_symlink() or not raw_iso.exists() or not raw_iso.is_dir():
            return FixRegressionResult(
                docker_ready=True,
                sandbox_error=f"Invalid isolated branch directory: {raw_iso}",
            )
        iso_path = raw_iso.resolve()
        primary_path = Path(project.source_path).resolve()
        if iso_path == primary_path or iso_path.is_relative_to(primary_path):
            return FixRegressionResult(
                docker_ready=True,
                sandbox_error="Refusing to run fix regression gate directly on or inside primary source checkout.",
            )

        clean_selectors = [
            s.replace("\\", "/").strip() for s in selectors if s and s.strip()
        ] or ["."]
        from asta.evaluator import _discover_python_subroots
        from asta.planner_selectors import resolve_subproject_dir

        pkg_rel = resolve_subproject_dir(
            iso_path,
            ("pyproject.toml", "pytest.ini", "requirements.txt", "setup.py", "setup.cfg"),
        )
        env_cache_dir: Path | None = None
        env_cache_vars: dict[str, str] = {}
        if prepare_env:
            prep_check = PlanCheck(
                key="pytest:fix:regression",
                title="Source fix regression env preparation",
                description="Prepare optional dependency cache for fix regression check",
                capability_id="pytest_unit",
                test_type="unit",
                adapter_id="pytest_adapter",
                risk_level="low",
                state="included",
                reason="Source fix regression dependency preparation",
                execution_spec={"package_dir": pkg_rel or "."},
            )
            try:
                # Prepare dependency cache strictly against unmodified primary_path (never LLM-patched iso_path).
                prepared = self._prepare_environments(project, [prep_check], primary_path)
                if "pytest_adapter" in prepared:
                    env_cache_dir, env_cache_vars = prepared["pytest_adapter"]
            except Exception as exc:
                logger.warning("Fix regression env preparation skipped (%s).", exc)

        command_argv = self.pytest_adapter.build_command(
            selectors=clean_selectors,
            flags=["-v", "--tb=short"],
            coverage=False,
        )
        mounts = [MountSpec(source=str(iso_path), target="/workspace/source", read_only=True)]
        if env_cache_dir is not None and env_cache_dir.exists():
            mounts.append(
                MountSpec(source=str(env_cache_dir), target="/workspace/env_cache", read_only=True)
            )
        req_env: dict[str, str] = {"COVERAGE_FILE": "/workspace/outputs/.coverage"}
        if env_cache_vars:
            req_env.update(env_cache_vars)
        py_parts = [seg for seg in req_env.get("PYTHONPATH", "").split(":") if seg]
        subroot_entries: list[str] = []
        if pkg_rel and pkg_rel != ".":
            subroot_entries.append(f"/workspace/source/{pkg_rel}")
        for subroot in _discover_python_subroots(iso_path):
            try:
                rel_sub = subroot.relative_to(iso_path).as_posix()
            except ValueError:
                continue
            if rel_sub and rel_sub != ".":
                subroot_entries.append(f"/workspace/source/{rel_sub}")
        for seg in ("/workspace/source", *subroot_entries, "/opt/asta"):
            if seg not in py_parts:
                py_parts.append(seg)
        req_env["PYTHONPATH"] = ":".join(py_parts)

        effective_timeout = max(5, int(timeout_seconds))
        req = ExecutionRequest(
            command=command_argv,
            workdir="/workspace/source",
            env=req_env,
            resource_limits=ResourceLimits(
                cpu_cores=2.0,
                memory_mb=2048,
                disk_mb=512,
                max_processes=50,
                wall_clock_seconds=effective_timeout,
                output_mb=5,
            ),
            network_policy=NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False),
            mounts=mounts,
            timeout_seconds=effective_timeout,
        )
        extra_env_keys = set(req_env.keys()) - {"ASTA_API_CREDENTIAL"}
        sandbox = self._create_sandbox(
            run_id=reg_id,
            image=self.worker_image,
            extra_allowed_env_keys=extra_env_keys or None,
        )
        try:
            sandbox.prepare(req)
            exec_res = sandbox.execute(req)
            junit_bytes = sandbox.read_output_file("junit.xml")
            worker_meta_bytes = sandbox.read_output_file("worker_meta.json")
        except Exception as exc:
            return FixRegressionResult(docker_ready=True, sandbox_error=str(exc))
        finally:
            req.env.clear()
            sandbox.cleanup()

        redacted_stdout, _ = SecretRedactor.redact_text(exec_res.stdout or "")
        redacted_stderr, _ = SecretRedactor.redact_text(exec_res.stderr or "")
        redacted_junit = (
            SecretRedactor.redact_bytes(junit_bytes)[0] if junit_bytes is not None else None
        )
        pytest_out = self.pytest_adapter.parse_output(
            exit_code=exec_res.exit_code,
            duration_seconds=exec_res.duration_seconds,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            junit_xml_bytes=redacted_junit,
            timed_out=exec_res.timed_out,
            killed=exec_res.killed,
            cancelled=exec_res.cancelled,
            worker_meta_bytes=worker_meta_bytes,
        )
        passed = bool(
            exec_res.exit_code == 0
            and not exec_res.timed_out
            and not exec_res.killed
            and not exec_res.cancelled
            and pytest_out.raw_outcome == "passed"
            and pytest_out.junit_valid
            and pytest_out.tests_executed > 0
            and pytest_out.failed_count == 0
            and pytest_out.error_count == 0
            and all(
                isinstance(c, dict)
                and str(c.get("outcome", "")).lower() not in ("failed", "error")
                for c in pytest_out.cases
            )
        )
        return FixRegressionResult(
            docker_ready=True,
            passed=passed,
            exit_code=exec_res.exit_code,
            duration_seconds=exec_res.duration_seconds,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            timed_out=exec_res.timed_out,
            killed=exec_res.killed,
            selectors_run=tuple(clean_selectors),
            pytest_output=pytest_out,
        )
