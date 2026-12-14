"""M1b isolated execution runner integrating DockerSandbox, PytestAdapter, Persistence, and Evaluator.

This module must never import or invoke any AI/LLM module and must never fall back to SubprocessSandbox.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jsonschema

from asta.adapters.manifest import AdapterRegistry, validate_command_args
from asta.adapters.pytest_adapter import PytestAdapter, PytestExecutionOutput
from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity, SecretRedactor
from asta.coverage import (
    CoverageReport,
    merge_coverage_reports,
    parse_go_coverprofile,
    parse_jest_coverage_summary,
    parse_pytest_cov_json,
)
from asta.credentials import (
    CredentialInjectionManager,
    CredentialPurpose,
    CredentialReference,
    CredentialReferenceType,
)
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
from asta.language_boundary import LanguageBoundaryEngine
from asta.models import Plan, Project
from asta.persistence import PersistenceManager
from asta.planner import PlanCheck
from asta.recommendation import ApprovalBinding, RecommendationReviewWorkflow
from asta.reporting import ReportComposer
from asta.state_machine import AttemptState, CheckState, RunState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.sandbox import ExecutionRequest, MountSpec, NetworkPolicy, ResourceLimits

logger = logging.getLogger(__name__)

IGNORED_HASH_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".asta"}
)


def _redact_api_worker_stdout(
    stdout: str, extra_canaries: tuple[str, ...] | list[str] = ()
) -> tuple[str, bool]:
    """Redact API worker JSON structurally so secret removal cannot corrupt JSON syntax."""
    redacted, findings = SecretRedactor.redact_json_text(stdout, extra_canaries=extra_canaries)
    return redacted, bool(findings)


STORAGE_STATE_FILENAME = "storageState.json"
STORAGE_STATE_CONTAINER_PATH = "/workspace/outputs/storageState.json"


def _is_ephemeral_auth_file(path: Path) -> bool:
    """Ephemeral auth material must never be preserved or collected as evidence."""
    return path.name.lower() == STORAGE_STATE_FILENAME.lower()


def _write_private_file(path: Path, content: str) -> None:
    """Write a secret-bearing scratch file atomically private (0o600 from creation)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)


def _iso_week_cache_suffix(moment: Any) -> str:
    """Weekly cache rotation key using the ISO year (not calendar year)."""
    iso_year, iso_week, _ = moment.isocalendar()
    return f"w{iso_year}-{iso_week}"


def _canary_variants(canary: str) -> list[bytes]:
    raw = canary.encode("utf-8", errors="ignore")
    if not raw:
        return []
    import base64

    return [
        raw,
        base64.b64encode(raw),
        base64.urlsafe_b64encode(raw),
        raw.hex().encode("ascii"),
        raw.hex().upper().encode("ascii"),
        canary.encode("utf-16-le", errors="ignore"),
    ]


def _contains_any_canary(content: bytes, canaries: tuple[str, ...] | list[str]) -> bool:
    """Byte-level canary scan for binary evidence (traces/screenshots/video).

    Binary media cannot be text-redacted without corruption; when a known
    session secret appears in the bytes the file is quarantined (never
    stored, never preserved) instead of persisted with the secret. Playwright
    traces are DEFLATED zips whose headers would never match a raw substring
    scan, so zip entries are decompressed and scanned too, plus common
    encodings (base64/hex/UTF-16) an authenticated page or test could emit.
    """
    if not canaries:
        return False
    haystacks: list[bytes] = [content]
    try:
        import io
        import zipfile

        if zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                total = 0
                for info in archive.infolist():
                    if info.file_size > 32 * 1024 * 1024:
                        continue
                    total += info.file_size
                    if total > 64 * 1024 * 1024:
                        break
                    try:
                        haystacks.append(archive.read(info))
                    except (OSError, RuntimeError, zipfile.BadZipFile):
                        continue
    except (OSError, zipfile.BadZipFile):
        pass
    for canary in canaries:
        if not canary:
            continue
        for variant in _canary_variants(canary):
            if any(variant in haystack for haystack in haystacks):
                return True
    return False


def _merge_axe_reports(contents: list[bytes]) -> bytes:
    """Merge every axe JSON report so no spec file's violations are masked."""
    violations: list[Any] = []
    for content in contents:
        try:
            data = json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue  # a malformed report never masks later valid ones
        if isinstance(data, dict) and isinstance(data.get("violations"), list):
            violations.extend(data["violations"])
    return json.dumps({"violations": violations}).encode("utf-8")


COVERAGE_OUTPUT_FILES: dict[str, str] = {
    "pytest_adapter": "coverage.json",
    "jest_adapter": "coverage/coverage-summary.json",
    "go_test_adapter": "coverage.out",
}


