"""Data models for G3 test-code generation.

Generated tests are proposals until the user approves the exact diff
(step 4/5); nothing in this package writes into the target repo.
Assertion strength follows the case's expected-result provenance:
evidence/spec => concrete, inferred => weak only, user-confirmed
oracle (``--confirm-expected``) => concrete value assertions.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.understand.models import utc_now_iso

CODEGEN_SCHEMA_VERSION = "1.0"

Generator = Literal["template", "ai", "fallback"]
AssertionStrength = Literal["concrete", "weak", "user_confirmed"]
GeneratedStatus = Literal["proposed", "approved", "rejected", "applied", "stale"]
ConcretizationKind = Literal["api", "unit_schema", "unit_symbol"]

AssertionKind = Literal[
    "status_eq",          # assert resp.status_code == value
    "status_success",     # assert 200 <= resp.status_code < 300
    "status_4xx",         # assert 400 <= resp.status_code < 500
    "status_not_5xx",     # assert resp.status_code < 500
    "response_keys",      # assert set(resp.json()) >= fields
    "response_field_type",  # assert isinstance(resp.json()[field], type)
    "finite_field",       # assert math.isfinite(resp.json()[field])
    "field_eq",           # assert resp.json()[field] == value (confirmed/spec)
    "construct_ok",       # schema instance built; attrs match inputs
    "raises_validation",  # pytest.raises(ValidationError)
    "result_not_none",    # symbol call returned something
    "result_eq",          # symbol call == value (confirmed/spec only)
    "result_finite",      # math.isfinite(symbol result)
]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Assertion(BaseModel):
    """One planned assertion; templates render it, AI output is capped by it."""

    model_config = ConfigDict(extra="forbid")

    kind: AssertionKind
    field: str | None = None
    value: Any = None
    fields: list[str] = Field(default_factory=list)
    field_types: dict[str, str] = Field(default_factory=dict)
    # Render inside ``if resp.status_code == 200:`` (weak shape/finite checks
    # on cases whose success is not itself asserted).
    conditional_on_success: bool = False


class Concretization(BaseModel):
    """Concrete inputs + assertion plan for one case, or a decline reason."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    kind: ConcretizationKind | None = None
    assertion_strength: AssertionStrength = "weak"
    expected_source: str = "inferred"
    # api
    method: str | None = None
    path: str | None = None
    body: dict[str, Any] | None = None
    app_module_file: str | None = None  # repo-relative file defining the app
    app_name: str = "app"
    # unit_schema / unit_symbol
    schema_name: str | None = None
    schema_kind: str | None = None
    symbol_name: str | None = None
    source_file: str | None = None  # repo-relative file defining schema/symbol
    kwargs: dict[str, Any] = Field(default_factory=dict)
    assertions: list[Assertion] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    decline_reason: str | None = None

    @property
    def concretizable(self) -> bool:
        return self.decline_reason is None and self.kind is not None

    def concrete_inputs(self) -> dict[str, Any]:
        if self.kind == "api":
            return {"method": self.method, "path": self.path, "body": self.body}
        return {"kwargs": self.kwargs}


class GeneratedTest(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")

    case_id: str
    case_signature: str = ""
    use_case_id: str = ""
    title: str = ""
    type: str = ""
    target_file: str = ""  # repo-relative path it would occupy on apply
    test_name: str = ""
    generator: Generator = "template"
    assertion_strength: AssertionStrength = "weak"
    expected_source: str = "inferred"
    concrete_inputs: dict[str, Any] = Field(default_factory=dict)
    assertions: list[Assertion] = Field(default_factory=list)
    status: GeneratedStatus = "proposed"
    content_hash: str = ""  # sha256 of this test's code block
    code: str = ""  # the test function source (no file header/imports)

    @property
    def node_id(self) -> str:
        return f"{self.target_file}::{self.test_name}" if self.target_file else self.test_name

    def to_dict(self) -> dict:
        data = self.model_dump()
        data["node_id"] = self.node_id
        return data


class GeneratedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str  # repo-relative target path
    content: str = ""
    hash: str = ""
    case_ids: list[str] = Field(default_factory=list)


class DeclinedCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    reason: str


class CodegenBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = CODEGEN_SCHEMA_VERSION
    project_id: str | None = None
    case_bundle_hash: str = ""
    index_hash: str = ""
    mode: Literal["deterministic", "ai_assisted"] = "deterministic"
    notices: list[str] = Field(default_factory=list)
    tests: list[GeneratedTest] = Field(default_factory=list)
    files: list[GeneratedFile] = Field(default_factory=list)
    declined: list[DeclinedCase] = Field(default_factory=list)
    # Content hash at last approval; apply refuses if code changed since.
    approved_hash: str | None = None
    # Write-back record (step 5); empty until applied.
    applied_branch: str | None = None
    applied_commit: str | None = None
    applied_base_branch: str | None = None
    pr_url: str | None = None
    generated_at: str = Field(default_factory=utc_now_iso)

    def content_hash(self) -> str:
        """Hash binding approval to exact generated content + case identity.

        Excludes review status / generated_at so approving does not change
        the hash being approved; any code or case change does.
        """
        payload = {
            "files": sorted((f.path, f.hash) for f in self.files),
            "tests": sorted(
                (t.case_id, t.case_signature, t.node_id, t.content_hash)
                for t in self.tests
            ),
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "case_bundle_hash": self.case_bundle_hash,
            "index_hash": self.index_hash,
            "mode": self.mode,
            "notices": self.notices,
            "generated_at": self.generated_at,
            "content_hash": self.content_hash(),
            "count": len(self.tests),
            "approved_count": sum(1 for t in self.tests if t.status == "approved"),
            "concrete_count": sum(
                1 for t in self.tests if t.assertion_strength == "concrete"
            ),
            "weak_count": sum(
                1 for t in self.tests if t.assertion_strength == "weak"
            ),
            "user_confirmed_count": sum(
                1 for t in self.tests if t.assertion_strength == "user_confirmed"
            ),
            "declined": [d.model_dump() for d in self.declined],
            "files": [
                {"path": f.path, "hash": f.hash, "case_ids": f.case_ids}
                for f in self.files
            ],
            "tests": [t.to_dict() for t in self.tests],
            "approved_hash": self.approved_hash,
            "applied_branch": self.applied_branch,
            "applied_commit": self.applied_commit,
            "applied_base_branch": self.applied_base_branch,
            "pr_url": self.pr_url,
        }
