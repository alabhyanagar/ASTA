"""Tamper-evident draft bundle manifest and SHA-256 verification (AI-free)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DRAFT_MANIFEST_FILENAME = "draft_manifest.json"


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with a trailing ``Z``."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


class DraftFileEntry(BaseModel):
    """Single validated draft test file recorded in ``draft_manifest.json``."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    size_bytes: int
    stack: str
    test_type: str = "unit"
    scenario_ids: list[str] = Field(default_factory=list)
    oracle_ids: list[str] = Field(default_factory=list)
    assertion_count: int = 0
    validated: bool = True
    synthetic_data_used: bool = False


class DraftManifest(BaseModel):
    """Tamper-evident manifest binding all files inside a draft bundle directory."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    plan_hash: str = "unplanned"
    project_id: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    generator_mode: Literal["ai_draft", "deterministic_fallback"] = "deterministic_fallback"
    model: str | None = None
    focus: str | None = None
    max_files: int = 5
    ai_enabled: bool = False
    expectation_source: str = "ai_inferred"
    bundle_sha256: str = ""
    all_file_hashes: dict[str, str] = Field(default_factory=dict)
    files: list[DraftFileEntry] = Field(default_factory=list)
    synthetic_datasets: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)
    heal_attempts: int = 0
    healed_at: str | None = None
    last_heal_id: str | None = None


def compute_draft_dir_hashes(draft_dir: Path) -> tuple[dict[str, str], str]:
    """Compute SHA-256 hashes of every regular non-symlink file under ``draft_dir`` except manifest."""
    root = Path(draft_dir)
    if root.is_symlink():
        raise ValueError(f"Symlink draft directory rejected: {root}")
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Draft directory does not exist: {root}")

    resolved_root = root.resolve()
    file_hashes: dict[str, str] = {}
    for candidate in sorted(resolved_root.rglob("*")):
        if candidate.is_symlink():
            raise ValueError(f"Symlink entry not allowed in draft directory: {candidate}")
        if not candidate.is_file():
            continue
        rel = candidate.relative_to(resolved_root).as_posix()
        if rel == DRAFT_MANIFEST_FILENAME:
            continue
        file_hashes[rel] = sha256_bytes(candidate.read_bytes())

    digest_input = "".join(f"{rel}:{file_hashes[rel]}\n" for rel in sorted(file_hashes))
    return file_hashes, sha256_bytes(digest_input.encode("utf-8"))


def load_and_verify_draft_dir(
    draft_dir: Path,
    *,
    expected_hashes: dict[str, str] | None = None,
    expected_bundle_sha256: str | None = None,
) -> DraftManifest:
    """Load ``draft_manifest.json`` and fail closed on any missing, extra, symlink, or edited file."""
    root = Path(draft_dir)
    if root.is_symlink() or not root.exists() or not root.is_dir():
        raise ValueError(f"Draft directory invalid or missing: {root}")

    manifest_path = root / DRAFT_MANIFEST_FILENAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"Missing {DRAFT_MANIFEST_FILENAME} in draft directory: {root}")

    manifest = DraftManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    actual_hashes, actual_bundle = compute_draft_dir_hashes(root)

    if not manifest.files and not actual_hashes:
        raise ValueError(f"Draft directory contains no verified draft files: {root}")

    manifest_test_hashes = {entry.path: entry.sha256 for entry in manifest.files}
    for rel, digest in manifest_test_hashes.items():
        if rel not in actual_hashes:
            raise ValueError(f"Draft file missing from directory: {rel}")
        if actual_hashes[rel] != digest:
            raise ValueError(f"Draft file SHA-256 mismatch for {rel}")

    if manifest.all_file_hashes:
        if actual_hashes != manifest.all_file_hashes:
            raise ValueError("Draft directory file inventory or hashes do not match manifest")
    elif set(actual_hashes.keys()) - set(manifest_test_hashes.keys()) - set(manifest.synthetic_datasets):
        raise ValueError("Unmanifested file detected in draft directory")

    if manifest.files and not manifest.bundle_sha256:
        raise ValueError("Draft manifest is missing required bundle_sha256 for non-empty files")

    if manifest.bundle_sha256 and actual_bundle != manifest.bundle_sha256:
        raise ValueError("Draft bundle SHA-256 mismatch against manifest")

    if expected_hashes is not None and actual_hashes != expected_hashes:
        raise ValueError("Draft directory hashes differ from approved binding")

    if expected_bundle_sha256 is not None and actual_bundle != expected_bundle_sha256:
        raise ValueError("Draft bundle SHA-256 differs from approved binding")

    return manifest


def _count_python_assertions_best_effort(content: str, fallback: int) -> int:
    """Count top-level/test Python assertions via AST without importing AI modules."""
    import ast

    try:
        tree = ast.parse(content)
    except SyntaxError:
        return fallback
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            count += 1
        elif isinstance(node, ast.With):
            for item in node.items:
                if "raises" in ast.unparse(item.context_expr):
                    count += 1
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"):
                count += 1
    return count


def resign_draft_dir(
    draft_dir: Path,
    *,
    manifest: DraftManifest,
    heal_id: str | None = None,
    heal_attempts: int | None = None,
) -> DraftManifest:
    """Recompute SHA-256 digests and re-write ``draft_manifest.json`` after healed edits."""
    root = Path(draft_dir)
    actual_hashes, bundle_sha256 = compute_draft_dir_hashes(root)

    updated_entries: list[DraftFileEntry] = []
    for entry in manifest.files:
        norm_path = entry.path.replace("\\", "/")
        candidate = (root / norm_path).resolve()
        if norm_path not in actual_hashes or not candidate.is_file():
            continue
        raw_bytes = candidate.read_bytes()
        assertion_count = entry.assertion_count
        if entry.stack.lower() == "python" or norm_path.endswith(".py"):
            assertion_count = _count_python_assertions_best_effort(
                raw_bytes.decode("utf-8", errors="replace"),
                entry.assertion_count,
            )
        updated_entries.append(
            entry.model_copy(
                update={
                    "path": norm_path,
                    "sha256": actual_hashes[norm_path],
                    "size_bytes": len(raw_bytes),
                    "assertion_count": assertion_count,
                }
            )
        )

    effective_attempts = (
        int(heal_attempts) if heal_attempts is not None else int(manifest.heal_attempts)
    )
    updated_manifest = manifest.model_copy(
        update={
            "bundle_sha256": bundle_sha256,
            "all_file_hashes": actual_hashes,
            "files": updated_entries,
            "heal_attempts": effective_attempts,
            "healed_at": utc_now_iso() if (heal_id is not None or heal_attempts is not None) else manifest.healed_at,
            "last_heal_id": heal_id if heal_id is not None else manifest.last_heal_id,
        }
    )
    (root / DRAFT_MANIFEST_FILENAME).write_text(
        updated_manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return updated_manifest
