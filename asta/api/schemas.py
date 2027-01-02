"""Strict Pydantic v2 request schemas for the ASTA REST API (IF-API-002)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from asta.schema import MAX_WORKERS_LIMIT

REPORT_FORMAT_LITERAL = Literal[
    "json", "html", "markdown", "junit", "sarif", "csv", "pdf", "bug_cards"
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TokenRequest(_StrictModel):
    bootstrap_token: str = Field(min_length=1)


class RefreshRequest(_StrictModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(_StrictModel):
    refresh_token: str = Field(min_length=1)


class ProjectTokenRequest(_StrictModel):
    projects: list[str] = Field(min_length=1)
    scopes: list[Literal["read", "write"]] = Field(default_factory=lambda: ["read"])
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)


class ProjectCreateRequest(_StrictModel):
    path_or_url: str = Field(min_length=1)
    scope_types: list[str] = Field(default_factory=list)
    risk_approval: Literal["low", "medium", "high", "critical"] = "high"
    black_box: bool = False
    confirm_ownership: bool = False
    storage_state_ref: str | None = None


class ProjectUpdateRequest(_StrictModel):
    scope_types: list[str] | None = None
    risk_approval: Literal["low", "medium", "high", "critical"] | None = None
    status: Literal["active", "archived"] | None = None


class TargetUpdateRequest(_StrictModel):
    target_url: str = Field(min_length=1)
    confirm_ownership: bool = False
    storage_state_ref: str | None = None


class InspectionRequest(_StrictModel):
    spec_files: list[str] | None = None
    include_context: bool = False
    crawl: bool = False
    max_pages: int = Field(default=15, ge=1, le=200)
    max_depth: int = Field(default=2, ge=0, le=10)
    no_ai: bool = False
    model: str | None = None


class PlanCreateRequest(_StrictModel):
    scope_types: list[str] | None = None
    nl_request: str | None = None
    confirm_nl_scope: bool = False
    target_url: str | None = None
    openapi_spec: str | None = None
    changed_since: str | None = None
    full_suite: bool = False
    plan_name: str | None = None
    risk_approval: Literal["low", "medium", "high", "critical"] | None = None
    sidecar: bool = False
    start_cmd: str | None = None
    health_url: str | None = None
    sidecar_port: int = Field(default=8000, ge=1, le=65535)
    service_sidecars: list[str] | None = None
    shard: str | None = None
    import_specs: list[str] | None = None
    include_drafts: str | None = None
    propose_next: bool = False
    from_run_id: str | None = None
    no_ai: bool = False
    model: str | None = None
    browsers: list[str] | None = Field(default=None, max_length=3)
    viewports: list[str] | None = Field(default=None, max_length=12)
    themes: list[str] | None = Field(default=None, max_length=2)
    responsive: bool | None = None
    # M5b plan options (hash-bound like the CLI flags)
    techniques: list[str] | None = None
    mutation_paths: list[str] | None = None
    mutation_max_mutants: int = Field(default=200, ge=1, le=5000)
    mutation_timeout_seconds: int = Field(default=600, ge=10, le=3600)
    mutation_per_mutant_timeout_seconds: int = Field(default=60, ge=1, le=600)
    requires_mocks: list[str] | None = None
    mock_expect: list[str] | None = None
    mock_runtime: Literal["builtin", "wiremock"] = "builtin"
    # M5c protocol/async spec files (inside project, hash-bound)
    protocol_checks: list[str] | None = None
    async_checks: list[str] | None = None
    db_checks: list[str] | None = None
    authz_checks: list[str] | None = None
    load_checks: list[str] | None = None
    dast_checks: list[str] | None = None
    iac: bool = False
    iac_checks: list[str] | None = None
    visual: bool | None = None
    visual_threshold: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("visual_threshold", mode="before")
    @classmethod
    def _reject_bool_threshold(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("visual_threshold must be a number, not a boolean")
        return value


class PlanPatchRequest(_StrictModel):
    select: bool = True


class PlanApprovalRequest(_StrictModel):
    content_hash: str = Field(min_length=1)
    confirm_all: bool = False
    approved_check_ids: list[str] | None = None


class RunLaunchRequest(_StrictModel):
    types: list[str] | None = None
    plan_selector: str | None = None
    run_name: str | None = None
    fail_fast: bool = False
    timeout_override: int | None = Field(default=None, ge=1, le=7200)
    keep_artifacts_on_fail: bool = False
    max_workers: int | None = Field(default=None, strict=True, ge=1, le=MAX_WORKERS_LIMIT)


class RerunRequest(_StrictModel):
    types: list[str] | None = None
    plan_selector: str | None = None
    run_name: str | None = None
    flake_check: bool = False
    fail_fast: bool = False
    timeout_override: int | None = Field(default=None, ge=1, le=7200)
    keep_artifacts_on_fail: bool = False
    max_workers: int | None = Field(default=None, strict=True, ge=1, le=MAX_WORKERS_LIMIT)


class ReportGenerateRequest(_StrictModel):
    format: Literal[
        "json", "html", "markdown", "junit", "sarif", "csv", "pdf", "bug_cards", "all"
    ] = "json"
    replay: bool = False
    no_ai: bool = False
    model: str | None = None