def parse_coverage_bytes(adapter_id: str, content: bytes) -> CoverageReport | None:
    """Parse a coverage artifact host-side; malformed input is never measured."""
    try:
        if adapter_id == "pytest_adapter":
            return parse_pytest_cov_json(json.loads(content.decode("utf-8")))
        if adapter_id == "jest_adapter":
            return parse_jest_coverage_summary(json.loads(content.decode("utf-8")))
        if adapter_id == "go_test_adapter":
            return parse_go_coverprofile(content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return None


class PreflightError(ValueError):
    """Raised when plan, approval, scope, or policy preflight fails before execution."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class BlockedExecutionError(RuntimeError):
    """Raised when isolation worker or prerequisites are unavailable (no worker started)."""

    def __init__(self, message: str, run_id: str | None = None, exit_code: int = 2) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.exit_code = exit_code


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def compute_source_tree_hash(source_path: Path) -> str:
    """Compute a deterministic SHA-256 hash of the target source tree without modifying files."""
    root = Path(source_path).resolve()
    hasher = hashlib.sha256()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Source path is not an accessible directory: {root}")

    entries: list[Path] = []
    for current_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_HASH_DIRS)
        for filename in sorted(files):
            entries.append(Path(current_root) / filename)

    for file_path in sorted(entries, key=lambda p: p.relative_to(root).as_posix()):
        rel = file_path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        if file_path.is_symlink():
            hasher.update(b"SYMLINK:")
            hasher.update(os.readlink(file_path).encode("utf-8", errors="replace"))
        else:
            with file_path.open("rb") as handle:
                while chunk := handle.read(65536):
                    hasher.update(chunk)
        hasher.update(b"\x00")
    return hasher.hexdigest()


@dataclass
class RunExecutionSummary:
    """Structured summary returned by WorkerRunner and persisted to run_<n>.json."""

    run_id: str
    project_id: str
    project_name: str
    plan_revision: int
    content_hash: str
    binding_id: str
    status: str
    verdict: str
    quality_disposition: str
    started_at: str
    completed_at: str
    scope_types: list[str]
    checks_total: int
    passed_count: int
    failed_count: int
    flaky_count: int
    skipped_count: int
    blocked_count: int
    unsupported_count: int
    inconclusive_count: int
    error_count: int
    source_hash_before: str
    source_hash_after: str
    source_unchanged: bool
    worker_started: bool
    cleanup: dict[str, Any]
    unmeasured: dict[str, str]
    checks: list[dict[str, Any]] = field(default_factory=list)
    excluded_checks: list[str] = field(default_factory=list)
    quality_reason: str | None = None
    partial_reason: str | None = None
    exit_code: int = 0
    coverage: dict[str, Any] | None = None
    quality_gates: dict[str, Any] | None = None
    security_findings: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _serialize_adapter_output(
    adapter_output: Any,
) -> dict[str, Any] | None:
    """Serialize supported adapter result contracts for persisted attempts."""
    if adapter_output is None:
        return None
    if hasattr(adapter_output, "to_dict"):
        return adapter_output.to_dict()
    if isinstance(adapter_output, dict):
        return dict(adapter_output)
    raise TypeError(
        "Adapter output must implement to_dict(), be a validated result dictionary, or None; "
        f"got {type(adapter_output).__name__}"
    )


def validate_approval_and_execution_bindings(
    *,
    project: Project,
    plan: Plan,
    binding: ApprovalBinding | None,
    selected_types: list[str],
    adapter_registry: AdapterRegistry,
) -> list[PlanCheck]:
    """Verify exact plan, approval binding, execution specs, and scope before any worker starts."""
    if getattr(project, "status", "active") == "archived":
        raise PreflightError(
            f"Project '{project.name}' is archived and read-only. Update status to active before running checks."
        )

    if not project.ownership_confirmed or not project.authorization_confirmed:
        raise PreflightError(
            "Project ownership/authorization is not confirmed. Run 'asta project add' first."
        )

    if list(plan.scope_types) != list(project.scope.types):
        raise PreflightError(
            "Saved plan scope is stale relative to project scope. Regenerate with 'asta plan' and re-approve."
        )

    outside_scope = sorted(set(selected_types) - set(project.scope.types))
    if outside_scope:
        raise PreflightError(
            "Requested types are outside the saved project scope: "
            + ", ".join(outside_scope)
            + ". Update and review the plan before running."
        )

    if binding is None:
        raise PreflightError(
            "Approval missing: no approval binding found for the current plan. "
            "No worker was started and no run record was created. Run 'asta approve' first."
        )

    if not binding.valid:
        raise PreflightError(
            f"Approval binding '{binding.binding_id}' is invalidated ({binding.invalidation_reason}). "
            "No worker was started and no run record was created. Re-approve the current plan."
        )

    if (
        binding.plan_content_hash != plan.content_hash
        or binding.plan_revision != plan.plan_revision
    ):
        raise PreflightError(
            "Approval binding is stale: plan revision or content hash changed. "
            "No worker was started and no run record was created. Run 'asta approve' for the current plan."
        )

    if set(binding.scope_types) != set(plan.scope_types):
        raise PreflightError(
            "Approval binding scope does not match the current plan. Re-approve with 'asta approve'."
        )

    plan_policy = (
        plan.provenance.policy_version
        if hasattr(plan.provenance, "policy_version")
        else plan.provenance.get("policy_version", "1.0")
    )
    if binding.policy_version != plan_policy:
        raise PreflightError(
            "Approval binding policy version does not match the current plan. Re-approve with 'asta approve'."
        )

    resolved_source = str(Path(project.source_path).resolve())
    if not binding.source_path or binding.source_path != resolved_source:
        raise PreflightError(
            "Approval binding does not bind the current execution source identity (stale M1a or mismatched binding). "
            "Regenerate the plan with 'asta plan' and re-approve with 'asta approve'."
        )

    selected_set = set(selected_types)
    included_checks = [
        check for check in plan.get_included_checks() if check.test_type in selected_set
    ]
    if not included_checks:
        raise PreflightError(
            f"No included executable checks match selected types ({', '.join(selected_types)})."
        )

    boundary_engine = LanguageBoundaryEngine()
    from asta.capability import CapabilityRegistry

    cap_registry = CapabilityRegistry()

    for check in included_checks:
        if check.capability_id in getattr(binding, "excluded_checks", []):
            raise PreflightError(
                f"Check '{check.capability_id}' is marked excluded in approval binding '{binding.binding_id}'."
            )
        if check.capability_id not in binding.approved_checks:
            raise PreflightError(
                f"Check '{check.capability_id}' is not covered by approval binding '{binding.binding_id}'. "
                "Re-approve with 'asta approve'."
            )
        spec = check.execution_spec
        if not spec:
            raise PreflightError(
                f"Plan check '{check.capability_id}' lacks M1b execution bindings. "
                "Regenerate the plan with 'asta plan' and create a fresh approval with 'asta approve'."
            )
        bound_spec = binding.execution_bindings.get(check.capability_id)
        if bound_spec != spec:
            raise PreflightError(
                f"Approval binding does not match execution specification for '{check.capability_id}'. "
                "Regenerate the plan and re-approve."
            )
        if spec.get("source_path") != resolved_source:
            raise PreflightError(
                f"Source identity mismatch in plan check '{check.capability_id}'. Regenerate and re-approve."
            )
        if spec.get("auth_session") and check.adapter_id not in {
            "httpx_adapter",
            "schemathesis_adapter",
            "playwright_adapter",
        }:
            raise PreflightError(
                f"Check '{check.capability_id}' ({check.adapter_id}) carries an auth_session "
                "binding this adapter cannot honor; refusing silent unauthenticated execution."
            )
        net_policy = spec.get("network_policy", {})
        manifest = adapter_registry.get(check.adapter_id)
        if manifest is None:
            raise PreflightError(f"Adapter '{check.adapter_id}' is not registered.")
        if check.adapter_id in {
            "pytest_adapter",
            "jest_adapter",
            "go_test_adapter",
            "junit_adapter",
            "dotnet_test_adapter",
        }:
            if net_policy.get("enabled", False):
                raise PreflightError(
                    f"Check '{check.capability_id}' ({check.adapter_id}) must enforce network disabled (network_policy.enabled=False)."
                )
            validate_command_args(manifest, list(spec.get("command_argv", [])))
        elif check.adapter_id == "security_adapter":
            if net_policy.get("enabled", False):
                raise PreflightError(
                    f"Security check '{check.capability_id}' must enforce network disabled "
                    "(Phase-2 scans run --network none; vuln DBs sync in Phase 1)."
                )
            from asta.adapters.security_adapter import (
                SECURITY_TOOLS,
                TOOL_CAPABILITY,
                SecurityAdapter,
            )

            tool = spec.get("tool")
            if tool not in SECURITY_TOOLS:
                raise PreflightError(f"Security check '{check.capability_id}' has no bound tool.")
            # Tool must be the one bound to this capability, and the argv is
            # pinned to the planner's canonical requirement path — neither is
            # taken from the (attacker-influenceable) spec fields themselves.
            if TOOL_CAPABILITY.get(str(tool)) != check.capability_id:
                raise PreflightError(
                    f"Security check '{check.capability_id}' tool '{tool}' does not match its capability."
                )
            if spec.get("fail_on_severity") not in (None, "critical", "high", "medium", "low"):
                raise PreflightError(
                    f"Security check '{check.capability_id}' has an invalid fail_on_severity."
                )
            sec_adapter = SecurityAdapter()
            expected_argv = sec_adapter.build_command(
                tool=tool,
                requirement_path="/workspace/source/requirements.txt",
            )
            if list(spec.get("command_argv", [])) != expected_argv:
                raise PreflightError(
                    f"Security check '{check.capability_id}' uses an unapproved scanner command."
                )
            if spec.get("output_path") != sec_adapter.output_path_for(tool):
                raise PreflightError(
                    f"Security check '{check.capability_id}' scan report path is not confined to /workspace/outputs."
                )
        elif check.adapter_id == "playwright_adapter":
            if net_policy.get("enabled") is not True or not net_policy.get("allowed_targets"):
                raise PreflightError(
                    f"Playwright check '{check.capability_id}' lacks an explicit target-scoped network policy."
                )
            validate_command_args(manifest, list(spec.get("command_argv", [])))
            _pw_auth = spec.get("auth_session")
            if isinstance(_pw_auth, dict) and _pw_auth.get("mode"):
                if _pw_auth.get("mode") not in {"header_token", "token_exchange", "storage_state"}:
                    raise PreflightError(
                        f"Playwright check '{check.capability_id}' has an unsupported auth mode."
                    )
                for _ref_key in ("credential_reference", "storage_state_ref"):
                    _ref = _pw_auth.get(_ref_key)
                    if _ref is not None and not str(_ref).startswith(("env:", "os-keyring:")):
                        raise PreflightError(
                            f"Playwright check '{check.capability_id}' auth {_ref_key} must be a credential reference (env:/os-keyring:), never a secret value."
                        )
                if _pw_auth.get("storage_state_path") not in (None, STORAGE_STATE_CONTAINER_PATH):
                    raise PreflightError(
                        f"Playwright check '{check.capability_id}' storage_state_path must be the fixed scratch path."
                    )
                if _pw_auth.get("mode") in {"header_token", "token_exchange"}:
                    raise PreflightError(
                        f"Playwright check '{check.capability_id}' auth mode '{_pw_auth.get('mode')}' is not supported for browser checks; use storage_state."
                    )
        elif check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}:
            expected_argv = [
                "python",
                "-m",
                "asta.worker.api_worker",
                "--input",
                "/workspace/outputs/api_input.json",
            ]
            if spec.get("command_argv") != expected_argv:
                raise PreflightError(
                    f"API check '{check.capability_id}' uses an unapproved worker command."
                )
            if net_policy.get("enabled") is not True or not net_policy.get("allowed_targets"):
                raise PreflightError(
                    f"API check '{check.capability_id}' lacks an explicit target-scoped egress policy."
                )
            if net_policy.get("allow_metadata_endpoints", False):
                raise PreflightError("Cloud metadata endpoints cannot be enabled for API checks.")
            if (spec.get("auth_session") or {}).get("mode") == "storage_state":
                raise PreflightError(
                    f"API check '{check.capability_id}' auth mode 'storage_state' is not supported; use header_token or token_exchange."
                )
            target_url = spec.get("target_url")
            if not isinstance(target_url, str):
                raise PreflightError(f"API check '{check.capability_id}' has no target URL.")
            from urllib.parse import urlsplit

            parsed = urlsplit(target_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise PreflightError(f"API check '{check.capability_id}' target URL is invalid.")
            host = (
                f"[{parsed.hostname.lower()}]"
                if ":" in parsed.hostname
                else parsed.hostname.lower()
            )
            port = parsed.port
            default_port = 443 if parsed.scheme == "https" else 80
            expected_origin = f"{parsed.scheme}://{host}" + (
                f":{port}" if port and port != default_port else ""
            )
            if net_policy.get("allowed_targets") != [expected_origin]:
                raise PreflightError(
                    f"API check '{check.capability_id}' target is not exactly bound to its approved origin."
                )
            if spec.get("source_path") != resolved_source:
                raise PreflightError(
                    f"API check '{check.capability_id}' source identity is stale; regenerate the plan."
                )
            if check.adapter_id == "httpx_adapter":
                from asta.adapters.httpx_adapter import HttpxAdapter

                try:
                    HttpxAdapter().validate_assertions(spec.get("assertions") or [])
                except ValueError as exc:
                    raise PreflightError(f"Invalid bound HTTPX assertions: {exc}") from exc
            if check.adapter_id == "schemathesis_adapter":
                spec_path = spec.get("openapi_spec")
                if (
                    not isinstance(spec_path, str)
                    or Path(spec_path).is_absolute()
                    or ".." in Path(spec_path).parts
                ):
                    raise PreflightError(
                        "OpenAPI specification must be bound as a safe relative source path."
                    )
                digest = spec.get("openapi_sha256")
                if not isinstance(digest, str) or len(digest) != 64:
                    raise PreflightError(
                        "OpenAPI specification SHA-256 binding is missing or malformed."
                    )
        else:
            raise PreflightError(
                f"Adapter '{check.adapter_id}' is not permitted for sandboxed execution."
            )

        if check.adapter_id in {"httpx_adapter", "schemathesis_adapter", "security_adapter"}:
            # Security scans are language-agnostic static analysis over the
            # read-only source copy; the language boundary does not apply.
            continue

        lang_binding = boundary_engine.determine_binding(
            capability_id=check.capability_id,
            project_profile=project.profile.to_dict(),
            capability_registry=cap_registry,
            project_scope=project.scope.to_dict(),
        )
        valid_lang, lang_reason = boundary_engine.validate_binding(
            lang_binding, project.profile.to_dict()
        )
        if not valid_lang:
            raise PreflightError(
                f"Language boundary check failed for '{check.capability_id}': {lang_reason}"
            )

    return included_checks


def write_run_json_summary(workspace_path: Path, project: Project, summary: dict[str, Any]) -> Path:
    """Atomically persist run summary JSON alongside SQLite state."""
    runs_dir = project.get_runs_dir(workspace_path)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = summary["run_id"]
    existing_files = sorted(runs_dir.glob("run_*.json"))
    target = None
    for path in existing_files:
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("run_id") == run_id:
                target = path
                break
        except Exception:
            pass
    if target is None:
        next_idx = 1
        for path in existing_files:
            stem = path.stem
            if stem.startswith("run_") and stem[4:].isdigit():
                next_idx = max(next_idx, int(stem[4:]) + 1)
        target = runs_dir / f"run_{next_idx}.json"

    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)
    return target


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
        # left in worker scratch (ASTA-214/C2): previous runs are over, so
        # any such file is orphaned session material by definition.
        try:
            scratch_root = self.persistence.artifacts_dir / "worker_scratch"
            if scratch_root.is_dir():
                for stale in scratch_root.rglob(STORAGE_STATE_FILENAME):
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError:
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
    }

    def _image_for_adapter(self, adapter_id: str) -> str:
        """Resolve hardened Docker worker image for an execution adapter."""
        if adapter_id in {"pytest_adapter", "httpx_adapter", "schemathesis_adapter"}:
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
        probe = self._create_sandbox(run_id=run_id, image=self.worker_image)
        try:
            if not isinstance(probe, DockerSandbox):
                return False, "Non-Docker sandbox rejected; Docker worker is required.", {}
            if not probe.is_available:
                return (
                    False,
                    f"Docker worker unavailable (Linux Docker daemon unreachable or image '{self.worker_image}' missing). "
                    "Start Docker Desktop (WSL2 backend) and build the worker image.",
                    {},
                )
            return True, "Docker worker ready", probe.get_image_provenance()
        finally:
            probe.cleanup()

    def _check_extra_adapter_images_ready(
        self, run_id: str, checks: list[PlanCheck]
    ) -> tuple[bool, str]:
        """Verify availability of any non-default language worker images needed by checks."""
        checked: set[str] = {self.worker_image}
        for check in checks:
            img = self._image_for_adapter(check.adapter_id)
            if img in checked:
                continue
            checked.add(img)
            probe = self._create_sandbox(run_id=run_id, image=img)
            try:
                if not isinstance(probe, DockerSandbox) or not probe.is_available:
                    return (
                        False,
                        f"Docker worker unavailable (Linux Docker daemon unreachable or image '{img}' missing). "
                        "Start Docker Desktop (WSL2 backend) and build the worker image.",
                    )
            finally:
                probe.cleanup()
        return True, "Extra adapter worker images ready"

    def _check_target_prerequisites(self, project: Project, checks: list[PlanCheck]) -> str | None:
        source_root = Path(project.source_path).resolve()
        if not source_root.exists() or not source_root.is_dir():
            return f"Target source directory is inaccessible: {source_root}"

        for check in checks:
            if check.state == "blocked":
                return check.reason or f"Check '{check.capability_id}' is blocked"
            spec = check.execution_spec or {}
            pkg_dir = str(spec.get("package_dir") or ".").strip("/") or "."
            check_root = source_root if pkg_dir == "." else (source_root / pkg_dir)
            for sel in spec.get("selectors", []):
                sel_path = sel.split("::", 1)[0]
                if sel_path == "./...":
                    if not check_root.exists() or not check_root.is_dir():
                        return (
                            f"Configured package directory '{pkg_dir}' does not exist in target project"
                        )
                    continue
                if not (check_root / sel_path).exists():
                    return f"Configured test selector '{sel}' does not exist in target project"
        return None

    def _prepare_environments(
        self,
        project: Project,
        checks: list[PlanCheck],
        source_path: Path,
        progress_cb: Callable[[str], None] | None = None,
    ) -> dict[str, tuple[Path, dict[str, str]]]:
        """
        Phase 1: Prepare dependencies into persistent project-scoped .asta/env_cache/.

        Returns mapping adapter_id -> (cache_dir, runtime_env_overrides) for read-only
        mounting during Phase 2 execution.
        """
        lockfile_patterns = {
            "pytest_adapter": ["requirements.txt", "requirements-dev.txt", "pyproject.toml", "Pipfile", "poetry.lock"],
            "junit_adapter": ["pom.xml", "build.gradle", "build.gradle.kts"],
            "jest_adapter": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"],
            "go_test_adapter": ["go.mod", "go.sum"],
            "dotnet_test_adapter": ["*.csproj", "*.sln"],
            "playwright_adapter": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"],
            "security_adapter": [
                "requirements.txt", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                "go.sum", "poetry.lock", "Pipfile.lock", "Cargo.lock", "pyproject.toml",
            ],
        }

        adapter_lockfiles: dict[str, list[str]] = {}
        adapter_pkg_dirs: dict[str, str] = {}
        for check in checks:
            if check.state != "included" or check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}:
                continue
            adapter_id = check.adapter_id
            spec = check.execution_spec or {}
            pkg_dir = str(spec.get("package_dir") or ".").strip("/") or "."
            adapter_pkg_dirs.setdefault(adapter_id, pkg_dir)
            bucket = adapter_lockfiles.setdefault(adapter_id, [])
            for lf in spec.get("lockfiles", []):
                if lf not in bucket:
                    bucket.append(lf)

            patterns = lockfile_patterns.get(adapter_id, [])
            search_root = source_path if pkg_dir == "." else (source_path / pkg_dir)
            skip_parts = set(IGNORED_HASH_DIRS) | {"dist", "build"}
            for pattern in patterns:
                if pattern.startswith("*"):
                    import glob

                    for match in glob.glob(str(search_root / "**" / pattern), recursive=True):
                        rel_path = Path(match).relative_to(source_path)
                        if any(part in skip_parts for part in rel_path.parts):
                            continue
                        rel = rel_path.as_posix()
                        if rel not in bucket:
                            bucket.append(rel)
                else:
                    candidate = search_root / pattern
                    if candidate.exists():
                        rel = candidate.relative_to(source_path).as_posix()
                        if rel not in bucket:
                            bucket.append(rel)
                    elif search_root != source_path and (source_path / pattern).exists():
                        if pattern not in bucket:
                            bucket.append(pattern)
                    else:
                        for match in sorted(search_root.rglob(pattern)):
                            if not match.is_file():
                                continue
                            rel_path = match.relative_to(source_path)
                            if any(part in skip_parts for part in rel_path.parts):
                                continue
                            rel = rel_path.as_posix()
                            if rel not in bucket:
                                bucket.append(rel)

        prepared_caches: dict[str, tuple[Path, dict[str, str]]] = {}
        for adapter_id, lockfiles in adapter_lockfiles.items():
            if not lockfiles:
                continue

            adapter_check = next(
                (c for c in checks if c.adapter_id == adapter_id and c.state == "included"),
                None,
            )
            if not adapter_check:
                continue

            if progress_cb:
                progress_cb(f"Preparing {adapter_id} environment ({', '.join(lockfiles)})...")

            spec = adapter_check.execution_spec or {}
            limits_cfg = spec.get("limits", {})
            limits = ResourceLimits(
                cpu_cores=float(limits_cfg.get("cpu_cores", 2.0)),
                memory_mb=int(limits_cfg.get("memory_mb", 2048)),
                disk_mb=int(limits_cfg.get("disk_mb", 512)),
                max_processes=int(limits_cfg.get("max_processes", 50)),
                wall_clock_seconds=int(limits_cfg.get("timeout_seconds", 300)),
                output_mb=int(limits_cfg.get("output_mb", 5)),
            )
            req = ExecutionRequest(
                command=spec.get("command_argv", ["python", "-m", "pytest"]),
                workdir=spec.get("workdir", "/workspace/source"),
                env={},
                resource_limits=limits,
                network_policy=NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False),
                mounts=[MountSpec(source=str(source_path), target="/workspace/source", read_only=True)],
                timeout_seconds=int(limits_cfg.get("timeout_seconds", 300)),
            )

            img_name = self._image_for_adapter(adapter_id)
            pkg_dir = adapter_pkg_dirs.get(adapter_id, ".")
            sandbox = self._create_sandbox(run_id=f"prep-{uuid.uuid4().hex[:8]}", image=img_name)
            try:
                prov = sandbox.get_image_provenance() if hasattr(sandbox, "get_image_provenance") else {}
                img_id = str(prov.get("image_id") or img_name)
                cache_key = DockerSandbox.compute_env_cache_key(source_path, lockfiles, adapter_id, img_id)
                if adapter_id == "security_adapter":
                    # Vulnerability DBs must refresh even when lockfiles are
                    # unchanged (I6): rotate the security cache weekly so
                    # Phase-1 sync re-runs and Phase-2 stays current.
                    cache_key = f"{cache_key}-{_iso_week_cache_suffix(datetime.now(UTC))}"
                cache_dir = (self.workspace_path / ".asta" / "env_cache" / project.id / cache_key).resolve()
                try:
                    sandbox.prepare_env(
                        req,
                        lockfiles=lockfiles,
                        cache_dir=cache_dir,
                        cache_key=cache_key,
                        adapter_id=adapter_id,
                        package_dir=pkg_dir,
                    )
                except TypeError:
                    sandbox.prepare_env(req, lockfiles=lockfiles)

                if DockerSandbox.is_env_cache_ready(cache_dir, cache_key):
                    env_overrides: dict[str, str] = {}
                    if adapter_id == "pytest_adapter":
                        env_overrides["PYTHONPATH"] = "/workspace/env_cache/py:/workspace/source"
                        env_overrides["PATH"] = "/workspace/env_cache/py/bin:/usr/local/bin:/usr/bin:/bin"
                    elif adapter_id in {"jest_adapter", "playwright_adapter"}:
                        env_overrides["NODE_PATH"] = "/workspace/env_cache/node/node_modules"
                        env_overrides["PATH"] = "/workspace/env_cache/node/node_modules/.bin:/usr/local/bin:/usr/bin:/bin"
                    elif adapter_id == "go_test_adapter":
                        env_overrides["GOMODCACHE"] = "/workspace/env_cache/go/pkg/mod"
                        env_overrides["GOPATH"] = "/workspace/env_cache/go"
                        env_overrides["GOCACHE"] = "/workspace/outputs/.gocache"
                    elif adapter_id == "junit_adapter":
                        env_overrides["MAVEN_OPTS"] = "-Dmaven.repo.local=/workspace/env_cache/m2"
                        env_overrides["GRADLE_USER_HOME"] = "/workspace/env_cache/gradle"
                    elif adapter_id == "dotnet_test_adapter":
                        env_overrides["NUGET_PACKAGES"] = "/workspace/env_cache/nuget"
                    prepared_caches[adapter_id] = (cache_dir, env_overrides)
            except Exception as exc:
                logger.warning("Dependency installation for %s failed: %s", adapter_id, exc)
            finally:
                sandbox.cleanup()

        return prepared_caches

    def _start_sidecar(
        self,
        run_id: str,
        worker_id: str,
        source_path: Path,
        sidecar_config: dict[str, Any],
        progress_cb: Callable[[str], None] | None = None,
    ) -> tuple:
        """Start an isolated app sidecar container reachable at alias 'sidecar' on an internal bridge."""
        start_cmd = sidecar_config.get("start_cmd")
        health_url = sidecar_config.get("health_url", "/health")
        sidecar_port = int(sidecar_config.get("port", 8000) or 8000)

        if not start_cmd:
            raise ValueError("Sidecar start_cmd is required")

        network_name = f"asta-sidecar-{run_id}"
        sandbox = self._create_sandbox(run_id=run_id)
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
                env={},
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
            host_config["network_mode"] = network_name

            container = sandbox._client.api.create_container(
                image=sandbox._image,
                command=start_argv,
                working_dir=req.workdir,
                environment={},
                host_config=host_config,
                user="1000:1000",
                stdin_open=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "sidecar"},
            )
            sidecar_container = sandbox._client.containers.get(container["Id"])
            try:
                network.connect(sidecar_container, aliases=["sidecar"])
            except Exception:
                pass
            sidecar_container.start()

            health_path = health_url if str(health_url).startswith("/") else f"/{health_url}"
            self._sidecar_port = sidecar_port
            sidecar_health_url = f"http://127.0.0.1:{sidecar_port}{health_path}"
            return sidecar_container, network_name, sidecar_health_url
        except Exception as exc:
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
    ) -> None:
        """Poll app sidecar readiness from inside the container network (internal=True safe)."""
        import time

        container = getattr(self, "_sidecar_container", None)
        probe_script = (
            "import sys, urllib.request; "
            f"r = urllib.request.urlopen({health_url!r}, timeout=3); "
            "sys.exit(0 if 200 <= r.status < 400 else 1)"
        )
        start_time = time.time()
        last_error = None

        while time.time() - start_time < timeout:
            if container is not None and hasattr(container, "exec_run"):
                try:
                    res = container.exec_run(["python", "-c", probe_script])
                    if res.exit_code == 0:
                        return
                    output = res.output.decode("utf-8", errors="replace") if isinstance(res.output, bytes) else str(res.output)
                    last_error = f"exec_run exit {res.exit_code}: {output.strip()}"
                except Exception as exc:
                    last_error = str(exc)
            else:
                import requests

                try:
                    response = requests.get(health_url, timeout=5)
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
        auth_session = execution_spec.get("auth_session") or {}
        reference_value = auth_session.get("credential_reference") or execution_spec.get(
            "credential_reference"
        )
        if not reference_value:
            return None, None
        if reference_value.startswith("os-keyring:"):
            reference_type = CredentialReferenceType.OS_KEYRING
        elif reference_value.startswith("env:"):
            reference_type = CredentialReferenceType.ENV_VAR
        else:
            return None, "Configured API credential reference is unsupported; check blocked."

        reference = CredentialReference(
            reference_id="cred_" + hashlib.sha256(reference_value.encode("utf-8")).hexdigest()[:16],
            reference_type=reference_type,
            reference_value=reference_value,
            purpose=CredentialPurpose.API_AUTH,
            allowed_targets=list(
                execution_spec.get("network_policy", {}).get("allowed_targets", [])
            ),
        )
        injections = self.credential_manager.inject_credentials_for_check(
            check_id=check_id,
            run_id=run_id,
            references=[reference],
            worker_id=worker_id,
            target=execution_spec.get("target_url"),
        )
        if not injections:
            return None, (
                "Configured API credential is unavailable or not authorized for this target; "
                "check blocked before worker execution."
            )
        return injections[0].secret_value, None

    def _resolve_storage_state_material(
        self, *, run_id: str, check_id: str, worker_id: str, execution_spec: dict[str, Any]
    ) -> tuple[Any, str | None]:
        """Bootstrap ephemeral Playwright storageState material (ASTA-214)."""
        auth_session = execution_spec.get("auth_session") or {}
        if auth_session.get("mode") != "storage_state":
            return None, None
        reference_value = auth_session.get("storage_state_ref") or auth_session.get(
            "credential_reference"
        )
        if not reference_value:
            return None, "storage_state auth mode requires a credential reference; check blocked."
        if not str(reference_value).startswith(("env:", "os-keyring:")):
            return None, "storage_state credential reference is unsupported; check blocked."
        material = self.credential_manager.bootstrap_storage_state(
            check_id=check_id,
            run_id=run_id,
            worker_id=worker_id,
            reference_value=str(reference_value),
            target=execution_spec.get("target_url") or execution_spec.get("target"),
        )
        if material is None:
            return None, (
                "Playwright storageState credential is unavailable or not authorized "
                "for this target; check blocked before worker execution."
            )
        return material, None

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
        attempt_id = f"att_{uuid.uuid4().hex[:14]}"
        self.state_machine.engine.create_attempt(attempt_id, check_id, attempt_num, worker_id)
        evidence = json.dumps(
            {"status": "Blocked", "reason": reason, "worker_started": False},
            sort_keys=True,
        ).encode("utf-8")
        artifact = self.persistence.artifact_manager.store_artifact(
            attempt_id, "credential_blocked", evidence, redaction_state="checked_clean"
        )
        self.audit.artifact_created(
            artifact["artifact_id"],
            attempt_id,
            "credential_blocked",
            artifact["content_hash"],
            artifact["size_bytes"],
        )
        self.audit.logger.log_event(
            event_type=AuditEventType.ATTEMPT_COMPLETED,
            severity=AuditSeverity.WARNING,
            actor_type=AuditActorType.SYSTEM,
            actor_id=worker_id,
            actor_source="credential_manager",
            entity_type="attempt",
            entity_id=attempt_id,
            action="blocked_before_worker_start",
            reason=reason,
            outcome="blocked",
            metadata={"run_id": run_id, "check_id": check_id},
        )
        evaluation = self.evaluator.evaluate_attempt(
            adapter_output=None,
            expectation_source=execution_spec.get("expectation_source"),
            blocked_reason=reason,
            evidence_persisted=True,
            evidence_integrity_ok=self.persistence.artifact_manager.verify_artifact_integrity(
                artifact["artifact_id"]
            ),
        )
        self.state_machine.engine.complete_attempt(
            attempt_id=attempt_id,
            state=AttemptStatus.BLOCKED.value,
            exit_code=2,
            stdout="",
            stderr=reason,
            duration_seconds=0,
            evidence_hash=artifact["content_hash"],
            error_message=reason,
        )
        return evaluation, {
            "attempt_id": attempt_id,
            "attempt_number": attempt_num,
            "status": AttemptStatus.BLOCKED.value,
            "reason": reason,
            "exit_code": 2,
            "duration_seconds": 0,
            "cancelled": False,
            "timed_out": False,
            "worker_started": False,
            "artifacts": {"credential_blocked": artifact},
        }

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
    ) -> RunExecutionSummary:
        started_at = utc_now_iso()
        sm_checks = [
            {
                "check_id": f"chk_{hashlib.sha256(f'{run_id}:{c.capability_id}'.encode()).hexdigest()[:12]}",
                "check_key": c.key,
                "capability_id": c.capability_id,
            }
            for c in checks
        ]
        self.state_machine.start_run(
            run_id=run_id,
            project_id=project.id,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            scope_types=selected_types,
            risk_approval=project.scope.risk_approval,
            checks=sm_checks,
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
        )
        write_run_json_summary(self.workspace_path, project, summary.to_dict())
        return summary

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
    ) -> RunExecutionSummary:
        """Validate approvals & isolation gate, execute approved checks in Docker, evaluate, and persist."""
        from asta.capability import CapabilityRegistry

        plan = project.get_current_plan(self.workspace_path)
        if plan is None:
            raise PreflightError(
                "No saved plan found. Run 'asta plan <path> --types unit,integration' before running."
            )

        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), self.workspace_path)
        binding = workflow.binding_manager.get_latest_binding(project.name)
        included_checks = validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=selected_types,
            adapter_registry=self.adapter_registry,
        )
        assert binding is not None

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        worker_id = f"worker_{uuid.uuid4().hex[:10]}"
        source_path = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(source_path)

        # Initialize sidecar tracking variables
        self._sidecar_config = None
        self._sidecar_container = None
        self._sidecar_network = None
        self._sidecar_health_url = None
        self._sidecar_started = False
        self._service_sidecar_manager = None

        requested_services: list[str] = []
        for check in included_checks:
            spec = check.execution_spec or {}
            sidecar_block = spec.get("sidecar") or spec.get("api_execution", {}).get("sidecar") or {}
            if sidecar_block.get("enabled") and self._sidecar_config is None:
                self._sidecar_config = sidecar_block
            for svc in spec.get("service_sidecars") or []:
                svc_name = str(svc).strip().lower()
                if svc_name and svc_name not in requested_services:
                    requested_services.append(svc_name)
        if "kafka" in requested_services and "zookeeper" not in requested_services:
            requested_services.insert(0, "zookeeper")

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
            )
            raise BlockedExecutionError(worker_reason, run_id=summary.run_id, exit_code=2)

        # Phase 1: Prepare environment caches (read-write install -> read-only execution)
        if progress_cb:
            progress_cb("Preparing test environments (installing dependencies)...")

        prepared_caches = self._prepare_environments(
            project, included_checks, source_path, progress_cb
        )

        # Phase 1.5: Start app sidecar and infrastructure service sidecars if configured
        service_connection_env: dict[str, str] = {}
        try:
            if self._sidecar_config:
                if progress_cb:
                    progress_cb(
                        f"Starting sidecar: {self._sidecar_config.get('start_cmd', 'unknown')}..."
                    )
                self._sidecar_container, self._sidecar_network, self._sidecar_health_url = (
                    self._start_sidecar(
                        run_id=run_id,
                        worker_id=worker_id,
                        source_path=source_path,
                        sidecar_config=self._sidecar_config,
                        progress_cb=progress_cb,
                    )
                )
                self._sidecar_started = True
                if progress_cb:
                    progress_cb(
                        f"Waiting for sidecar health check at {self._sidecar_health_url}..."
                    )
                self._wait_for_sidecar_health(self._sidecar_health_url, timeout=60)

            if requested_services:
                from asta.worker.sidecars import SidecarManager

                svc_mgr = SidecarManager(network_name=self._sidecar_network, run_id=run_id)
                if not self._sidecar_network:
                    self._sidecar_network = svc_mgr.create_network(
                        f"asta-sidecar-{run_id}", internal=True
                    )
                else:
                    try:
                        svc_mgr._network = svc_mgr._client.networks.get(self._sidecar_network)
                    except Exception:
                        pass
                self._service_sidecar_manager = svc_mgr
                for svc_name in requested_services:
                    if progress_cb:
                        progress_cb(f"Starting service sidecar '{svc_name}'...")
                    svc_mgr.start_sidecar(svc_name)
                    if not svc_mgr.wait_for_healthy(svc_name, timeout=60):
                        raise RuntimeError(
                            f"Service sidecar '{svc_name}' failed to become healthy within 60s"
                        )
                    svc_mgr.run_init_script(svc_name)
                service_connection_env = svc_mgr.build_connection_env()
        except Exception:
            if self._service_sidecar_manager is not None:
                self._service_sidecar_manager.cleanup_all()
                self._service_sidecar_manager = None
            if self._sidecar_started:
                self._cleanup_sidecar(self._sidecar_container, self._sidecar_network)
                self._sidecar_started = False
            raise

        started_at = utc_now_iso()
        sm_checks = [
            {
                "check_id": f"chk_{hashlib.sha256(f'{run_id}:{c.capability_id}'.encode()).hexdigest()[:12]}",
                "check_key": c.key,
                "capability_id": c.capability_id,
            }
            for c in included_checks
        ]
        if not self.state_machine.start_run(
            run_id=run_id,
            project_id=project.id,
            plan_revision=plan.plan_revision,
            content_hash=plan.content_hash,
            scope_types=selected_types,
            risk_approval=project.scope.risk_approval,
            checks=sm_checks,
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

        check_evaluations: list[CheckEvaluation] = []
        check_details: list[dict[str, Any]] = []
        cleanup_reports: list[dict[str, Any]] = []
        run_canaries: list[str] = []
        cancelled = False

        def _is_cancel_requested() -> bool:
            state = self.state_machine.get_run_status(run_id)
            return bool(state and state.get("state") == RunState.CANCELLED.value)

        for idx, plan_check in enumerate(included_checks):
            check_id = sm_checks[idx]["check_id"]
            if _is_cancel_requested() or cancelled:
                cancelled = True
                self.state_machine.engine.transition_check(
                    check_id,
                    CheckState.SKIPPED,
                    actor=worker_id,
                    reason="Run cancelled before check started",
                )
                ev = self.evaluator.evaluate_attempt(
                    adapter_output=None,
                    expectation_source=plan_check.execution_spec.get("expectation_source"),
                    cancelled_before_start=True,
                )
                chk_eval = self.evaluator.evaluate_check_attempts(
                    check_id=check_id,
                    check_key=plan_check.key,
                    capability_id=plan_check.capability_id,
                    attempts=[ev],
                )
                check_evaluations.append(chk_eval)
                check_details.append(
                    {
                        "check_id": check_id,
                        "check_key": plan_check.key,
                        "capability_id": plan_check.capability_id,
                        "test_type": plan_check.test_type,
                        "domain": plan_check.domain,
                        "target": (plan_check.execution_spec or {}).get("target")
                        or plan_check.target,
                        "tool_versions": (plan_check.execution_spec or {}).get("tool_versions")
                        or plan_check.tool_versions,
                        "expectation_source": (plan_check.execution_spec or {}).get(
                            "expectation_source", "not recorded"
                        ),
                        "status": chk_eval.status.value,
                        "reason": chk_eval.reason,
                        "attempts": [],
                    }
                )
                continue

            self.state_machine.engine.transition_check(
                check_id,
                CheckState.RUNNING,
                actor=worker_id,
                reason=f"Starting isolated {plan_check.adapter_id} check",
            )
            self.audit.check_started(run_id, check_id, worker_id, plan_check.capability_id)

            attempt_evals: list[AttemptEvaluation] = []
            attempt_records: list[dict[str, Any]] = []
            max_attempts = 1 + self.retry_policy.max_retries

            for attempt_num in range(1, max_attempts + 1):
                if progress_cb:
                    progress_cb(
                        f"Running {plan_check.capability_id} (attempt {attempt_num}/{max_attempts})..."
                    )
                credential = None
                auth_material = None
                try:
                    credential_reason = None
                    if plan_check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}:
                        credential, credential_reason = self._resolve_api_credential(
                            run_id=run_id,
                            check_id=check_id,
                            worker_id=worker_id,
                            execution_spec=plan_check.execution_spec or {},
                        )
                        if credential:
                            run_canaries.append(credential)
                    if not credential_reason:
                        auth_material, ss_reason = self._resolve_storage_state_material(
                            run_id=run_id,
                            check_id=check_id,
                            worker_id=worker_id,
                            execution_spec=plan_check.execution_spec or {},
                        )
                        if ss_reason:
                            credential_reason = ss_reason
                        elif auth_material is not None:
                            # Every cookie/localStorage value becomes a canary
                            # so runner/reporting redaction catches real leaks.
                            run_canaries.extend(auth_material.canaries)
                    if credential_reason:
                        attempt_eval, attempt_rec = self._record_blocked_credential_attempt(
                            run_id=run_id,
                            worker_id=worker_id,
                            check_id=check_id,
                            attempt_num=attempt_num,
                            execution_spec=plan_check.execution_spec or {},
                            reason=credential_reason,
                        )
                        c_report = {}
                    else:
                        cache_entry = prepared_caches.get(plan_check.adapter_id)
                        check_uses_sidecars = bool(
                            (plan_check.execution_spec or {}).get("sidecar", {}).get("enabled")
                            or (plan_check.execution_spec or {}).get("service_sidecars")
                        )
                        attempt_eval, attempt_rec, c_report = self._execute_single_attempt(
                            run_id=run_id,
                            worker_id=worker_id,
                            check_id=check_id,
                            attempt_num=attempt_num,
                            plan_check=plan_check,
                            source_path=source_path,
                            image_prov=image_prov,
                            explicit_timeout_assertion=explicit_timeout_assertion,
                            cancel_check=_is_cancel_requested,
                            credential=credential,
                            auth_material=auth_material,
                            timeout_override=timeout_override,
                            keep_artifacts_on_fail=keep_artifacts_on_fail,
                            env_cache_dir=cache_entry[0] if cache_entry else None,
                            env_cache_vars=cache_entry[1] if cache_entry else None,
                            service_env=service_connection_env if check_uses_sidecars else None,
                            shared_network_name=(
                                self._sidecar_network if check_uses_sidecars else None
                            ),
                        )
                finally:
                    self.credential_manager.cleanup_injections(run_id=run_id, check_id=check_id)
                    credential = None
                    if auth_material is not None:
                        auth_material.wipe()
                        auth_material = None
                    if self._service_sidecar_manager is not None:
                        for svc_name in (plan_check.execution_spec or {}).get("service_sidecars") or []:
                            self._service_sidecar_manager.reset_sidecar(svc_name)
                cleanup_reports.append(c_report)
                attempt_evals.append(attempt_eval)
                attempt_records.append(attempt_rec)

                if attempt_rec.get("cancelled"):
                    cancelled = True
                    break
                if attempt_eval.status != AttemptStatus.FAILED:
                    break

            chk_eval = self.evaluator.evaluate_check_attempts(
                check_id=check_id,
                check_key=plan_check.key,
                capability_id=plan_check.capability_id,
                attempts=attempt_evals,
            )
            check_evaluations.append(chk_eval)
            check_details.append(
                {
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
            )

            # fail_fast: stop on first failure
            if fail_fast and chk_eval.status in (AttemptStatus.FAILED, AttemptStatus.ERROR):
                if progress_cb:
                    progress_cb(f"fail_fast triggered: stopping after {plan_check.capability_id} ({chk_eval.status.value})")
                # Skip remaining checks
                for remaining_idx in range(idx + 1, len(included_checks)):
                    remaining_check = included_checks[remaining_idx]
                    remaining_check_id = sm_checks[remaining_idx]["check_id"]
                    self.state_machine.engine.transition_check(
                        remaining_check_id,
                        CheckState.SKIPPED,
                        actor=worker_id,
                        reason="Skipped due to fail_fast",
                    )
                    ev = self.evaluator.evaluate_attempt(
                        adapter_output=None,
                        expectation_source=remaining_check.execution_spec.get("expectation_source"),
                        cancelled_before_start=True,
                    )
                    chk_eval = self.evaluator.evaluate_check_attempts(
                        check_id=remaining_check_id,
                        check_key=remaining_check.key,
                        capability_id=remaining_check.capability_id,
                        attempts=[ev],
                    )
                    check_evaluations.append(chk_eval)
                    check_details.append(
                        {
                            "check_id": remaining_check_id,
                            "check_key": remaining_check.key,
                            "capability_id": remaining_check.capability_id,
                            "test_type": remaining_check.test_type,
                            "domain": remaining_check.domain,
                            "target": (remaining_check.execution_spec or {}).get("target")
                            or remaining_check.target,
                            "tool_versions": (remaining_check.execution_spec or {}).get("tool_versions")
                            or remaining_check.tool_versions,
                            "expectation_source": (remaining_check.execution_spec or {}).get(
                                "expectation_source", "not recorded"
                            ),
                            "status": chk_eval.status.value,
                            "reason": chk_eval.reason,
                            "attempts": [],
                        }
                    )
                break

            if cancelled:
                if (
                    self.state_machine.engine.get_check_state(check_id)["state"]
                    == CheckState.RUNNING.value
                ):
                    self.state_machine.engine.transition_check(
                        check_id,
                        CheckState.CANCELLED,
                        actor=worker_id,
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
                    check_id, target_check_state, actor=worker_id, reason=chk_eval.reason
                )
                self.audit.check_completed(
                    run_id,
                    check_id,
                    target_check_state.value,
                    worker_id,
                    int(sum(a.get("duration_seconds", 0) for a in attempt_records)),
                )

        source_hash_after = compute_source_tree_hash(source_path)
        source_unchanged = source_hash_before == source_hash_after
        if not source_unchanged:
            raise SecurityIntegrityError(
                f"Target source hash changed during execution! before={source_hash_before} after={source_hash_after}"
            )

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
            cancelled=bool(cancelled or _is_cancel_requested()),
            run_canaries=run_canaries,
            progress_cb=progress_cb,
        )

    def _analyze_pytest_assertions(
        self,
        *,
        source_path: Path,
        check_details: list[dict[str, Any]],
    ) -> AssertionAnalysisResult | None:
        """Analyze executed pytest cases statically to detect assertion-free tests."""
        pytest_cases: list[dict[str, Any]] = []
        for detail in check_details:
            for attempt in reversed(detail.get("attempts") or []):
                output = attempt.get("adapter_output")
                if isinstance(output, dict) and output.get("adapter_id") == "pytest_adapter":
                    cases = output.get("cases") or []
                    if cases:
                        pytest_cases.extend(cases)
                    break
        if not pytest_cases:
            return None
        return analyze_executed_pytest_assertions(source_path, pytest_cases)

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
    ) -> RunExecutionSummary:
        """Evaluate check outputs, generate reports atomically, and handle Partial recovery."""
        assertion_analysis = self._analyze_pytest_assertions(
            source_path=source_path, check_details=check_details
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
        _prov = plan.provenance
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
        run_eval: RunEvaluation = self.evaluator.evaluate_run(
            check_evaluations,
            tested_scope=selected_types,
            assertion_analysis=assertion_analysis,
            coverage=run_coverage,
            quality_gates=gates_config or None,
        )
        cleanup_summary = {
            "cleanup_ok": all(r.get("cleanup_ok", False) for r in cleanup_reports),
            "attempts": cleanup_reports,
        }
        excluded_checks = sorted(
            {
                *[c.capability_id for c in plan.get_excluded_checks()],
                *(getattr(binding, "excluded_checks", None) or []),
            }
        )
        source_unchanged = source_hash_before == source_hash_after

        if cancelled:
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
            )
            self.state_machine.snapshot(run_id)
            write_run_json_summary(self.workspace_path, project, summary.to_dict())
            if run_canaries is not None:
                run_canaries.clear()
            return summary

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
        )
        if run_eval.coverage is not None:
            try:
                self.persistence.store_coverage_metrics(run_id, summary.coverage or {})
            except Exception:
                pass  # metrics table is supplementary; run summary remains authoritative

        canary_tuple = tuple(c for c in (run_canaries or []) if c)
        try:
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
                write_run_json_summary(self.workspace_path, project, summary.to_dict())
            except Exception:
                pass
        finally:
            if self._service_sidecar_manager is not None:
                if progress_cb:
                    progress_cb("Cleaning up service sidecars...")
                self._service_sidecar_manager.cleanup_all()
                self._service_sidecar_manager = None
            # Cleanup sidecar if it was started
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
    ) -> RunExecutionSummary:
        """Revalidate approvals and rerun a paused or completed project without overwriting prior history.

        If flake_check=True, only rerun checks that were marked as Flaky in the prior run.
        """
        from asta.capability import CapabilityRegistry

        plan = project.get_current_plan(self.workspace_path)
        if plan is None:
            raise PreflightError(
                "No saved plan found. Run 'asta plan <path> --types unit,integration' before rerunning."
            )

        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), self.workspace_path)
        binding = workflow.binding_manager.get_latest_binding(project.name)
        included_checks = validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=selected_types,
            adapter_registry=self.adapter_registry,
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
        )
        # Annotate link to prior run in persisted JSON without altering prior run files.
        summary_dict = summary.to_dict()
        summary_dict["prior_run_id"] = prior_run_id
        summary_dict["flake_check"] = flake_check
        try:
            write_run_json_summary(self.workspace_path, project, summary_dict)
        except Exception:
            pass
        return summary

    def _filter_flaky_checks(self, prior_run_id: str, included_checks: list[PlanCheck]) -> list[PlanCheck]:
        """Filter checks to only those that were Flaky in the prior run."""
        prior_checks = self.state_machine.engine.get_checks_for_run(prior_run_id)
        flaky_check_keys = set()

        for check in prior_checks:
            if check.get("state") == "Flaky" or check.get("status") == "Flaky":
                flaky_check_keys.add(check.get("check_key"))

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
    ) -> RunExecutionSummary:
        source_path = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(source_path)

        prereq_blocker = self._check_target_prerequisites(project, included_checks)
        if prereq_blocker:
            raise BlockedExecutionError(prereq_blocker, run_id=run_id, exit_code=2)
        worker_ok, worker_reason, image_prov = self._check_docker_worker_ready(run_id)
        if not worker_ok:
            raise BlockedExecutionError(worker_reason, run_id=run_id, exit_code=2)

        worker_id = f"worker_{uuid.uuid4().hex[:10]}"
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

        check_by_cap = {c.capability_id: c for c in included_checks}
        db_checks = self.state_machine.engine.get_checks_for_run(run_id)
        check_evaluations: list[CheckEvaluation] = []
        check_details: list[dict[str, Any]] = []
        cleanup_reports: list[dict[str, Any]] = []

        def _is_cancel_requested() -> bool:
            st = self.state_machine.get_run_status(run_id)
            return bool(st and st.get("state") == RunState.CANCELLED.value)

        for db_chk in db_checks:
            cid = db_chk["check_id"]
            cap_id = db_chk["capability_id"]
            plan_check = check_by_cap.get(cap_id)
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
                if db_chk["state"] == CheckState.PENDING.value:
                    self.state_machine.engine.transition_check(
                        cid, CheckState.QUEUED, actor=worker_id
                    )
                self.state_machine.engine.transition_check(
                    cid, CheckState.RUNNING, actor=worker_id, reason="Resuming check"
                )
                next_num = (
                    int(pending_att["attempt_number"])
                    if pending_att is not None
                    else len(completed_prior) + 1
                )
                if progress_cb:
                    progress_cb(f"Rerunning {cap_id} (attempt {next_num})...")
                ev, rec, c_rep = self._execute_single_attempt(
                    run_id=run_id,
                    worker_id=worker_id,
                    check_id=cid,
                    attempt_num=next_num,
                    plan_check=plan_check,
                    source_path=source_path,
                    image_prov=image_prov,
                    explicit_timeout_assertion=False,
                    cancel_check=_is_cancel_requested,
                    reuse_attempt_id=pending_att["attempt_id"] if pending_att else None,
                )
                cleanup_reports.append(c_rep)
                prior_evals.append(ev)
                attempt_records.append(rec)
                chk_eval = self.evaluator.evaluate_check_attempts(
                    check_id=cid,
                    check_key=plan_check.key,
                    capability_id=cap_id,
                    attempts=prior_evals,
                )
                target_state = (
                    CheckState.FAILED
                    if chk_eval.status in (AttemptStatus.FAILED, AttemptStatus.ERROR)
                    else CheckState.COMPLETED
                )
                self.state_machine.engine.transition_check(
                    cid, target_state, actor=worker_id, reason=chk_eval.reason
                )
            else:
                chk_eval = self.evaluator.evaluate_check_attempts(
                    check_id=cid,
                    check_key=plan_check.key,
                    capability_id=cap_id,
                    attempts=prior_evals,
                )

            check_evaluations.append(chk_eval)
            check_details.append(
                {
                    "check_id": cid,
                    "check_key": plan_check.key,
                    "capability_id": cap_id,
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
            )

        source_hash_after = compute_source_tree_hash(source_path)
        if source_hash_before != source_hash_after:
            raise SecurityIntegrityError("Target source hash changed during resumed execution")

        run_row = self.state_machine.get_run_status(run_id)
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
            cancelled=False,
        )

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
    ) -> Any:
        """Dispatch raw execution evidence to the approved non-API language adapter."""
        adapter_id = plan_check.adapter_id
        spec = plan_check.execution_spec or {}
        if adapter_id == "jest_adapter":
            from asta.adapters.jest_adapter import JestAdapter

            return JestAdapter().parse_output(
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
                runner=spec.get("runner"),
            )
        if adapter_id == "go_test_adapter":
            from asta.adapters.go_test_adapter import GoTestAdapter

            return GoTestAdapter().parse_output(
                exit_code=exit_code,
                duration_seconds=duration_seconds,
                stdout=stdout,
                stderr=stderr,
                output_json_bytes=stdout.encode("utf-8") if stdout.strip() else None,
                timed_out=timed_out,
                killed=killed,
                cancelled=cancelled,
                worker_meta_bytes=worker_meta_bytes,
                artifact_refs=artifact_refs,
            )
        if adapter_id == "junit_adapter":
            from asta.adapters.junit_adapter import JUnitAdapter

            return JUnitAdapter().parse_output(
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
            )
        if adapter_id == "dotnet_test_adapter":
            from asta.adapters.dotnet_test_adapter import DotNetTestAdapter

            return DotNetTestAdapter().parse_output(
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
            )
        if adapter_id == "playwright_adapter":
            from asta.adapters.playwright_adapter import PlaywrightAdapter

            return PlaywrightAdapter().parse_output(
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
                axe_required=plan_check.capability_id == "playwright_accessibility",
            )
        if adapter_id == "security_adapter":
            from asta.adapters.security_adapter import SecurityAdapter

            return SecurityAdapter().parse_output(
                tool=str(spec.get("tool") or ""),
                exit_code=exit_code,
                duration_seconds=duration_seconds,
                stdout=stdout,
                stderr=stderr,
                scan_json_bytes=scan_json_bytes,
                timed_out=timed_out,
                killed=killed,
                cancelled=cancelled,
                worker_meta_bytes=worker_meta_bytes,
                artifact_refs=artifact_refs,
                fail_on_severity=str(spec.get("fail_on_severity") or "high"),
            )
        return self.pytest_adapter.parse_output(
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
        )

    def _start_playwright_egress_proxy(
        self,
        *,
        run_id: str,
        attempt_id: str,
        network_cfg: dict[str, Any],
    ) -> tuple[Any, str, Any, Any, str]:
        """Start an allowlisted HTTP/CONNECT proxy bridging an internal browser network."""
        proxy_sandbox = self._create_sandbox(run_id=run_id, image=self.worker_image)
        client = proxy_sandbox._client
        internal_net_name = f"asta-pw-{attempt_id}"
        egress_net_name = f"asta-pw-egress-{attempt_id}"
        internal_net = None
        egress_net = None
        proxy_container = None
        try:
            internal_net = client.networks.create(
                name=internal_net_name,
                driver="bridge",
                internal=True,
                enable_ipv6=False,
                attachable=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "playwright-net"},
            )
            egress_net = client.networks.create(
                name=egress_net_name,
                driver="bridge",
                internal=False,
                enable_ipv6=False,
                attachable=False,
                labels={"asta.managed": "true", "asta.run_id": run_id, "asta.type": "playwright-egress"},
            )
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
                network_policy=NetworkPolicy(enabled=True),
                mounts=[],
                timeout_seconds=300,
            )
            proxy_sandbox._network_name = egress_net_name
            proxy_sandbox._docker_mounts = proxy_sandbox._prepare_mounts([])
            assert proxy_sandbox.scratch_dir is not None
            (proxy_sandbox.scratch_dir / "proxy_policy.json").write_text(
                json.dumps(
                    {
                        "allowed_targets": list(network_cfg.get("allowed_targets") or []),
                        "allow_private_targets": bool(network_cfg.get("allow_private_targets", False)),
                        "allow_loopback_targets": bool(network_cfg.get("allow_loopback_targets", False)),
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
            proxy_container = client.containers.get(created["Id"])
            internal_net.connect(proxy_container, aliases=["egress-proxy"])
            proxy_container.start()
            return proxy_container, internal_net_name, internal_net, egress_net, "http://egress-proxy:8888", proxy_sandbox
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
        credential: str | None = None,
        auth_material: Any = None,
        reuse_attempt_id: str | None = None,
        timeout_override: int | None = None,
        keep_artifacts_on_fail: bool = False,
        env_cache_dir: Path | None = None,
        env_cache_vars: dict[str, str] | None = None,
        service_env: dict[str, str] | None = None,
        shared_network_name: str | None = None,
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
        is_api_check = plan_check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}
        is_playwright = plan_check.adapter_id == "playwright_adapter"
        network_cfg = spec.get("network_policy", {})

        mounts = [MountSpec(source=str(source_path), target="/workspace/source", read_only=True)]
        if env_cache_dir is not None and env_cache_dir.exists():
            mounts.append(
                MountSpec(source=str(env_cache_dir), target="/workspace/env_cache", read_only=True)
            )

        req_env: dict[str, str] = {}
        if credential:
            req_env["ASTA_API_CREDENTIAL"] = credential
        if env_cache_vars:
            req_env.update(env_cache_vars)
        if service_env:
            req_env.update(service_env)
        if is_playwright:
            req_env["PLAYWRIGHT_JUNIT_OUTPUT_NAME"] = "/workspace/outputs/junit.xml"
        if plan_check.adapter_id == "pytest_adapter":
            # coverage.py erases/writes its data file in CWD; /workspace/source
            # is read-only, so keep the data file in the outputs scratch.
            req_env["COVERAGE_FILE"] = "/workspace/outputs/.coverage"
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

        workdir = str(spec.get("workdir") or "/workspace/source")
        if not workdir.startswith("/workspace/source") or ".." in Path(workdir).parts:
            workdir = "/workspace/source"

        req = ExecutionRequest(
            command=list(spec["command_argv"]),
            workdir=workdir,
            env=req_env,
            resource_limits=limits,
            network_policy=(
                NetworkPolicy(
                    enabled=True,
                    allowed_hosts=list(network_cfg.get("allowed_hosts", [])),
                    allow_dns=True,
                    scoped_api_egress=True,
                )
                if (is_api_check or is_playwright)
                else NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False)
            ),
            mounts=mounts,
            timeout_seconds=effective_timeout,
            output_format="json" if is_api_check else None,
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
                    run_id=run_id, attempt_id=attempt_id, network_cfg=network_cfg
                )
                effective_shared_net = proxy_state[1]
                proxy_url = proxy_state[4]
                req_env["HTTP_PROXY"] = proxy_url
                req_env["HTTPS_PROXY"] = proxy_url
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
        worker_meta_bytes: bytes | None = None
        coverage_bytes: bytes | None = None
        measured_coverage: CoverageReport | None = None
        pw_media: list[tuple[str, str, bytes]] = []
        axe_bytes: bytes | None = None
        scan_bytes: bytes | None = None
        storage_state_scratch: Path | None = None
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
                api_input = scratch_dir / "api_input.json"
                api_input.write_text(
                    json.dumps({"spec": spec}, sort_keys=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                try:
                    os.chmod(api_input, 0o600)
                except OSError:
                    pass
            exec_result = sandbox.execute(req)
            if storage_state_scratch is not None:
                # Session material dies with the attempt: unlink before any
                # preserve/collect path can see it.
                try:
                    storage_state_scratch.unlink(missing_ok=True)
                except OSError:
                    pass
            if not is_api_check and plan_check.adapter_id not in {
                "go_test_adapter",
                "security_adapter",
            }:
                try:
                    if plan_check.adapter_id == "dotnet_test_adapter":
                        trx_name = next(
                            (a for a in (exec_result.artifacts or []) if a.endswith(".trx")),
                            "test_results.trx",
                        )
                        junit_bytes = sandbox.read_output_file(trx_name, max_bytes=10 * 1024 * 1024)
                    else:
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
            # Playwright media evidence (ASTA-211): collect failure media from
            # the outputs scratch before cleanup deletes it. Binary media is
            # stored byte-for-byte (text redaction would corrupt it); axe JSON
            # is redacted structurally at storage time below.
            if plan_check.adapter_id == "playwright_adapter" and exec_result is not None:
                media_caps = {
                    "screenshot": 10 * 1024 * 1024,
                    "trace": 25 * 1024 * 1024,
                    "video": 25 * 1024 * 1024,
                    "axe_results": 5 * 1024 * 1024,
                }
                for rel in sorted(exec_result.artifacts or []):
                    if not rel.startswith("pw_artifacts/"):
                        continue
                    if rel.endswith("storageState.json"):
                        continue  # ephemeral auth material is never evidence (ASTA-214)
                    lower = rel.lower()
                    if lower.endswith(".png"):
                        kind = "screenshot"
                    elif lower.endswith(".zip"):
                        kind = "trace"
                    elif lower.endswith(".webm"):
                        kind = "video"
                    elif "axe" in lower and lower.endswith(".json"):
                        kind = "axe_results"
                    else:
                        continue
                    try:
                        media_bytes = sandbox.read_output_file(rel, max_bytes=media_caps[kind])
                    except ValueError:
                        continue
                    pw_media.append((rel, kind, media_bytes))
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
        except Exception as exc:
            sandbox_error = str(exc)
        finally:
            if storage_state_scratch is not None:
                try:
                    storage_state_scratch.unlink(missing_ok=True)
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
                for fn in (
                    lambda: proxy_container.kill(signal="SIGTERM"),
                    lambda: proxy_container.remove(v=True, force=True),
                    lambda: internal_net.remove(),
                    lambda: egress_net.remove(),
                    proxy_sandbox.cleanup,
                ):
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
            for _rel, kind, media_bytes in pw_media:
                if kind != "axe_results" and _contains_any_canary(media_bytes, secret_canaries):
                    # Quarantine (C2): authenticated traces/screenshots can embed
                    # session secrets; binary evidence containing a known
                    # canary is never persisted byte-for-byte.
                    logger.warning(
                        "Quarantined %s media containing session material for attempt %s",
                        kind,
                        attempt_id,
                    )
                    continue
                content = media_bytes
                if kind == "axe_results":
                    axe_text = media_bytes.decode("utf-8", errors="replace")
                    redacted_axe, _ = SecretRedactor.redact_json_text(
                        axe_text, extra_canaries=secret_canaries
                    )
                    content = redacted_axe.encode("utf-8")
                    axe_contents.append(content)
                media_counters[kind] = media_counters.get(kind, 0) + 1
                suffix = media_counters[kind]
                ref_key = kind if suffix == 1 else f"{kind}_{suffix}"
                media_art = self.persistence.artifact_manager.store_artifact(
                    attempt_id, kind, content, redaction_state="checked_clean"
                )
                artifact_refs[ref_key] = media_art
                self.audit.artifact_created(
                    media_art["artifact_id"],
                    attempt_id,
                    kind,
                    media_art["content_hash"],
                    media_art["size_bytes"],
                )
            if axe_contents:
                axe_bytes = _merge_axe_reports(axe_contents)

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
                )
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
        serialized = record.get("adapter_output") or {}
        if isinstance(serialized, dict) and serialized.get("findings"):
            record["security_findings"] = serialized["findings"]
        return attempt_eval, record, cleanup_report

    def _parse_api_adapter_output(
        self,
        *,
        plan_check: PlanCheck,
        exit_code: int,
        stdout: str,
        duration_seconds: float,
        timed_out: bool,
        killed: bool,
        cancelled: bool,
        artifact_refs: dict[str, Any],
    ) -> dict[str, Any]:
        """Parse and validate the fixed API worker's JSON result contract."""
        adapter_id = plan_check.adapter_id
        if cancelled:
            raw_outcome = "cancelled"
            reason = "API worker cancelled"
        elif timed_out:
            raw_outcome = "timed_out"
            reason = "API worker exceeded its configured execution timeout"
        elif killed:
            raw_outcome = "resource_killed"
            reason = "API worker was killed by a resource limit"
        else:
            try:
                payload = json.loads(stdout)
                manifest = self.adapter_registry.get(adapter_id)
                if manifest is None:
                    raise ValueError(f"Adapter '{adapter_id}' is not registered")
                if not isinstance(payload, dict) or payload.get("adapter_id") != adapter_id:
                    raise ValueError(
                        "API worker output adapter identity does not match the approved plan"
                    )
                if payload.get("exit_code") != exit_code:
                    raise ValueError(
                        "API worker output exit code does not match the container exit code"
                    )
                jsonschema.validate(payload, manifest.output_schema)
                payload = dict(payload)
                payload["artifact_refs"] = artifact_refs
                return payload
            except Exception as exc:
                raw_outcome = "malformed_output"
                reason = f"Invalid API adapter output: {type(exc).__name__}: {exc}"

        manifest = self.adapter_registry.get(adapter_id)
        tool_version = manifest.tool_version if manifest is not None else "unknown"
        tool_name = manifest.tool_name if manifest is not None else adapter_id
        return {
            "adapter_id": adapter_id,
            "adapter_version": "1.0.0",
            "tool_name": tool_name,
            "tool_version": tool_version,
            "exit_code": exit_code,
            "duration_seconds": max(float(duration_seconds), 0.0),
            "raw_outcome": raw_outcome,
            "tests_total": 0,
            "tests_executed": 0,
            "passed_count": 0,
            "failed_count": 0,
            "error_count": 1,
            "skipped_count": 0,
            "junit_valid": False,
            "failure_reason": reason,
            "cases": [],
            "artifact_refs": artifact_refs,
        }


class SecurityIntegrityError(RuntimeError):
    """Raised when source tree mutates unexpectedly during an isolated run."""
