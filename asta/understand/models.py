"""Data models for G1 codebase understanding (index + use cases).

Everything here is proposal/evidence data: indexing never imports or executes
target code, and use cases are proposals until the user approves them. AI never
decides pass/fail anywhere in this package.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.context_extractor import RouteContract, SchemaContract, SymbolSignature

INDEX_SCHEMA_VERSION = "1.0"
USECASE_SCHEMA_VERSION = "1.0"


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class Evidence(BaseModel):
    """One citation backing a use case. No citation => inferred, never fact."""

    model_config = ConfigDict(extra="forbid")

    file: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    symbol: str | None = None
    route: str | None = None
    url: str | None = None
    note: str | None = None

    def citation(self) -> str:
        if self.url:
            return self.url
        if self.file and self.line_start:
            base = f"{self.file}:{self.line_start}"
            if self.line_end and self.line_end != self.line_start:
                base += f"-{self.line_end}"
            return base
        return self.file or self.route or self.symbol or "(no citation)"


class IndexedFile(BaseModel):
    """One indexed source/doc file. Content itself is never stored."""

    model_config = ConfigDict(extra="forbid")

    path: str
    language: str
    size_bytes: int = 0
    mtime: float = 0.0
    content_hash: str = ""
    is_test: bool = False
    symbols: list[SymbolSignature] = Field(default_factory=list)
    routes: list[RouteContract] = Field(default_factory=list)
    schemas: list[SchemaContract] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)  # raw import names
    internal_imports: list[str] = Field(default_factory=list)  # resolved repo files
    calls: list[str] = Field(default_factory=list)  # called names, file level
    test_names: list[str] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)  # docs (.md) headings
    protocol_signals: list[dict] = Field(default_factory=list)  # M5c discovery
    parse_error: bool = False


class IndexStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files_indexed: int = 0
    files_added: int = 0
    files_changed: int = 0
    files_removed: int = 0
    files_reused: int = 0
    symbols: int = 0
    routes: int = 0
    schemas: int = 0
    test_files: int = 0
    tests: int = 0
    protocol_signals: int = 0


class CodeIndex(BaseModel):
    """Versioned, deletable/rebuildable cache of a codebase index."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = INDEX_SCHEMA_VERSION
    project_id: str | None = None
    root_name: str = ""
    index_hash: str = ""
    files: list[IndexedFile] = Field(default_factory=list)
    omitted_files: list[str] = Field(default_factory=list)
    truncated: bool = False
    stats: IndexStats = Field(default_factory=IndexStats)
    generated_at: str = Field(default_factory=utc_now_iso)

    def file_map(self) -> dict[str, IndexedFile]:
        return {f.path: f for f in self.files}


Confidence = Literal["high", "medium", "low", "inferred"]
UseCaseStatus = Literal["proposed", "approved", "rejected", "edited"]
UseCaseSource = Literal["code", "spec", "black_box", "ai_merged"]


class UseCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    actor: str = "User"
    goal: str = ""
    flows: list[str] = Field(default_factory=list)
    alternate_flows: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    confidence: Confidence = "medium"
    source: UseCaseSource = "code"
    status: UseCaseStatus = "proposed"
    stale: bool = False
    candidate_ids: list[str] = Field(default_factory=list)
    project_id: str | None = None
    index_hash: str = ""

    def to_dict(self) -> dict:
        data = self.model_dump()
        data["evidence"] = [
            {**e.model_dump(), "citation": e.citation()} for e in self.evidence
        ]
        return data


class UseCaseBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = USECASE_SCHEMA_VERSION
    project_id: str | None = None
    index_hash: str = ""
    mode: Literal["deterministic", "ai_enriched"] = "deterministic"
    notice: str | None = None
    use_cases: list[UseCase] = Field(default_factory=list)
    generated_at: str = Field(default_factory=utc_now_iso)

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "index_hash": self.index_hash,
            "mode": self.mode,
            "notice": self.notice,
            "generated_at": self.generated_at,
            "count": len(self.use_cases),
            "approved_count": sum(1 for u in self.use_cases if u.status == "approved"),
            "use_cases": [u.to_dict() for u in self.use_cases],
        }
