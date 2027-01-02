"""Preflight, approval-binding, and adapter-image validation helpers for WorkerRunner.

This module must never import or invoke any AI/LLM module.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from asta.adapters.manifest import AdapterRegistry, validate_command_args
from asta.draft_manifest import load_and_verify_draft_dir
from asta.language_boundary import LanguageBoundaryEngine
from asta.models import Project, resolve_workspace_path
from asta.planner import Plan, PlanCheck
from asta.recommendation import ApprovalBinding
from asta.worker.auth_session import STORAGE_STATE_CONTAINER_PATH
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.layout_audit import (
    DEFAULT_THEMES,
    DEFAULT_VIEWPORTS,
    MAX_VIEWPORTS,
    RESPONSIVE_DEFECT_KINDS,
    SUPPORTED_BROWSERS,
    parse_viewport_spec,
)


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


class SecurityIntegrityError(RuntimeError):
    """Raised when source tree mutates unexpectedly during an isolated run."""


def _validate_playwright_visual_spec(check: PlanCheck, spec: dict[str, Any]) -> None:
    """Validate optional M5a visual/cross-browser fields inside a Playwright execution spec."""
    label = check.key or check.capability_id
    if "browser" in spec and spec["browser"] is not None:
        browser = spec["browser"]
        if not isinstance(browser, str) or browser not in SUPPORTED_BROWSERS:
            raise PreflightError(
                f"Playwright check '{label}' specifies unsupported browser {browser!r}; "
                f"allowed: {', '.join(SUPPORTED_BROWSERS)}."
            )
    if "viewports" in spec and spec["viewports"] is not None:
        viewports = spec["viewports"]
        if not isinstance(viewports, list) or not viewports:
            raise PreflightError(
                f"Playwright check '{label}' viewports must be a non-empty list."
            )
        if len(viewports) > MAX_VIEWPORTS:
            raise PreflightError(
                f"Playwright check '{label}' has too many viewports "
                f"({len(viewports)}); maximum is {MAX_VIEWPORTS}."
            )
        seen_vp_names: set[str] = set()
        seen_vp_dims: set[tuple[int, int]] = set()
        for idx, entry in enumerate(viewports):
            if not isinstance(entry, dict):
                raise PreflightError(
                    f"Playwright check '{label}' viewports[{idx}] must be an object with name/width/height."
                )
            name = entry.get("name")
            width = entry.get("width")
            height = entry.get("height")
            if not isinstance(name, str) or not name.strip():
                raise PreflightError(
                    f"Playwright check '{label}' viewports[{idx}].name must be a non-empty string."
                )
            if (
                isinstance(width, bool)
                or not isinstance(width, int)
                or isinstance(height, bool)
                or not isinstance(height, int)
            ):
                raise PreflightError(
                    f"Playwright check '{label}' viewports[{idx}] width/height must be integers."
                )
            try:
                parse_viewport_spec(f"{width}x{height}")
            except ValueError as exc:
                raise PreflightError(
                    f"Playwright check '{label}' viewports[{idx}] is invalid: {exc}"
                ) from exc
            norm_name = name.strip().lower()
            if norm_name in seen_vp_names:
                raise PreflightError(
                    f"Playwright check '{label}' has duplicate viewport name '{name}'."
                )
            if (width, height) in seen_vp_dims:
                raise PreflightError(
                    f"Playwright check '{label}' has duplicate viewport dimensions {width}x{height}."
                )
            seen_vp_names.add(norm_name)
            seen_vp_dims.add((width, height))
            if norm_name in DEFAULT_VIEWPORTS and (width, height) != DEFAULT_VIEWPORTS[norm_name]:
                raise PreflightError(
                    f"Playwright check '{label}' viewports[{idx}] preset '{name}' does not match expected dimensions."
                )
    if "themes" in spec and spec["themes"] is not None:
        themes = spec["themes"]
        if not isinstance(themes, list) or not themes:
            raise PreflightError(
                f"Playwright check '{label}' themes must be a non-empty list."
            )
        for theme in themes:
            if not isinstance(theme, str) or theme not in DEFAULT_THEMES:
                raise PreflightError(
                    f"Playwright check '{label}' specifies unsupported theme {theme!r}; "
                    f"allowed: {', '.join(DEFAULT_THEMES)}."
                )
    if "max_diff_ratio" in spec and spec["max_diff_ratio"] is not None:
        ratio = spec["max_diff_ratio"]
        if (
            isinstance(ratio, bool)
            or not isinstance(ratio, (int, float))
            or not (0.0 <= float(ratio) <= 1.0)
        ):
            raise PreflightError(
                f"Playwright check '{label}' max_diff_ratio must be a number in [0.0, 1.0]."
            )
    if "channel_tolerance" in spec and spec["channel_tolerance"] is not None:
        tol = spec["channel_tolerance"]
        if isinstance(tol, bool) or not isinstance(tol, int) or not (0 <= tol <= 255):
            raise PreflightError(
                f"Playwright check '{label}' channel_tolerance must be an integer in [0, 255]."
            )
    if spec.get("responsive") is True and not spec.get("responsive_checks"):
        raise PreflightError(
            f"Playwright check '{label}' enables responsive audit but responsive_checks is empty."
        )
    if "responsive_checks" in spec and spec["responsive_checks"] is not None:
        rc = spec["responsive_checks"]
        if not isinstance(rc, list) or any(
            not isinstance(item, str) or item not in RESPONSIVE_DEFECT_KINDS for item in rc
        ):
            raise PreflightError(
                f"Playwright check '{label}' responsive_checks must be a subset of "
                f"{', '.join(RESPONSIVE_DEFECT_KINDS)}."
            )
    for bool_field in ("responsive", "visual", "fail_on_missing_baseline"):
        if bool_field in spec and spec[bool_field] is not None and not isinstance(spec[bool_field], bool):
            raise PreflightError(
                f"Playwright check '{label}' field '{bool_field}' must be a boolean."
            )


def _validate_draft_spec_binding(check: PlanCheck, spec: dict[str, Any]) -> bool:
    """Validate approved SHA-256 draft bindings on an execution spec (fail-closed)."""
    selectors = [str(s) for s in spec.get("selectors", [])]
    argv = [str(a) for a in spec.get("command_argv", [])]
    draft_specs = [str(s) for s in (spec.get("draft_specs") or [])]
    draft_sel_refs = [
        s for s in selectors if s == "/workspace/drafts" or s.startswith("/workspace/drafts/")
    ] + [
        a for a in argv if a == "/workspace/drafts" or a.startswith("/workspace/drafts/")
    ]
    has_draft_fields = bool(
        spec.get("draft_dir")
        or spec.get("draft_file_hashes")
        or spec.get("draft_bundle_sha256")
        or draft_specs
        or draft_sel_refs
    )
    if not has_draft_fields:
        return False

    if check.adapter_id not in {"pytest_adapter", "jest_adapter", "playwright_adapter"}:
        raise PreflightError(
            f"Check '{check.capability_id}' ({check.adapter_id}) does not support drafted test execution."
        )

    draft_dir_raw = spec.get("draft_dir")
    draft_hashes = spec.get("draft_file_hashes")
    draft_bundle = spec.get("draft_bundle_sha256")
    if (
        not isinstance(draft_dir_raw, str)
        or not draft_dir_raw
        or not isinstance(draft_hashes, dict)
        or not draft_hashes
        or not isinstance(draft_bundle, str)
        or len(draft_bundle) != 64
    ):
        raise PreflightError(
            f"Check '{check.capability_id}' contains incomplete draft SHA-256 bindings. "
            "Regenerate the plan with '--include-drafts' and re-approve."
        )
    if spec.get("expectation_source") != "ai_draft_human_approved":
        raise PreflightError(
            f"Check '{check.capability_id}' draft expectation_source must be 'ai_draft_human_approved'."
        )

    try:
        load_and_verify_draft_dir(
            Path(draft_dir_raw),
            expected_hashes=draft_hashes,
            expected_bundle_sha256=draft_bundle,
        )
    except (ValueError, OSError) as exc:
        raise PreflightError(
            f"Check '{check.capability_id}' draft integrity verification failed: {exc}. "
            "Re-plan and re-approve before execution.",
            exit_code=2,
        ) from exc

    for ref in draft_sel_refs:
        if ref == "/workspace/drafts":
            continue
        rel = ref[len("/workspace/drafts/") :].split("::", 1)[0]
        if rel not in draft_hashes:
            raise PreflightError(
                f"Check '{check.capability_id}' references unverified draft selector '{ref}'."
            )

    for ds in draft_specs:
        if (
            not ds
            or ds.startswith("/")
            or "\\" in ds
            or ".." in Path(ds).parts
            or ds not in draft_hashes
        ):
            raise PreflightError(
                f"Check '{check.capability_id}' references unverified or unsafe draft Playwright spec '{ds}'."
            )
    return True


def validate_approval_and_execution_bindings(
    *,
    project: Project,
    plan: Plan,
    binding: ApprovalBinding | None,
    selected_types: list[str],
    adapter_registry: AdapterRegistry,
    plan_override_explicit: bool = False,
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

    if not plan_override_explicit and list(plan.scope_types) != list(project.scope.types):
        raise PreflightError(
            "Saved plan scope is stale relative to project scope. Regenerate with 'asta plan' and re-approve."
        )

    active_scope_types = plan.scope_types if plan_override_explicit else project.scope.types
    outside_scope = sorted(set(selected_types) - set(active_scope_types))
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
    # Spec-flag opt-in checks (mobile/M5d) were explicitly selected by
    # the approved spec file, not by --types: the planner includes them
    # regardless of scope types (limits.spec_selected), so execution
    # must not silently drop them when their adopted test_type is
    # outside the selected types (M6a manual run: android/ios mobile
    # approved but never executed, verdict falsely Passed).
    included_checks = [
        check
        for check in plan.get_included_checks()
        if check.test_type in selected_set or check.limits.get("spec_selected")
    ]
    if not included_checks:
        raise PreflightError(
            f"No included executable checks match selected types ({', '.join(selected_types)})."
        )

    boundary_engine = LanguageBoundaryEngine()
    from asta.capability import CapabilityRegistry

    cap_registry = CapabilityRegistry()

    approved_keys = list(getattr(binding, "approved_check_keys", None) or [])
    excluded_keys = list(getattr(binding, "excluded_check_keys", None) or [])
    check_key_bindings = getattr(binding, "check_key_bindings", None) or {}

    for check in included_checks:
        if approved_keys:
            if check.key in excluded_keys or check.capability_id in getattr(
                binding, "excluded_checks", []
            ):
                raise PreflightError(
                    f"Check '{check.key}' is marked excluded in approval binding '{binding.binding_id}'."
                )
            if check.key not in approved_keys:
                raise PreflightError(
                    f"Check '{check.key}' is not covered by approval binding '{binding.binding_id}'. "
                    "Re-approve with 'asta approve'."
                )
        else:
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
                f"Plan check '{check.key}' lacks M1b execution bindings. "
                "Regenerate the plan with 'asta plan' and create a fresh approval with 'asta approve'."
            )
        if check_key_bindings:
            composite_key = f"{check.key}::{check.capability_id}"
            bound_spec = (
                check_key_bindings.get(composite_key)
                if composite_key in check_key_bindings
                else check_key_bindings.get(check.key)
            )
        else:
            bound_spec = binding.execution_bindings.get(check.capability_id)
        if bound_spec != spec:
            raise PreflightError(
                f"Approval binding does not match execution specification for '{check.key}'. "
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
            "protocol_adapter",
            "async_adapter",
            "m5d_adapter",
            "mobile_adapter",
            "mobile_ios_adapter",
        }:
            raise PreflightError(
                f"Check '{check.capability_id}' ({check.adapter_id}) carries an auth_session "
                "binding this adapter cannot honor; refusing silent unauthenticated execution."
            )
        net_policy = spec.get("network_policy", {})
        allow_drafts = _validate_draft_spec_binding(check, spec)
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
            validate_command_args(
                manifest,
                list(spec.get("command_argv", [])),
                allow_draft_selectors=allow_drafts,
            )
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
            if TOOL_CAPABILITY.get(str(tool)) != check.capability_id:
                raise PreflightError(
                    f"Security check '{check.capability_id}' tool '{tool}' does not match its capability."
                )
            if spec.get("fail_on_severity") not in (None, "critical", "high", "medium", "low"):
                raise PreflightError(
                    f"Security check '{check.capability_id}' has an invalid fail_on_severity."
                )
            sec_adapter = SecurityAdapter()
            # Use requirement_path from execution spec if available, fallback to default
            requirement_path = spec.get("requirement_path") or "/workspace/source/requirements.txt"
            expected_argv = sec_adapter.build_command(
                tool=tool,
                requirement_path=requirement_path,
            )
            if list(spec.get("command_argv", [])) != expected_argv:
                raise PreflightError(
                    f"Security check '{check.capability_id}' uses an unapproved scanner command."
                )
            if spec.get("output_path") != sec_adapter.output_path_for(tool):
                raise PreflightError(
                    f"Security check '{check.capability_id}' scan report path is not confined to /workspace/outputs."
                )
        elif check.adapter_id in {"mutmut_adapter", "stryker_adapter"}:
            if net_policy.get("enabled", False):
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' must enforce "
                    "network disabled (mutation runs offline on a sandbox copy)."
                )
            from asta.adapters.mutation_adapter import (
                MUTATION_OUTPUT_PATH,
                MUTATION_WORKER_ARGV,
            )
            from asta.mutation.models import (
                MUTMUT_VERSION,
                STRYKER_VERSION,
                MutationConfig,
            )

            expected_tool = (
                "mutmut" if check.adapter_id == "mutmut_adapter" else "stryker"
            )
            expected_capability = f"{expected_tool}_mutation"
            if check.capability_id != expected_capability:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' does not match "
                    f"adapter '{check.adapter_id}'."
                )
            if list(spec.get("command_argv", [])) != MUTATION_WORKER_ARGV:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' uses an "
                    "unapproved worker command."
                )
            validate_command_args(manifest, list(spec.get("command_argv", [])))
            if spec.get("output_path") != MUTATION_OUTPUT_PATH:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' report path is "
                    "not confined to /workspace/outputs."
                )
            if spec.get("tool") != expected_tool:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' has no bound tool."
                )
            expected_version = (
                MUTMUT_VERSION if expected_tool == "mutmut" else STRYKER_VERSION
            )
            if (spec.get("tool_versions") or {}).get(expected_tool) != expected_version:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' tool version is "
                    f"not the pinned {expected_tool}=={expected_version}."
                )
            try:
                mutation_config = MutationConfig.model_validate(
                    spec.get("mutation") or {}
                )
            except Exception as exc:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' has an invalid "
                    f"approval-bound mutation config: {exc}"
                ) from exc
            mutation_input = spec.get("mutation_input") or {}
            if mutation_input.get("tool") != expected_tool:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' input tool mismatch."
                )
            if mutation_input.get("config") != mutation_config.model_dump():
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' input config does "
                    "not match the approval-bound mutation config."
                )
            target_paths = [str(t) for t in spec.get("target_paths") or []]
            if not target_paths or target_paths != [
                str(t) for t in mutation_input.get("target_paths") or []
            ]:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' target paths are "
                    "not approval-bound."
                )
            approved_targets = set(mutation_config.targets_for(expected_tool))
            if not set(target_paths) <= approved_targets:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' targets exceed "
                    "the approved mutation scope."
                )
            limits = spec.get("limits") or {}
            if int(limits.get("timeout_seconds") or 0) != mutation_config.timeout_seconds:
                raise PreflightError(
                    f"Mutation check '{check.capability_id}' timeout does not "
                    "match the approved mutation cap."
                )
        elif check.adapter_id == "playwright_adapter":
            if net_policy.get("enabled") is not True or not net_policy.get("allowed_targets"):
                raise PreflightError(
                    f"Playwright check '{check.capability_id}' lacks an explicit target-scoped network policy."
                )
            if spec.get("execution_mode") == "black_box_web":
                from asta.worker.black_box_web_worker import BLACKBOX_WORKER_ARGV

                if list(spec.get("command_argv", [])) != BLACKBOX_WORKER_ARGV:
                    raise PreflightError(
                        f"Playwright black-box check '{check.capability_id}' uses an unapproved worker command."
                    )
                for ws_name in spec.get("workspace_specs") or []:
                    if not isinstance(ws_name, str) or "/" in ws_name or "\\" in ws_name or ".." in ws_name:
                        raise PreflightError(
                            f"Playwright black-box check '{check.capability_id}' references an unsafe spec filename."
                        )
                from urllib.parse import urlsplit as _urlsplit

                _target = str(spec.get("target_url") or "")
                _tp = _urlsplit(_target)
                if _tp.scheme not in {"http", "https"} or not _tp.hostname or _tp.username or _tp.password:
                    raise PreflightError(
                        f"Playwright black-box check '{check.capability_id}' target_url is invalid."
                    )
                _allowed = {
                    str(t) for t in (net_policy.get("allowed_targets") or [])
                }
                for _u in spec.get("black_box_urls") or []:
                    _up = _urlsplit(str(_u))
                    if _up.scheme not in {"http", "https"} or not _up.hostname or _up.username or _up.password:
                        raise PreflightError(
                            f"Playwright black-box check '{check.capability_id}' has an invalid black_box_url: {_u!r}"
                        )
                    _origin = f"{_up.scheme}://{_up.netloc}"
                    if _allowed and _origin not in _allowed and str(_u) not in _allowed:
                        # Same-origin as target is always allowed.
                        if _origin != f"{_tp.scheme}://{_tp.netloc}":
                            raise PreflightError(
                                f"Playwright black-box check '{check.capability_id}' black_box_url outside allowed targets: {_u!r}"
                            )
                if spec.get("workspace_specs") and (
                    not isinstance(spec.get("workspace_specs_sha256"), str)
                    or len(str(spec.get("workspace_specs_sha256"))) != 64
                ):
                    raise PreflightError(
                        f"Playwright black-box check '{check.capability_id}' workspace specs lack valid SHA-256 binding."
                    )
            else:
                validate_command_args(
                    manifest,
                    list(spec.get("command_argv", [])),
                    allow_draft_selectors=allow_drafts,
                )
            _validate_playwright_visual_spec(check, spec)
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
                if _pw_auth.get("auth_headers_path") not in (
                    None,
                    "/workspace/outputs/.asta_auth_headers.json",
                ):
                    raise PreflightError(
                        f"Playwright check '{check.capability_id}' auth_headers_path must be the fixed scratch path."
                    )
                if _pw_auth.get("mode") in {"header_token", "token_exchange"}:
                    if spec.get("execution_mode") != "black_box_web":
                        raise PreflightError(
                            f"Playwright check '{check.capability_id}' auth mode '{_pw_auth.get('mode')}' is not supported for repo Playwright checks; use storage_state or black_box_web."
                        )
                    if not str(_pw_auth.get("credential_reference") or "").startswith(
                        ("env:", "os-keyring:")
                    ):
                        raise PreflightError(
                            f"Playwright check '{check.capability_id}' auth mode '{_pw_auth.get('mode')}' requires a credential_reference (env:/os-keyring:)."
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
                cached_file = spec.get("openapi_cached_file")
                if cached_file is not None:
                    if (
                        not isinstance(cached_file, str)
                        or not cached_file.startswith("openapi_cached_")
                        or "/" in cached_file
                        or "\\" in cached_file
                        or ".." in cached_file
                    ):
                        raise PreflightError(
                            "Cached OpenAPI specification reference is invalid or unsafe."
                        )
                    if not isinstance(spec_path, str) or not spec_path.startswith(("http://", "https://")):
                        raise PreflightError(
                            "Remote cached OpenAPI specification requires an HTTP(S) source URL."
                        )
                elif (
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
        elif check.adapter_id in {"protocol_adapter", "async_adapter"}:
            expected_argv = [
                "python", "-m", "asta.worker.protocol_worker",
                "--input", "/workspace/outputs/api_input.json",
            ]
            if spec.get("command_argv") != expected_argv:
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' uses an "
                    "unapproved worker command."
                )
            if net_policy.get("enabled") is not True or not net_policy.get("allowed_targets"):
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' lacks an "
                    "explicit target-scoped egress policy."
                )
            if net_policy.get("allow_metadata_endpoints", False):
                raise PreflightError(
                    "Cloud metadata endpoints cannot be enabled for protocol/async checks."
                )
            target_url = spec.get("target_url")
            if not isinstance(target_url, str) or not target_url:
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' has no target URL."
                )
            from urllib.parse import urlsplit

            from asta.protocols.models import (
                AsyncCheckSpec,
                ProtocolCheckSpec,
                validate_credential_reference,
                validate_spec_targets,
            )

            parsed = urlsplit(target_url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname \
                    or parsed.username or parsed.password:
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' target URL is invalid."
                )
            host = (
                f"[{parsed.hostname.lower()}]"
                if ":" in parsed.hostname else parsed.hostname.lower()
            )
            port = parsed.port
            default_port = 443 if parsed.scheme == "https" else 80
            expected_origin = f"{parsed.scheme}://{host}" + (
                f":{port}" if port and port != default_port else ""
            )
            if net_policy.get("allowed_targets") != [expected_origin]:
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' target is "
                    "not exactly bound to its approved origin."
                )
            is_async = check.adapter_id == "async_adapter"
            raw_specs = spec.get("async_checks" if is_async else "protocol_checks") or []
            if not raw_specs:
                raise PreflightError(
                    f"Protocol/async check '{check.capability_id}' has no bound spec checks."
                )
            try:
                model = AsyncCheckSpec if is_async else ProtocolCheckSpec
                parsed_specs = [model.model_validate(sp) for sp in raw_specs]
                validate_credential_reference(spec.get("credential_reference"))
                validate_spec_targets(
                    {"checks": raw_specs},
                    kind="async" if is_async else "protocol",
                    allowed_targets=list(net_policy.get("allowed_targets") or []),
                    sidecar_mode=bool((spec.get("sidecar") or {}).get("enabled")),
                )
            except ValueError as exc:
                raise PreflightError(
                    f"Invalid bound protocol/async specs: {exc}"
                ) from exc
            if is_async:
                required = set()
                for sp in parsed_specs:
                    required.update(sp.required_sidecars)  # type: ignore[attr-defined]
                missing = sorted(required - set(spec.get("service_sidecars") or []))
                if missing:
                    raise PreflightError(
                        "Async check requires ASTA service sidecar(s) "
                        f"{', '.join(missing)} bound in the plan."
                    )
        elif check.adapter_id == "m5d_adapter":
            if spec.get("command_argv") != ["python", "-m", "asta.worker.m5d_worker",
                                            "--input", "/workspace/outputs/api_input.json"]:
                raise PreflightError(f"M5d check '{check.capability_id}' uses an unapproved worker command.")
            if net_policy.get("enabled") is not True or not net_policy.get("allowed_targets"):
                raise PreflightError(f"M5d check '{check.capability_id}' lacks target-scoped egress policy.")
            if net_policy.get("allow_metadata_endpoints", False):
                raise PreflightError("Cloud metadata endpoints cannot be enabled for M5d checks.")
            from urllib.parse import urlsplit as _split

            from asta.m5d.models import CAPABILITY_KIND, parse_check, validate_m5d_targets
            kind = CAPABILITY_KIND.get(check.capability_id)
            if kind is None or spec.get("m5d_kind") != kind:
                raise PreflightError(f"M5d check '{check.capability_id}' kind binding mismatch.")
            host = _split(str(spec.get("target_url") or "")).hostname or ""
            if host != "sidecar":
                raise PreflightError(f"M5d check '{check.capability_id}' target is not sandbox sidecar (external/production rejected).")
            raw_specs = spec.get("checks") or []
            if not raw_specs:
                raise PreflightError(f"M5d check '{check.capability_id}' has no bound spec checks.")
            try:
                for sp in raw_specs:
                    parse_check(kind, sp)
                validate_m5d_targets({"checks": raw_specs}, kind=kind, sidecar_mode=True,
                                     target_url=spec.get("target_url"))
            except ValueError as exc:
                raise PreflightError(f"Invalid bound M5d specs: {exc}") from exc
            if kind == "db" and "postgres" not in set(spec.get("service_sidecars") or []):
                raise PreflightError("DB check requires postgres service sidecar bound in plan.")
        elif check.adapter_id in {"mobile_adapter", "mobile_ios_adapter"}:
            if spec.get("command_argv") != ["python", "-m", "asta.worker.mobile_worker",
                                            "--input", "/workspace/outputs/api_input.json"]:
                raise PreflightError(f"Mobile check '{check.capability_id}' uses an unapproved worker command.")
            if net_policy.get("allow_metadata_endpoints", False):
                raise PreflightError("Cloud metadata endpoints cannot be enabled for mobile checks.")
            # Network isolated unless a declared sidecar is the only target.
            if net_policy.get("enabled"):
                targets = net_policy.get("allowed_targets") or []
                from urllib.parse import urlsplit as _msplit
                if len(targets) != 1 or (_msplit(str(targets[0])).hostname or "") != "sidecar":
                    raise PreflightError(
                        f"Mobile check '{check.capability_id}' network target "
                        "is not the declared sandbox sidecar (external rejected).")
            from asta.mobile.models import CAPABILITY_PLATFORM, parse_mobile_check
            platform = CAPABILITY_PLATFORM.get(check.capability_id)
            if platform is None or spec.get("mobile_platform") != platform:
                raise PreflightError(f"Mobile check '{check.capability_id}' platform binding mismatch.")
            raw_specs = spec.get("checks") or []
            if not raw_specs:
                raise PreflightError(f"Mobile check '{check.capability_id}' has no bound spec checks.")
            try:
                for sp in raw_specs:
                    parsed = parse_mobile_check(sp)
                    if parsed.platform != platform:
                        raise ValueError(f"check {parsed.id!r} platform mismatch")
                    if platform == "android" and parsed.app_path not in (spec.get("bound_files") or {}):
                        raise ValueError(f"check {parsed.id!r} app artifact not hash-bound")
            except ValueError as exc:
                raise PreflightError(f"Invalid bound mobile specs: {exc}") from exc
        else:
            raise PreflightError(
                f"Adapter '{check.adapter_id}' is not permitted for sandboxed execution."
            )

        if check.adapter_id in {"httpx_adapter", "schemathesis_adapter", "security_adapter", "protocol_adapter", "async_adapter", "m5d_adapter", "mobile_adapter", "mobile_ios_adapter"}:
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


def check_docker_worker_ready(
    sandbox_factory: Callable[..., DockerSandbox],
    run_id: str,
    worker_image: str,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify primary Docker worker image reachability and return image provenance."""
    probe = sandbox_factory(run_id=run_id, image=worker_image)
    try:
        if not isinstance(probe, DockerSandbox):
            return False, "Non-Docker sandbox rejected; Docker worker is required.", {}
        if not probe.is_available:
            return (
                False,
                f"Docker worker unavailable (Linux Docker daemon unreachable or image '{worker_image}' missing). "
                "Start Docker Desktop (WSL2 backend) and build the worker image.",
                {},
            )
        return True, "Docker worker ready", probe.get_image_provenance()
    finally:
        probe.cleanup()


