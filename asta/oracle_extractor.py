"""Requirements, specification, and ticket oracle ingestion (ASTA-225, ADR-041).

Extracts expected product behaviors from PRDs, user stories, Jira/Linear/GitHub JSON
exports, and YAML specifications into structured ``RequirementOracle`` records tagged
``ExpectationSource.USER_CRITERIA``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from asta.audit import SecretRedactor
from asta.evaluator import ExpectationSource

MAX_SPEC_BYTES = 2 * 1024 * 1024
logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _scrub(text: str) -> str:
    redacted, _ = SecretRedactor.redact_text(text)
    return redacted


class RequirementOracle(BaseModel):
    """Structured authoritative product requirement derived from user specifications."""

    model_config = ConfigDict(extra="forbid")

    oracle_id: str
    title: str
    description: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: str = "medium"
    expectation_source: str = ExpectationSource.USER_CRITERIA.value
    source_file: str
    source_format: Literal["markdown", "text", "json", "yaml"]
    extraction_mode: Literal["deterministic", "ai_normalized"] = "deterministic"
    content_hash: str
    tags: list[str] = Field(default_factory=list)


class OracleBundle(BaseModel):
    """Collection of RequirementOracle entries extracted from one or more spec files."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    project_id: str | None = None
    oracles: list[RequirementOracle] = Field(default_factory=list)
    generated_at: str = Field(default_factory=_utc_now_iso)