def check_extra_adapter_images_ready(
    sandbox_factory: Callable[..., DockerSandbox],
    image_resolver: Callable[[str], str],
    base_worker_image: str,
    run_id: str,
    checks: list[PlanCheck],
) -> tuple[bool, str]:
    """Verify availability of any non-default language worker images needed by checks."""
    checked: set[str] = {base_worker_image}
    for check in checks:
        img = image_resolver(check.adapter_id)
        if img in checked:
            continue
        checked.add(img)
        probe = sandbox_factory(run_id=run_id, image=img)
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


def check_target_prerequisites(
    project: Project,
    checks: list[PlanCheck],
    workspace_path: Path | None = None,
) -> str | None:
    """Verify source directory accessibility and test selectors before container startup."""
    source_root = Path(project.source_path).resolve()
    if not source_root.exists() or not source_root.is_dir():
        return f"Target source directory is inaccessible: {source_root}"

    for check in checks:
        if check.state == "blocked":
            return check.reason or f"Check '{check.capability_id}' is blocked"
        spec = check.execution_spec or {}
        if spec.get("execution_mode") == "black_box_web":
            if not spec.get("target_url"):
                return f"Black-box web check '{check.capability_id}' is missing target_url"
            draft_specs = list(spec.get("draft_specs") or [])
            if draft_specs:
                draft_dir_raw = spec.get("draft_dir")
                if not draft_dir_raw:
                    return f"Black-box web check '{check.capability_id}' has draft_specs without draft_dir"
                draft_root = Path(str(draft_dir_raw)).resolve()
                for ds in draft_specs:
                    cand = (draft_root / ds).resolve()
                    if not cand.is_relative_to(draft_root) or not cand.exists():
                        return f"Approved drafted spec '{ds}' is missing or escapes draft directory"
            workspace_specs = list(spec.get("workspace_specs") or [])
            if workspace_specs:
                ws_root = (
                    Path(workspace_path)
                    if workspace_path is not None
                    else resolve_workspace_path()
                )
                specs_root = (ws_root / ".asta" / "projects" / project.id / "specs").resolve()
                for ws_name in workspace_specs:
                    if (
                        not isinstance(ws_name, str)
                        or not ws_name
                        or "/" in ws_name
                        or "\\" in ws_name
                        or ".." in ws_name
                    ):
                        return f"Approved workspace spec '{ws_name}' has an unsafe filename"
                    cand = (specs_root / ws_name).resolve()
                    if not cand.is_relative_to(specs_root) or not cand.is_file():
                        return (
                            f"Approved workspace spec '{ws_name}' is missing in {specs_root}"
                        )
            continue
        pkg_dir = str(spec.get("package_dir") or ".").strip("/") or "."
        check_root = source_root if pkg_dir == "." else (source_root / pkg_dir)
        for sel in spec.get("selectors", []):
            if str(sel) == "/workspace/drafts" or str(sel).startswith("/workspace/drafts/"):
                draft_dir_raw = spec.get("draft_dir")
                if not draft_dir_raw:
                    return f"Draft selector '{sel}' is missing draft_dir binding"
                if str(sel) == "/workspace/drafts":
                    if not Path(str(draft_dir_raw)).is_dir():
                        return f"Approved draft directory for '{sel}' does not exist"
                    continue
                draft_root = Path(str(draft_dir_raw)).resolve()
                rel = str(sel)[len("/workspace/drafts/") :].split("::", 1)[0]
                cand = (draft_root / rel).resolve()
                if not cand.is_relative_to(draft_root) or not cand.exists():
                    return f"Approved draft test selector '{sel}' does not exist or escapes draft directory"
                continue
            sel_path = sel.split("::", 1)[0]
            if sel_path == "./...":
                if not check_root.exists() or not check_root.is_dir():
                    return (
                        f"Configured package directory '{pkg_dir}' does not exist in target project"
                    )
                continue
            # Accept package-relative or project-relative selectors
            # (older plans stored Stryker selectors project-relative
            # alongside package_dir, double-prefixing the path).
            if not (check_root / sel_path).exists() and not (
                source_root / sel_path
            ).exists():
                return f"Configured test selector '{sel}' does not exist in target project"
    return None