def _oracle_hash(title: str, description: str, criteria: list[str]) -> str:
    payload = json.dumps(
        {"title": title, "description": description, "criteria": criteria}, sort_keys=True
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _make_oracle_id(source_file: str, title: str, index: int) -> str:
    digest = hashlib.sha256(f"{source_file}:{index}:{title}".encode()).hexdigest()[:10]
    return f"orc_{digest}"


def _parse_markdown_oracles(text: str, source_file: str, fmt: Literal["markdown", "text"]) -> list[RequirementOracle]:
    oracles: list[RequirementOracle] = []
    heading_re = re.compile(
        r"^(#{1,4})\s+(?:([A-Za-z]{2,12}(?:-[A-Za-z0-9]+)*-\d+(?:\.\d+)?)\s*[:—-]\s*)?(.+)$"
    )
    req_line_re = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(?:\[[ xX]\]\s*)?(.+)$")
    gwt_re = re.compile(r"^\s*(?:Given|When|Then|And)\b.+", re.IGNORECASE)
    id_prefix_re = re.compile(r"^(?:\*\*)?((?:FR|US|AC|REQ|ASTA)-[A-Za-z0-9_.-]+)(?:\*\*)?\s*[:—-]?\s*(.+)$")

    current_title: str | None = None
    current_desc: list[str] = []
    current_ac: list[str] = []
    current_tags: list[str] = []

    def _flush() -> None:
        nonlocal current_title, current_desc, current_ac, current_tags
        if not current_title:
            return
        # Only create oracle if there's actual content (description or acceptance criteria)
        if not (current_desc or current_ac):
            # Empty heading with no content - skip silently
            current_title = None
            current_desc = []
            current_ac = []
            current_tags = []
            return
        desc = _scrub(" ".join(current_desc).strip() or current_title)
        ac = [_scrub(item) for item in current_ac if item.strip()]
        idx = len(oracles) + 1
        oracles.append(
            RequirementOracle(
                oracle_id=_make_oracle_id(source_file, current_title, idx),
                title=_scrub(current_title),
                description=desc,
                acceptance_criteria=ac,
                source_file=source_file,
                source_format=fmt,
                extraction_mode="deterministic",
                content_hash=_oracle_hash(current_title, desc, ac),
                tags=sorted(set(current_tags)),
            )
        )
        current_title = None
        current_desc = []
        current_ac = []
        current_tags = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if m := heading_re.match(line):
            req_id, title = m.group(2), m.group(3).strip()
            if req_id and req_id.upper().startswith("AC-") and current_title is not None:
                current_ac.append(f"{req_id}: {title}" if title else req_id)
                continue
            _flush()
            current_title = f"{req_id}: {title}" if req_id else title
            if req_id:
                current_tags.append(req_id)
            continue
        if m := id_prefix_re.match(line):
            prefix_id, rest = m.group(1), m.group(2).strip()
            if prefix_id.upper().startswith("AC-") and current_title is not None:
                current_ac.append(f"{prefix_id}: {rest}" if rest else prefix_id)
                continue
            _flush()
            current_title = f"{prefix_id}: {rest}" if rest else prefix_id
            current_tags.append(prefix_id)
            continue
        if re.match(r"^AC(?:-[A-Za-z0-9_.-]+)?\b\s*[:—-]?", line, re.IGNORECASE):
            if current_title is not None:
                current_ac.append(line)
                continue
        if current_title is None:
            current_title = Path(source_file).stem
        if gwt_re.match(line):
            current_ac.append(line)
        elif m := req_line_re.match(line):
            item = m.group(1).strip()
            if item:
                current_ac.append(item)
        else:
            current_desc.append(line)

    _flush()
    return oracles


def _normalize_ticket_item(item: dict[str, Any], source_file: str, fmt: Literal["json", "yaml"], idx: int) -> RequirementOracle:
    fields = item.get("fields") if isinstance(item.get("fields"), dict) else item
    key = str(item.get("key") or item.get("id") or fields.get("id") or f"REQ-{idx}")
    title = str(fields.get("summary") or fields.get("title") or fields.get("name") or key)
    raw_desc = fields.get("description") or title
    if isinstance(raw_desc, dict):
        raw_desc = json.dumps(raw_desc, sort_keys=True)
    desc = _scrub(str(raw_desc).strip())
    ac_raw = fields.get("acceptance_criteria") or fields.get("criteria") or []
    if isinstance(ac_raw, str):
        ac = [_scrub(x.strip()) for x in ac_raw.splitlines() if x.strip()]
    elif isinstance(ac_raw, list):
        ac = [_scrub(str(x).strip()) for x in ac_raw if str(x).strip()]
    else:
        ac = []
    priority_obj = fields.get("priority")
    if isinstance(priority_obj, dict):
        priority = str(priority_obj.get("name") or "medium").lower()
    else:
        priority = str(priority_obj or "medium").lower()
    tags_raw = fields.get("labels") or fields.get("tags") or []
    tags = [str(t) for t in tags_raw] if isinstance(tags_raw, list) else []
    if key and key not in tags:
        tags.append(key)
    full_title = _scrub(f"{key}: {title}" if key and key not in title else title)
    return RequirementOracle(
        oracle_id=_make_oracle_id(source_file, full_title, idx),
        title=full_title,
        description=desc,
        acceptance_criteria=ac,
        priority=priority,
        source_file=source_file,
        source_format=fmt,
        extraction_mode="deterministic",
        content_hash=_oracle_hash(full_title, desc, ac),
        tags=sorted(set(tags)),
    )


def _parse_structured_oracles(data: Any, source_file: str, fmt: Literal["json", "yaml"]) -> list[RequirementOracle]:
    items: list[dict[str, Any]] = []
    if isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
    elif isinstance(data, dict):
        for key in ("issues", "requirements", "oracles", "stories", "items"):
            if isinstance(data.get(key), list):
                items = [x for x in data[key] if isinstance(x, dict)]
                break
        if not items and any(k in data for k in ("summary", "title", "fields", "description")):
            items = [data]
    return [_normalize_ticket_item(item, source_file, fmt, idx) for idx, item in enumerate(items, start=1)]


class _AIOracleListPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirements: list[dict[str, Any]] = Field(default_factory=list)


def extract_oracles_from_file(
    spec_path: Path,
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    project_id: str | None = None,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> OracleBundle:
    """Parse one PRD, user story, Markdown/text, YAML, or Jira/GitHub JSON spec file."""
    path = Path(spec_path)
    if path.is_symlink():
        raise ValueError(f"Spec file cannot be a symlink: {spec_path}")
    if not path.exists() or not path.is_file():
        raise ValueError(f"Spec file does not exist: {spec_path}")
    size = path.stat().st_size
    if size > MAX_SPEC_BYTES:
        raise ValueError(f"Spec file '{spec_path}' exceeds {MAX_SPEC_BYTES} bytes limit.")
    text = path.read_text(encoding="utf-8-sig")
    source_name = path.name
    suffix = path.suffix.lower()

    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON spec '{spec_path}': {exc}") from exc
        oracles = _parse_structured_oracles(data, source_name, "json")
    elif suffix in {".yaml", ".yml"}:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML spec '{spec_path}': {exc}") from exc
        oracles = _parse_structured_oracles(data, source_name, "yaml")
    else:
        fmt: Literal["markdown", "text"] = "markdown" if suffix in {".md", ".markdown"} else "text"
        oracles = _parse_markdown_oracles(text, source_name, fmt)

    if ai_enabled and llm_client is not None:
        from asta.ai.provider import AITask

        try:
            res = llm_client.generate_structured(
                task=AITask.ORACLE_EXTRACT,
                system_prompt="Extract clear software test requirements and acceptance criteria from the spec.",
                user_prompt="Normalize requirements into {requirements: [{id, title, description, acceptance_criteria, priority, tags}]}.",
                response_model=_AIOracleListPayload,
                untrusted_context=text[:12_000],
                confirm_remote_cb=confirm_remote_cb,
            )
            ai_items = res.parsed.requirements if isinstance(res.parsed, _AIOracleListPayload) else []
            normalized: list[RequirementOracle] = []
            for idx, item in enumerate(ai_items, start=1):
                if isinstance(item, dict):
                    orc = _normalize_ticket_item(item, source_name, "json" if suffix == ".json" else "markdown", idx)
                    orc.extraction_mode = "ai_normalized"
                    normalized.append(orc)
            if normalized:
                oracles = normalized
        except Exception as exc:
            # FR-AI-004: preserve deterministic parsed oracles on AI fallback/error.
            logger.warning(
                "AI oracle normalization failed for '%s'; keeping deterministic parse: %s",
                source_name,
                exc,
            )

    return OracleBundle(project_id=project_id, oracles=oracles)


def extract_oracles_from_files(
    spec_paths: list[Path],
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    project_id: str | None = None,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> OracleBundle:
    """Extract and merge RequirementOracle entries across multiple spec files."""
    merged: list[RequirementOracle] = []
    seen_ids: set[str] = set()
    for p in spec_paths:
        sub = extract_oracles_from_file(
            p,
            llm_client=llm_client,
            ai_enabled=ai_enabled,
            project_id=project_id,
            confirm_remote_cb=confirm_remote_cb,
        )
        for orc in sub.oracles:
            if orc.oracle_id not in seen_ids:
                seen_ids.add(orc.oracle_id)
                merged.append(orc)
    return OracleBundle(project_id=project_id, oracles=merged)


def save_project_oracles(workspace_path: Path, project_id: str, bundle: OracleBundle) -> Path:
    """Persist extracted RequirementOracle entries under .asta/projects/<id>/oracles/."""
    target_dir = Path(workspace_path) / ".asta" / "projects" / project_id / "oracles"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "oracles.json"
    bundle.project_id = project_id
    target.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    return target


def load_project_oracles(workspace_path: Path, project_id: str) -> OracleBundle | None:
    """Load persisted RequirementOracle entries if present."""
    target = Path(workspace_path) / ".asta" / "projects" / project_id / "oracles" / "oracles.json"
    if not target.exists():
        return None
    return OracleBundle.model_validate_json(target.read_text(encoding="utf-8"))
