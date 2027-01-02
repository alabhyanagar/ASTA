"""Execution-spec binding helpers for DeterministicPlanner."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from asta.models import Project
from asta.planner_selectors import (
    expand_pytest_selectors,
    js_coverage_supported,
    resolve_js_selectors,
    resolve_pytest_selectors,
    resolve_subproject_dir,
    selectors_use_marker,
)
from asta.worker.layout_audit import (
    DEFAULT_THEMES,
    DEFAULT_VIEWPORTS,
    RESPONSIVE_DEFECT_KINDS,
    parse_browsers_list,
    parse_themes_list,
    parse_viewports_list,
)

if TYPE_CHECKING:
    from asta.planner import PlanCheck

_CHECK_BROWSER_RE = re.compile(r",\s*browser=([a-z0-9_-]+)\)$")


def _flatten_csv_tokens(raw: list[str] | str) -> list[str] | str:
    if isinstance(raw, str):
        return raw
    tokens: list[str] = []
    for item in raw:
        for part in str(item).split(","):
            stripped = part.strip()
            if stripped:
                tokens.append(stripped)
    return tokens


def pytest_marker_from_argv(argv: list[str]) -> str | None:
    """Marker expression from a pytest command argv, or None.

    The argv starts ``python -m pytest ... -m <marker>``: the first
    ``-m`` is the interpreter's module flag, so only search for ``-m``
    after the ``pytest`` token.  Taking the first ``-m`` yielded the
    marker ``"pytest"``, which deselected every test in mutmut's
    stats phase (exit code 5, all mutants unchecked).
    """
    start = argv.index("pytest") + 1 if "pytest" in argv else 0
    for idx in range(start, len(argv) - 1):
        if argv[idx] == "-m":
            return str(argv[idx + 1])
    return None


def extract_browser_from_check_key(check_key: str) -> str | None:
    """Return the browser engine suffix from a matrix check key, if present."""
    match = _CHECK_BROWSER_RE.search(check_key)
    return match.group(1) if match else None


def resolve_visual_config(
    toml_visual: dict[str, Any] | None = None,
    *,
    browsers: list[str] | str | None = None,
    viewports: list[str] | str | None = None,
    themes: list[str] | str | None = None,
    responsive: bool | None = None,
    visual: bool | None = None,
    visual_threshold: float | None = None,
) -> dict[str, Any] | None:
    """Resolve visual/cross-browser execution policy from asta.toml and overrides.

    Returns ``None`` when neither ``[visual]`` nor any explicit flag is supplied so
    legacy single-browser plans keep their exact ``execution_spec`` and content hash.
    """
    cfg = dict(toml_visual or {})
    has_override = any(
        (
            browsers is not None,
            viewports is not None,
            themes is not None,
            responsive is not None,
            visual is not None,
            visual_threshold is not None,
        )
    )
    if not cfg and not has_override:
        return None

    raw_browsers = browsers if browsers is not None else (cfg.get("browsers") or ["chromium"])
    parsed_browsers = parse_browsers_list(_flatten_csv_tokens(raw_browsers))

    raw_viewports = (
        viewports
        if viewports is not None
        else (cfg.get("viewports") or list(DEFAULT_VIEWPORTS.keys()))
    )
    parsed_viewports = parse_viewports_list(_flatten_csv_tokens(raw_viewports))

    raw_themes = themes if themes is not None else (cfg.get("themes") or list(DEFAULT_THEMES))
    parsed_themes = parse_themes_list(_flatten_csv_tokens(raw_themes))

    raw_rc = cfg.get("responsive_checks")
    if raw_rc is None:
        parsed_rc = list(RESPONSIVE_DEFECT_KINDS)
    else:
        parsed_rc = []
        seen_rc: set[str] = set()
        for item in raw_rc:
            token = str(item).strip().lower()
            if token not in RESPONSIVE_DEFECT_KINDS:
                raise ValueError(
                    f"Unsupported responsive check {item!r}; allowed: {', '.join(RESPONSIVE_DEFECT_KINDS)}"
                )
            if token not in seen_rc:
                seen_rc.add(token)
                parsed_rc.append(token)

    eff_visual = bool(visual) if visual is not None else bool(cfg.get("enabled", False))
    eff_responsive = bool(responsive) if responsive is not None else bool(cfg.get("responsive_checks"))
    if eff_responsive and not parsed_rc:
        raise ValueError("responsive_checks cannot be empty when responsive audit is enabled")

    raw_ratio = visual_threshold if visual_threshold is not None else cfg.get("max_diff_ratio", 0.005)
    if isinstance(raw_ratio, bool) or not isinstance(raw_ratio, (int, float)):
        raise ValueError("max_diff_ratio must be a number in [0.0, 1.0]")
    max_diff_ratio = float(raw_ratio)
    if not (0.0 <= max_diff_ratio <= 1.0):
        raise ValueError(f"max_diff_ratio {max_diff_ratio} out of bounds [0.0, 1.0]")

    raw_tol = cfg.get("channel_tolerance", 8)
    if isinstance(raw_tol, bool) or not isinstance(raw_tol, int) or not (0 <= raw_tol <= 255):
        raise ValueError(f"channel_tolerance {raw_tol!r} must be an integer in [0, 255]")

    return {
        "browsers": parsed_browsers,
        "viewports": parsed_viewports,
        "themes": parsed_themes,
        "responsive": eff_responsive,
        "responsive_checks": parsed_rc,
        "visual": eff_visual,
        "max_diff_ratio": max_diff_ratio,
        "channel_tolerance": int(raw_tol),
        "fail_on_missing_baseline": bool(cfg.get("fail_on_missing_baseline", False)),
    }


def _build_visual_spec_fields(
    check_key: str,
    visual_cfg: dict[str, Any] | None,
) -> dict[str, Any]:
    if not visual_cfg:
        return {}
    browsers = list(visual_cfg.get("browsers") or ["chromium"])
    assigned_browser = extract_browser_from_check_key(check_key) or browsers[0]
    default_vps = [
        {"name": name, "width": dims[0], "height": dims[1]}
        for name, dims in DEFAULT_VIEWPORTS.items()
    ]
    return {
        "browser": assigned_browser,
        "viewports": [dict(vp) for vp in (visual_cfg.get("viewports") or default_vps)],
        "themes": list(visual_cfg.get("themes") or list(DEFAULT_THEMES)),
        "responsive": bool(visual_cfg.get("responsive", False)),
        "responsive_checks": list(
            visual_cfg.get("responsive_checks")
            if visual_cfg.get("responsive_checks") is not None
            else RESPONSIVE_DEFECT_KINDS
        ),
        "visual": bool(visual_cfg.get("visual", False)),
        "max_diff_ratio": float(visual_cfg.get("max_diff_ratio", 0.005)),
        "channel_tolerance": int(visual_cfg.get("channel_tolerance", 8)),
        "fail_on_missing_baseline": bool(visual_cfg.get("fail_on_missing_baseline", False)),
    }


def _limits_from_manifest(manifest: Any, timeout_override: int | None = None) -> dict[str, Any]:
    return {
        "timeout_seconds": (
            timeout_override
            if timeout_override is not None
            else manifest.limits.timeout_seconds
        ),
        "cpu_cores": manifest.limits.cpu_cores,
        "memory_mb": manifest.limits.memory_mb,
        "disk_mb": manifest.limits.disk_mb,
        "max_processes": manifest.limits.max_processes,
        "output_mb": manifest.limits.output_mb,
    }



def _bound_protocol_files(source_path: Path, specs: list[dict[str, Any]]) -> dict[str, str]:
    """SHA-256 of schema/WSDL/proto files referenced by specs (hash-bound)."""
    import hashlib

    bound: dict[str, str] = {}
    for sp in specs:
        for key in ("schema_file", "wsdl_file", "proto_file"):
            rel = sp.get(key)
            if not rel or rel in bound:
                continue
            candidate = (source_path / Path(*str(rel).split("/"))).resolve()
            try:
                candidate.relative_to(source_path.resolve())
            except ValueError:
                raise ValueError(f"{key} escapes the project: {rel!r}") from None
            if not candidate.is_file():
                raise ValueError(f"{key} not found in project: {rel!r}")
            raw = candidate.read_bytes()
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError(f"{key} exceeds 2 MiB cap: {rel!r}")
            bound[str(rel)] = hashlib.sha256(raw).hexdigest()
    return bound

def bind_execution_specs(
    *,
    project: Project,
    checks: list[PlanCheck],
    authorization_manifest: dict[str, Any] | None = None,
    changed_mapping: Any = None,
    changed_result: Any = None,
    full_suite: bool = False,
) -> list[PlanCheck]:
    """Bind deterministic execution inputs to approved checks across all adapters."""
    from asta.adapters.dotnet_test_adapter import DOTNET_TEST_ADAPTER_MANIFEST, DotNetTestAdapter
    from asta.adapters.go_test_adapter import GOTEST_ADAPTER_MANIFEST, GoTestAdapter
    from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST
    from asta.adapters.jest_adapter import JEST_ADAPTER_MANIFEST, JestAdapter
    from asta.adapters.junit_adapter import JUNIT_ADAPTER_MANIFEST, JUnitAdapter
    from asta.adapters.manifest import PYTEST_ADAPTER_MANIFEST, ManifestValidationError
    from asta.adapters.playwright_adapter import PLAYWRIGHT_ADAPTER_MANIFEST, PlaywrightAdapter
    from asta.adapters.pytest_adapter import PytestAdapter
    from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST
    from asta.adapters.security_adapter import (
        SECURITY_ADAPTER_MANIFEST,
        TOOL_CAPABILITY,
        SecurityAdapter,
    )

    # Spec-flag opt-in marker must survive the per-adapter limits
    # overwrite below; execution preflight uses it to keep approved
    # spec checks (mobile/M5d) regardless of --types.
    _spec_selected = {id(c) for c in checks if c.limits.get("spec_selected")}
    authorization_manifest = authorization_manifest or {}
    visual_cfg = authorization_manifest.get("visual_config")
    api = authorization_manifest.get("api_execution") or {}
    sidecar_cfg = dict(api.get("sidecar") or {})
    service_sidecars = sorted(
        {
            str(s).strip().lower()
            for s in (authorization_manifest.get("service_sidecars") or [])
            if str(s).strip()
        }
    )
    source_path = Path(project.source_path)
    resolved_source = str(source_path.resolve()) if project.source_path else ""
    adapter = PytestAdapter(PYTEST_ADAPTER_MANIFEST)

    included_pytest = {
        c.capability_id: c
        for c in checks
        if c.adapter_id == "pytest_adapter" and c.state == "included"
    }
    selector_plan = resolve_pytest_selectors(
        source_path,
        set(included_pytest.keys()),
        mocks_enabled=bool(authorization_manifest.get("mocks")),
    )

    scoping_active = (
        changed_mapping is not None and changed_result is not None and not full_suite
    )
    scoping_uncertain = bool(
        scoping_active and getattr(changed_mapping, "uncertain_files", None)
    )

    def _changed_since_spec(mode: str, impacted_for_check: list[str]) -> dict[str, Any] | None:
        if changed_result is None:
            return None
        return {
            "base_ref": changed_result.base_ref,
            "resolved_ref": changed_result.resolved_ref,
            "changed_files": list(changed_result.changed_files),
            "impacted_files": sorted(impacted_for_check),
            "uncertain_files": list(getattr(changed_mapping, "uncertain_files", []) or []),
            "mode": mode,
        }

    def _exclude_unimpacted(check_obj: PlanCheck, spec: dict[str, Any] | None) -> None:
        check_obj.state = "excluded"
        check_obj.reason = f"No impacted tests for changes since {changed_result.base_ref}."
        check_obj.execution_spec = {"changed_since": spec} if spec else {}

    configured_timeout = int(getattr(project.config, "timeout_seconds", 300) or 300)

    for check in checks:
        timeout_ceiling = min(
            configured_timeout,
            PLAYWRIGHT_ADAPTER_MANIFEST.limits.timeout_seconds
            if check.adapter_id == "playwright_adapter"
            else PYTEST_ADAPTER_MANIFEST.limits.timeout_seconds,
        )
        if check.adapter_id in {"mobile_adapter", "mobile_ios_adapter"}:
            if check.state != "included":
                continue
            import hashlib as _hashlib

            from asta.adapters.mobile_adapter import (
                IOS_ADAPTER_MANIFEST,
                MOBILE_ADAPTER_MANIFEST,
            )
            from asta.mobile.models import (
                ANDROID_IMAGE,
                CAPABILITY_PLATFORM,
                MAESTRO_VERSION,
                MAX_APP_BYTES,
            )

            platform = CAPABILITY_PLATFORM[check.capability_id]
            manifest = (MOBILE_ADAPTER_MANIFEST if platform == "android"
                        else IOS_ADAPTER_MANIFEST)
            payload = authorization_manifest.get("mobile") or {}
            specs = [s for s in (payload.get("checks") or [])
                     if s.get("platform") == platform]
            if not specs:
                check.state = "excluded"
                check.reason = f"Excluded: no approved {platform} mobile checks in this plan"
                continue
            refs = sorted({str(s["credential_reference"]) for s in specs
                           if s.get("credential_reference")})
            if len(refs) > 1:
                check.state = "blocked"
                check.reason = ("Blocked: one mobile check group supports one "
                    f"credential_reference, got {len(refs)}; split spec files.")
                continue
            # Hash-bind app artifacts (APK/AAB/.app/.ipa) inside the project.
            bound_files: dict[str, str] = {}
            blocked = None
            for s in specs:
                rel = s.get("app_path")
                if not rel or rel in bound_files:
                    continue
                candidate = (source_path / Path(*str(rel).split("/"))).resolve()
                try:
                    candidate.relative_to(source_path.resolve())
                except ValueError:
                    blocked = f"Blocked: app_path escapes the project: {rel!r}"
                    break
                if not candidate.is_file():
                    blocked = (f"Blocked: app artifact not found in project: "
                               f"{rel!r}; build/copy the APK there and re-plan")
                    break
                if candidate.stat().st_size > MAX_APP_BYTES:
                    blocked = f"Blocked: app artifact exceeds 500 MiB cap: {rel!r}"
                    break
                digest = _hashlib.sha256()
                with candidate.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                bound_files[str(rel)] = digest.hexdigest()
            if blocked:
                check.state = "blocked"
                check.reason = blocked
                continue
            total_timeout = int(min(
                1500, sum(float(s.get("timeout_seconds", 900)) for s in specs) + 180))
            limits_dict = _limits_from_manifest(manifest, timeout_override=total_timeout)
            # Network isolated by default; only a declared app sidecar
            # (mock/backend under test) is reachable, at alias-at-create.
            if sidecar_cfg.get("enabled"):
                port = int(sidecar_cfg.get("port", 8000) or 8000)
                origin = "http://sidecar" if port == 80 else f"http://sidecar:{port}"
                target_url = f"{origin}/"
                allowed_targets = [origin]
                network_policy = {"enabled": True, "allowed_targets": allowed_targets,
                    "allowed_hosts": [], "allow_dns": True,
                    "allow_private_targets": True, "allow_loopback_targets": False}
            else:
                target_url = "mobile://emulator" if platform == "android" else "mobile://ios-host-gate"
                network_policy = {"enabled": False, "allowed_targets": [],
                    "allowed_hosts": [], "allow_dns": False,
                    "allow_private_targets": False, "allow_loopback_targets": False}
            check.target = target_url
            check.limits = dict(limits_dict)
            spec_payload = {
                "schema_version": "1.0", "adapter_id": check.adapter_id,
                "adapter_version": "1.0.0", "capability_id": check.capability_id,
                "tool_name": manifest.tool_name,
                "tool_versions": {"maestro": MAESTRO_VERSION,
                                  "python": manifest.supported_runtime},
                "command_argv": ["python", "-m", "asta.worker.mobile_worker",
                                 "--input", "/workspace/outputs/api_input.json"],
                "source_path": resolved_source, "target": target_url,
                "target_url": target_url, "mobile_platform": platform,
                "checks": specs,
                "spec_files": list(payload.get("files") or []),
                "bound_files": bound_files,
                "worker_image": ANDROID_IMAGE if platform == "android" else None,
                "credential_reference": refs[0] if refs else None,
                "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
                "network_policy": network_policy,
                "limits": limits_dict, "expectation_source": "user_criteria",
                "evidence_requirements": ["adapter_output", "screenshots", "logcat"],
            }
            if sidecar_cfg.get("enabled"):
                spec_payload["sidecar"] = sidecar_cfg
            check.execution_spec = spec_payload
            continue

        if check.adapter_id == "m5d_adapter":
            if check.state != "included":
                continue
            from asta.adapters.m5d_adapter import M5D_ADAPTER_MANIFEST
            from asta.m5d.models import CAPABILITY_KIND
            kind = CAPABILITY_KIND[check.capability_id]
            payload = (authorization_manifest.get("m5d") or {}).get(kind) or {}
            specs = list(payload.get("checks") or [])
            if kind == "iac" and not specs:
                specs = [{"id": "iac-default", "name": "IaC config checks", "kind": "iac"}]
            if not specs:
                check.state = "excluded"
                check.reason = f"Excluded: no approved {kind} spec checks in this plan"
                continue
            # Sandbox-only target: app sidecar origin; IaC is offline.
            if kind == "iac":
                target_url = "http://sidecar/"
                allowed_targets = ["http://sidecar"]
            elif sidecar_cfg.get("enabled"):
                port = int(sidecar_cfg.get("port", 8000) or 8000)
                origin = "http://sidecar" if port == 80 else f"http://sidecar:{port}"
                target_url = f"{origin}/"
                allowed_targets = [origin]
            else:
                check.state = "blocked"
                check.reason = (f"Blocked: {kind} checks are sandbox-only and require "
                    "--sidecar --start-cmd ... (external/production targets rejected).")
                continue
            required = {"postgres"} if kind == "db" else set()
            missing = sorted(required - set(service_sidecars))
            if missing:
                check.state = "blocked"
                check.reason = ("Blocked: db checks require ASTA service sidecar(s) "
                    + ", ".join(missing) + "; re-plan with "
                    + " ".join(f"--service-sidecar {m}" for m in missing))
                continue
            refs = sorted({str(s["credential_reference"]) for s in specs if s.get("credential_reference")}
                | {str(persona["credential_reference"]) for s in specs
                   for persona in (s.get("personas") or []) if persona.get("credential_reference")})
            if len(refs) > 1:
                check.state = "blocked"
                check.reason = ("Blocked: one M5d check group supports one credential_reference "
                    f"(persona headers may carry non-secret identity), got {len(refs)}; split spec files.")
                continue
            total_timeout = int(min(900, sum(float(s.get("timeout_seconds", 60)) for s in specs) + 60))
            limits_dict = _limits_from_manifest(M5D_ADAPTER_MANIFEST, timeout_override=total_timeout)
            check.target = target_url
            check.limits = dict(limits_dict)
            spec_payload = {
                "schema_version": "1.0", "adapter_id": "m5d_adapter",
                "adapter_version": "1.0.0", "capability_id": check.capability_id,
                "tool_name": "asta-m5d-worker",
                "tool_versions": {"python": M5D_ADAPTER_MANIFEST.supported_runtime},
                "command_argv": ["python", "-m", "asta.worker.m5d_worker",
                                 "--input", "/workspace/outputs/api_input.json"],
                "source_path": resolved_source, "target": target_url,
                "target_url": target_url, "m5d_kind": kind, "checks": specs,
                "spec_files": list(payload.get("files") or []),
                "credential_reference": refs[0] if refs else None,
                "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
                "network_policy": {"enabled": True, "allowed_targets": allowed_targets,
                    "allowed_hosts": [], "allow_dns": True,
                    "allow_private_targets": True, "allow_loopback_targets": False},
                "limits": limits_dict, "expectation_source": "user_criteria",
                "evidence_requirements": ["adapter_output", "request_response_evidence"],
            }
            if sidecar_cfg.get("enabled"):
                spec_payload["sidecar"] = sidecar_cfg
            bound = sorted(set(service_sidecars) | required)
            if bound:
                spec_payload["service_sidecars"] = bound
            check.execution_spec = spec_payload
            continue

        if check.adapter_id in {"protocol_adapter", "async_adapter"}:
            if check.state != "included":
                continue
            from asta.adapters.protocol_adapter import (
                ASYNC_ADAPTER_MANIFEST,
                PROTOCOL_ADAPTER_MANIFEST,
            )
            from asta.protocols.models import (
                PROTOCOL_CAPABILITY_IDS,
                AsyncCheckSpec,
            )

            is_async = check.adapter_id == "async_adapter"
            manifest = ASYNC_ADAPTER_MANIFEST if is_async else PROTOCOL_ADAPTER_MANIFEST
            payload = authorization_manifest.get(
                "async_checks" if is_async else "protocol"
            ) or {}
            all_specs = list(payload.get("checks") or [])
            if is_async:
                specs = all_specs
            else:
                proto = next(
                    (k for k, v in PROTOCOL_CAPABILITY_IDS.items()
                     if v == check.capability_id),
                    None,
                )
                specs = [sp for sp in all_specs if sp.get("protocol") == proto]
            if not specs:
                check.state = "excluded"
                check.reason = (
                    "Excluded: no approved "
                    + ("async" if is_async else str(proto))
                    + " spec checks in this plan"
                )
                continue
            target_url = api.get("target_url")
            allowed_targets = list(api.get("allowed_targets") or [])
            # Async checks that only talk to ASTA sidecars still need the
            # shared internal network; the sidecar origin is the target.
            if not target_url and sidecar_cfg.get("enabled"):
                port = int(sidecar_cfg.get("port", 8000) or 8000)
                origin = "http://sidecar" if port == 80 else f"http://sidecar:{port}"
                target_url = f"{origin}/"
                allowed_targets = [origin]
            if not target_url or not allowed_targets:
                check.state = "blocked"
                check.reason = (
                    "Blocked: protocol/async checks require an explicitly "
                    "configured and approved target URL or app sidecar "
                    "(--sidecar --start-cmd ... or --target-url ...)."
                )
                continue
            required_sidecars: set[str] = set()
            if is_async:
                for sp in specs:
                    required_sidecars.update(
                        AsyncCheckSpec.model_validate(sp).required_sidecars
                    )
                missing = sorted(required_sidecars - set(service_sidecars))
                if missing:
                    check.state = "blocked"
                    check.reason = (
                        "Blocked: async checks require ASTA service "
                        f"sidecar(s) {', '.join(missing)}; re-plan with "
                        + " ".join(f"--service-sidecar {m}" for m in missing)
                        + " (external brokers are rejected)."
                    )
                    continue
            total_timeout = int(
                min(900, sum(float(sp.get("timeout_seconds", 30)) for sp in specs) + 30)
            )
            limits_dict = _limits_from_manifest(manifest, timeout_override=total_timeout)
            credential_refs = sorted({
                str(sp["credential_reference"]) for sp in specs
                if sp.get("credential_reference")
            })
            if len(credential_refs) > 1:
                check.state = "blocked"
                check.reason = (
                    "Blocked: one protocol/async check group supports one "
                    f"credential_reference, got {len(credential_refs)}; "
                    "split spec files per credential."
                )
                continue
            check.target = target_url
            check.limits = dict(limits_dict)
            spec_payload = {
                "schema_version": "1.0",
                "adapter_id": manifest.adapter_id,
                "adapter_version": manifest.adapter_version,
                "capability_id": check.capability_id,
                "tool_name": manifest.tool_name,
                "tool_versions": {"python": manifest.supported_runtime},
                "command_argv": [
                    "python", "-m", "asta.worker.protocol_worker",
                    "--input", "/workspace/outputs/api_input.json",
                ],
                "source_path": resolved_source,
                "target": target_url,
                "target_url": target_url,
                "protocol_checks": [] if is_async else specs,
                "async_checks": specs if is_async else [],
                "spec_files": list(payload.get("files") or []),
                "bound_files": _bound_protocol_files(source_path, specs),
                "credential_reference": (
                    credential_refs[0] if credential_refs
                    else api.get("credential_reference")
                ),
                "credential_settings": {
                    "header": api.get("credential_header", "Authorization"),
                    "prefix": api.get("credential_prefix", "Bearer "),
                },
                "network_policy": {
                    "enabled": True,
                    "allowed_targets": allowed_targets,
                    "allowed_hosts": list(api.get("allowed_hosts") or []),
                    "allow_dns": True,
                    "allow_private_targets": bool(
                        api.get("allow_private_targets", False)
                        or sidecar_cfg.get("enabled")
                    ),
                    "allow_loopback_targets": bool(
                        api.get("allow_loopback_targets", False)
                    ),
                },
                "limits": limits_dict,
                "expectation_source": "user_criteria",
                "evidence_requirements": [
                    "adapter_output", "request_response_evidence",
                ],
            }
            if sidecar_cfg.get("enabled"):
                spec_payload["sidecar"] = sidecar_cfg
            bound_sidecars = sorted(set(service_sidecars) | required_sidecars)
            if bound_sidecars:
                spec_payload["service_sidecars"] = bound_sidecars
            check.execution_spec = spec_payload
            continue

        if check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}:
            if check.state != "included":
                continue
            manifest = (
                SCHEMATHESIS_ADAPTER_MANIFEST
                if check.adapter_id == "schemathesis_adapter"
                else HTTPX_ADAPTER_MANIFEST
            )
            target_url = api.get("target_url")
            allowed_targets = list(api.get("allowed_targets") or [])
            if not target_url or not allowed_targets:
                check.state = "blocked"
                check.reason = (
                    "Blocked: API checks require an explicitly configured and approved target URL."
                )
                continue
            if check.adapter_id == "schemathesis_adapter" and not api.get("openapi_spec"):
                check.state = "blocked"
                check.reason = (
                    "Blocked: Schemathesis requires an OpenAPI specification inside the project source."
                )
                continue
            if (authorization_manifest.get("auth_session") or {}).get("mode") == "storage_state":
                check.state = "blocked"
                check.reason = (
                    "Blocked: storage_state auth sessions apply to Playwright checks; "
                    "API checks require header_token or token_exchange."
                )
                continue
            if check.adapter_id == "httpx_adapter" and not api.get("assertions"):
                check.state = "not_applicable"
                check.reason = "Not applicable: no HTTPX API assertions are configured."
                continue

            limits_dict = _limits_from_manifest(manifest)
            check.target = target_url
            check.limits = dict(limits_dict)
            spec_payload: dict[str, Any] = {
                "schema_version": "1.0",
                "adapter_id": manifest.adapter_id,
                "adapter_version": manifest.adapter_version,
                "tool_name": manifest.tool_name,
                "tool_versions": {
                    manifest.tool_name: manifest.tool_version,
                    "httpx": "0.28.1",
                    "python": manifest.supported_runtime,
                },
                "command_argv": [
                    "python",
                    "-m",
                    "asta.worker.api_worker",
                    "--input",
                    "/workspace/outputs/api_input.json",
                ],
                "source_path": resolved_source,
                "target": target_url,
                "target_url": target_url,
                "openapi_spec": api.get("openapi_spec"),
                "openapi_cached_file": api.get("openapi_cached_file"),
                "openapi_sha256": api.get("openapi_sha256"),
                "assertions": (
                    api.get("assertions", []) if check.adapter_id == "httpx_adapter" else []
                ),
                "max_operations": api.get("max_operations", 20),
                "credential_reference": api.get("credential_reference"),
                "credential_settings": {
                    "header": api.get("credential_header", "Authorization"),
                    "prefix": api.get("credential_prefix", "Bearer "),
                },
                "network_policy": {
                    "enabled": True,
                    "allowed_targets": allowed_targets,
                    "allowed_hosts": list(api.get("allowed_hosts") or []),
                    "allow_dns": True,
                    "allow_private_targets": bool(api.get("allow_private_targets", False)),
                    "allow_loopback_targets": bool(api.get("allow_loopback_targets", False)),
                },
                "limits": limits_dict,
                "expectation_source": (
                    "formal_specification"
                    if check.adapter_id == "schemathesis_adapter"
                    else "user_criteria"
                ),
                "evidence_requirements": ["adapter_output", "request_response_evidence"],
            }
            _auth = authorization_manifest.get("auth_session")
            if isinstance(_auth, dict) and _auth.get("mode"):
                spec_payload["auth_session"] = dict(_auth)
                if _auth.get("credential_reference"):
                    spec_payload["credential_reference"] = _auth["credential_reference"]
                spec_payload["credential_settings"] = {
                    "header": _auth.get("header", "Authorization"),
                    "prefix": _auth.get("prefix", "Bearer "),
                }
            if sidecar_cfg.get("enabled"):
                spec_payload["sidecar"] = sidecar_cfg
            if service_sidecars:
                spec_payload["service_sidecars"] = service_sidecars
            check.execution_spec = spec_payload
            continue

        if check.adapter_id == "pytest_adapter":
            expected_py_types = {
                "pytest_unit": {"unit", "acceptance", "requirement_oracle", "pytest_unit"},
                "pytest_integration": {"integration", "pytest_integration"},
                "pytest_regression": {"regression", "pytest_regression"},
                "pytest_system": {"system", "pytest_system"},
            }.get(check.capability_id, {"unit", check.capability_id})
            draft_binding = authorization_manifest.get("draft_binding")
            draft_py_paths: list[str] = []
            if draft_binding:
                draft_py_paths = [
                    f"/workspace/drafts/{f['path']}"
                    for f in draft_binding.get("files", [])
                    if f.get("stack", "").lower() == "python"
                    and f.get("test_type", "unit").lower() in expected_py_types
                    and f["path"].endswith(".py")
                ]
            if check.capability_id in selector_plan:
                sel_info = selector_plan[check.capability_id]
                if sel_info.get("unsupported_reason"):
                    if not draft_py_paths:
                        check.state = "unsupported"
                        check.reason = sel_info["unsupported_reason"]
                        continue
                    selectors = []
                    ignore_paths = []
                else:
                    selectors = list(sel_info.get("selectors", []))
                    ignore_paths = list(sel_info.get("ignore_paths", []))
                    if draft_py_paths and selectors == ["."]:
                        import os

                        from asta.planner_selectors import IGNORED_DIRS

                        has_repo_py_tests = False
                        for _cur_root, dirs, files in os.walk(source_path):
                            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
                            if any(
                                fn.endswith(".py")
                                and (fn.startswith("test_") or fn.endswith("_test.py"))
                                for fn in files
                            ):
                                has_repo_py_tests = True
                                break
                        if not has_repo_py_tests:
                            selectors = []
            else:
                selectors = (
                    ["tests/integration"]
                    if check.capability_id == "pytest_integration"
                    else ["tests"]
                )
                ignore_paths = []

            if check.state != "included":
                continue

            pytest_scoping_spec = None
            # G4 step 6: regression selection binds exact selected
            # generated nodes into pytest_unit (changed-since scoping
            # alone would skip generated binding and could run
            # unselected cases via directory/file selectors).
            _tc_payload = authorization_manifest.get("test_cases") or {}
            _regression = _tc_payload.get("regression")
            regression_bound = False
            regression_nodes: list[str] = []
            regression_files: list[str] = []
            if (
                isinstance(_regression, dict)
                and check.capability_id == "pytest_unit"
                and not _regression.get("uncertain")
            ):
                _gen_map = _tc_payload.get("generated") or {}
                _selected = {
                    str(cid)
                    for cid in _regression.get("selected_case_ids") or []
                }
                _all_gen_files = {
                    str(g.get("file") or "")
                    for g in _gen_map.values() if isinstance(g, dict)
                }
                for _cid in sorted(_gen_map):
                    _g = _gen_map[_cid]
                    if (
                        _cid not in _selected
                        or not isinstance(_g, dict)
                        or _g.get("status") != "applied"
                    ):
                        continue
                    _file = str(_g.get("file") or "")
                    if not _file or not (
                        source_path / Path(*_file.split("/"))
                    ).is_file():
                        continue
                    regression_nodes.append(str(_g.get("node_id") or _file))
                    if _file not in regression_files:
                        regression_files.append(_file)
                _impacted_existing = sorted(
                    f for f in (
                        getattr(changed_mapping, "impacted_files", None)
                        or _regression.get("impacted_files") or []
                    )
                    if f.endswith(".py") and f not in _all_gen_files
                    and (source_path / Path(*f.split("/"))).is_file()
                )
                selectors = list(dict.fromkeys(
                    [*regression_nodes, *_impacted_existing]))
                ignore_paths = []
                pytest_scoping_spec = _changed_since_spec(
                    "regression", _impacted_existing)
                regression_bound = True
                if not selectors and not draft_py_paths:
                    check.state = "excluded"
                    check.reason = (
                        "Regression selection: no selected generated "
                        "cases or impacted tests to execute for changes "
                        f"since {_regression.get('changed_since')}."
                    )
                    check.execution_spec = {
                        **(
                            {"changed_since": pytest_scoping_spec}
                            if pytest_scoping_spec else {}
                        ),
                        "regression": {
                            "selected_case_ids": sorted(_selected),
                            "generated_case_nodes": [],
                        },
                    }
                    continue
            if scoping_active and not regression_bound:
                if scoping_uncertain:
                    pytest_scoping_spec = _changed_since_spec(
                        "uncertain_fallback", list(changed_mapping.impacted_files)
                    )
                else:
                    expanded = expand_pytest_selectors(source_path, selectors, ignore_paths)
                    impacted_py = sorted(
                        f
                        for f in changed_mapping.impacted_files
                        if f.endswith(".py") and f in expanded
                    )
                    if not impacted_py and not draft_py_paths:
                        _exclude_unimpacted(check, _changed_since_spec("impacted", impacted_py))
                        continue
                    selectors = impacted_py
                    ignore_paths = []
                    pytest_scoping_spec = _changed_since_spec("impacted", impacted_py)
            elif changed_result is not None and full_suite:
                pytest_scoping_spec = _changed_since_spec(
                    "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                )

            # G3: bind applied generated files into the pytest unit
            # check selectors (exact files, deduped, hash-bound via
            # plan provenance test_cases.generated).
            generated_nodes: list[str] = list(regression_nodes)
            generated_files: list[str] = list(regression_files)
            if (
                check.capability_id == "pytest_unit"
                and not regression_bound
                and (
                    not scoping_active
                    or (
                        isinstance(_regression, dict)
                        and _regression.get("uncertain")
                    )
                )
            ):
                _gen_map = (
                    (authorization_manifest.get("test_cases") or {})
                    .get("generated") or {}
                )
                for _cid in sorted(_gen_map):
                    _g = _gen_map[_cid]
                    if not isinstance(_g, dict) or _g.get("status") != "applied":
                        continue
                    _file = str(_g.get("file") or "")
                    if not _file:
                        continue
                    if not (source_path / Path(*_file.split("/"))).is_file():
                        # Applied branch not checked out / deleted:
                        # never bind a selector that does not exist
                        # (it would block the whole run).
                        continue
                    generated_nodes.append(str(_g.get("node_id") or _file))
                    if _file not in generated_files:
                        generated_files.append(_file)
                    covered = any(
                        sel in {".", _file}
                        or _file.startswith(sel.rstrip("/") + "/")
                        for sel in selectors
                    )
                    if not covered:
                        selectors.append(_file)

            candidate_level = {
                "pytest_unit": "unit",
                "pytest_integration": "integration",
                "pytest_regression": "regression",
                "pytest_system": "system",
            }.get(check.capability_id)

            test_level = (
                candidate_level
                if candidate_level and selectors_use_marker(source_path, selectors, candidate_level)
                else None
            )
            if test_level and generated_files and not all(
                selectors_use_marker(source_path, [gen_file], test_level)
                for gen_file in generated_files
            ):
                # A generated file without the marker (applied before
                # codegen emitted pytestmark) would be deselected by
                # `-m <level>` and its cases silently not executed.
                # Selectors are exact files, so drop the marker filter
                # and run everything selected instead.
                test_level = None

            limits_dict = _limits_from_manifest(PYTEST_ADAPTER_MANIFEST, timeout_ceiling)
            container_draft_selectors = draft_py_paths
            command_argv = adapter.build_command(
                selectors=selectors,
                ignore_paths=ignore_paths,
                test_level=test_level,
                draft_selectors=container_draft_selectors,
            )
            check.limits = dict(limits_dict)
            spec_payload = {
                "schema_version": "1.0",
                "adapter_id": PYTEST_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": PYTEST_ADAPTER_MANIFEST.adapter_version,
                "tool_name": PYTEST_ADAPTER_MANIFEST.tool_name,
                "tool_versions": {
                    "pytest": PYTEST_ADAPTER_MANIFEST.tool_version,
                    "python": PYTEST_ADAPTER_MANIFEST.supported_runtime,
                },
                "command_argv": command_argv,
                "selectors": selectors + container_draft_selectors,
                **(
                    {
                        "draft_dir": draft_binding["draft_dir"],
                        "draft_file_hashes": draft_binding["draft_file_hashes"],
                        "draft_bundle_sha256": draft_binding["draft_bundle_sha256"],
                    }
                    if draft_binding and container_draft_selectors
                    else {}
                ),
                "ignore_paths": ignore_paths,
                **(
                    {"generated_case_nodes": generated_nodes}
                    if generated_nodes else {}
                ),
                "source_path": resolved_source,
                "target": check.target or "local",
                "network_policy": {
                    "enabled": False,
                    "allowed_hosts": [],
                    "allow_dns": False,
                },
                "limits": limits_dict,
                "expectation_source": "ai_draft_human_approved" if draft_binding and container_draft_selectors else "existing_test",
                "evidence_requirements": [
                    "exit_code",
                    "stdout",
                    "stderr",
                    "junit_xml",
                    "pytest_version",
                ],
            }
            if service_sidecars and check.capability_id in {"pytest_integration", "pytest_system"}:
                spec_payload["service_sidecars"] = service_sidecars
            if sidecar_cfg.get("enabled") and check.capability_id == "pytest_system":
                spec_payload["sidecar"] = sidecar_cfg
            if pytest_scoping_spec is not None:
                spec_payload["changed_since"] = pytest_scoping_spec
            if isinstance(_regression, dict) and (
                check.capability_id == "pytest_unit"
            ):
                spec_payload["regression"] = {
                    "changed_since": _regression.get("changed_since"),
                    "uncertain": bool(_regression.get("uncertain")),
                    "selected_case_ids": list(
                        _regression.get("selected_case_ids") or []),
                    "generated_case_nodes": list(generated_nodes),
                }
            check.execution_spec = spec_payload
            continue

        if check.adapter_id == "mutmut_adapter":
            if check.state != "included":
                continue
            from asta.adapters.mutation_adapter import (
                MUTATION_OUTPUT_PATH,
                MUTATION_WORKER_ARGV,
            )
            from asta.adapters.mutmut_adapter import MUTMUT_ADAPTER_MANIFEST
            from asta.mutation.models import MutationConfig

            raw_mutation = authorization_manifest.get("mutation") or {}
            try:
                mutation_config = MutationConfig.model_validate(raw_mutation)
            except Exception as exc:
                check.state = "blocked"
                check.reason = f"Blocked: invalid mutation config in plan: {exc}"
                continue
            target_paths = mutation_config.targets_for("mutmut")
            if not target_paths:
                check.state = "not_applicable"
                check.reason = (
                    "Not applicable: no Python source files in mutation scope "
                    "(see --mutation-paths)"
                )
                continue
            # Killing suite = the approved pytest selectors (unit first,
            # then integration), stripped to files/dirs for mutmut.
            test_paths: list[str] = []
            marker: str | None = None
            for cap_id in ("pytest_unit", "pytest_integration"):
                for other in checks:
                    if other.capability_id != cap_id:
                        continue
                    spec = other.execution_spec or {}
                    for selector in spec.get("selectors") or []:
                        clean = str(selector).split("::", 1)[0]
                        if (
                            clean and clean != "."
                            and not clean.startswith("/workspace/")
                            and clean not in test_paths
                            and (source_path / Path(*clean.split("/"))).exists()
                        ):
                            test_paths.append(clean)
                    argv = list(spec.get("command_argv") or [])
                    if marker is None:
                        marker = pytest_marker_from_argv(argv)
            if not test_paths:
                for info in selector_plan.values():
                    for selector in info.get("selectors") or []:
                        clean = str(selector).split("::", 1)[0]
                        if (
                            clean and clean != "."
                            and clean not in test_paths
                            and (source_path / Path(*clean.split("/"))).exists()
                        ):
                            test_paths.append(clean)
            if not test_paths:
                from asta.fs_utils import iter_pruned_files

                parents = sorted({
                    p.parent.relative_to(source_path).as_posix()
                    for p in iter_pruned_files(
                        source_path, ("test_*.py", "*_test.py")
                    )
                })
                test_paths = [p for p in parents if p != "."][:10] or ["."]
            limits_dict = _limits_from_manifest(
                MUTMUT_ADAPTER_MANIFEST,
                timeout_override=mutation_config.timeout_seconds,
            )
            check.limits = dict(limits_dict)
            check.tool_versions = {
                "mutmut": MUTMUT_ADAPTER_MANIFEST.tool_version
            }
            mutation_input = {
                "tool": "mutmut",
                "config": mutation_config.model_dump(),
                "target_paths": target_paths,
                "test_paths": test_paths,
                "marker": marker,
                "max_mutants": mutation_config.max_mutants,
                "timeout_seconds": mutation_config.timeout_seconds,
                "per_mutant_timeout_seconds": (
                    mutation_config.per_mutant_timeout_seconds
                ),
            }
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": MUTMUT_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": MUTMUT_ADAPTER_MANIFEST.adapter_version,
                "tool_name": "mutmut",
                "tool": "mutmut",
                "tool_versions": {
                    "mutmut": MUTMUT_ADAPTER_MANIFEST.tool_version,
                    "python": MUTMUT_ADAPTER_MANIFEST.supported_runtime,
                },
                "command_argv": list(MUTATION_WORKER_ARGV),
                "selectors": list(test_paths),
                "target_paths": list(target_paths),
                "test_paths": list(test_paths),
                "mutation": mutation_config.model_dump(),
                "mutation_input": mutation_input,
                "source_path": resolved_source,
                "target": "local",
                "output_path": MUTATION_OUTPUT_PATH,
                "network_policy": {
                    "enabled": False, "allowed_hosts": [], "allow_dns": False,
                },
                "limits": limits_dict,
                "expectation_source": "defined_universal_check",
                "evidence_requirements": [
                    "exit_code", "stdout", "stderr", "mutation_report",
                ],
            }
            continue

        if check.adapter_id == "stryker_adapter":
            if check.state != "included":
                continue
            from asta.adapters.mutation_adapter import (
                MUTATION_OUTPUT_PATH,
                MUTATION_WORKER_ARGV,
            )
            from asta.adapters.stryker_adapter import STRYKER_ADAPTER_MANIFEST
            from asta.mutation.models import MutationConfig
            from asta.worker.stryker_worker import NOT_VERIFIED_LABEL

            raw_mutation = authorization_manifest.get("mutation") or {}
            try:
                mutation_config = MutationConfig.model_validate(raw_mutation)
            except Exception as exc:
                check.state = "blocked"
                check.reason = f"Blocked: invalid mutation config in plan: {exc}"
                continue
            target_paths = mutation_config.targets_for("stryker")
            if not target_paths:
                check.state = "not_applicable"
                check.reason = (
                    "Not applicable: no JS/TS source files in mutation scope "
                    "(see --mutation-paths)"
                )
                continue
            pkg_rel, js_runner, js_selectors, _js_ignores = resolve_js_selectors(
                source_path,
                integration=(check.test_type == "integration"),
            )
            package_dir = pkg_rel or "."
            # Killing suite selectors are package-relative from
            # resolve_js_selectors; store project-relative test paths.
            prefix = "" if package_dir == "." else package_dir + "/"
            test_paths = sorted({prefix + sel for sel in js_selectors})
            if not test_paths:
                check.state = "unsupported"
                check.reason = (
                    "No Jest/Vitest test files found for Stryker mutation; "
                    "mutation score not measured"
                )
                continue
            limits_dict = _limits_from_manifest(
                STRYKER_ADAPTER_MANIFEST,
                timeout_override=mutation_config.timeout_seconds,
            )
            check.limits = dict(limits_dict)
            check.tool_versions = {
                "stryker": STRYKER_ADAPTER_MANIFEST.tool_version
            }
            mutation_input = {
                "tool": "stryker",
                "config": mutation_config.model_dump(),
                "target_paths": target_paths,
                "test_paths": test_paths,
                "test_runner": js_runner,
                "package_dir": package_dir,
                "max_mutants": mutation_config.max_mutants,
                "timeout_seconds": mutation_config.timeout_seconds,
                "per_mutant_timeout_seconds": (
                    mutation_config.per_mutant_timeout_seconds
                ),
            }
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": STRYKER_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": STRYKER_ADAPTER_MANIFEST.adapter_version,
                "tool_name": "stryker",
                "tool": "stryker",
                "tool_versions": {
                    "stryker": STRYKER_ADAPTER_MANIFEST.tool_version,
                    "node": STRYKER_ADAPTER_MANIFEST.supported_runtime,
                },
                "command_argv": list(MUTATION_WORKER_ARGV),
                "selectors": sorted(js_selectors),
                "target_paths": list(target_paths),
                "test_paths": list(test_paths),
                "test_runner": js_runner,
                "package_dir": package_dir,
                "verified_live": False,
                "verification_label": NOT_VERIFIED_LABEL,
                "mutation": mutation_config.model_dump(),
                "mutation_input": mutation_input,
                "source_path": resolved_source,
                "target": "local",
                "output_path": MUTATION_OUTPUT_PATH,
                "network_policy": {
                    "enabled": False, "allowed_hosts": [], "allow_dns": False,
                },
                "limits": limits_dict,
                "expectation_source": "defined_universal_check",
                "evidence_requirements": [
                    "exit_code", "stdout", "stderr", "mutation_report",
                ],
            }
            continue

        if check.adapter_id == "security_adapter":
            if check.state != "included":
                continue
            tool = next(
                (t for t, cap in TOOL_CAPABILITY.items() if cap == check.capability_id),
                None,
            )
            if tool is None:
                check.state = "unsupported"
                check.reason = f"No security tool bound for capability '{check.capability_id}'."
                continue
            enabled_tools = authorization_manifest.get("security_tools")
            if enabled_tools is not None and tool not in enabled_tools:
                check.state = "excluded"
                check.reason = (
                    f"Security tool '{tool}' not enabled in [security].tools configuration."
                )
                continue

            # Discover requirements.txt and lockfiles in project root and direct subprojects
            def _find_lockfiles(root: Path, names: tuple[str, ...]) -> list[Path]:
                found = []
                # Check root directory
                for name in names:
                    path = root / name
                    if path.is_file():
                        found.append(path)
                # Check direct subdirectories
                for child in root.iterdir():
                    if child.is_dir() and not child.name.startswith("."):
                        for name in names:
                            path = child / name
                            if path.is_file():
                                found.append(path)
                return found

            if tool == "pip-audit":
                req_paths = sorted(
                    list(source_path.glob("*/requirements.txt"))
                    + ([source_path / "requirements.txt"] if (source_path / "requirements.txt").exists() else [])
                )
                if not req_paths:
                    check.state = "not_applicable"
                    check.reason = "Not applicable: pip-audit requires requirements.txt in project or subproject."
                    continue
                requirement_path = req_paths[0].relative_to(source_path).as_posix()
            elif tool == "osv-scanner":
                lockfile_names = (
                    "package-lock.json",
                    "yarn.lock",
                    "pnpm-lock.yaml",
                    "go.sum",
                    "poetry.lock",
                    "Pipfile.lock",
                    "Cargo.lock",
                )
                lock_paths = _find_lockfiles(source_path, lockfile_names)
                if not lock_paths:
                    check.state = "not_applicable"
                    check.reason = (
                        "Not applicable: osv-scanner requires a supported lockfile "
                        "(package-lock.json, yarn.lock, go.sum, poetry.lock, ...)."
                    )
                    continue
                requirement_path = lock_paths[0].relative_to(source_path).as_posix()
            else:
                requirement_path = "."
            sec_adapter = SecurityAdapter(SECURITY_ADAPTER_MANIFEST)
            limits_dict = _limits_from_manifest(
                SECURITY_ADAPTER_MANIFEST,
                min(timeout_ceiling, SECURITY_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            check.limits = dict(limits_dict)
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": SECURITY_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": SECURITY_ADAPTER_MANIFEST.adapter_version,
                "tool_name": "security",
                "tool": tool,
                "tool_versions": {tool: SECURITY_ADAPTER_MANIFEST.tool_version},
                "requirement_path": requirement_path,
                "command_argv": sec_adapter.build_command(
                    tool=tool, requirement_path=requirement_path
                ),
                "selectors": ["."],
                "ignore_paths": [],
                "source_path": resolved_source,
                "target": "local",
                "output_path": sec_adapter.output_path_for(tool),
                "fail_on_severity": str(
                    authorization_manifest.get("security_fail_on_severity") or "high"
                ),
                "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                "limits": limits_dict,
                "expectation_source": "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr", "scan_report"],
            }
            continue

        if check.state != "included":
            continue

        if check.adapter_id == "jest_adapter":
            expected_js_types = (
                {"integration", "jest_integration"}
                if check.capability_id == "jest_integration"
                else {"unit", "acceptance", "requirement_oracle", "jest_unit"}
            )
            draft_binding = authorization_manifest.get("draft_binding")
            draft_js_paths: list[str] = []
            if draft_binding:
                draft_js_paths = [
                    f"/workspace/drafts/{f['path']}"
                    for f in draft_binding.get("files", [])
                    if f.get("stack", "").lower() in ("javascript", "typescript")
                    and f.get("test_type", "unit").lower() in expected_js_types
                    and f["path"].endswith(
                        (".test.ts", ".test.tsx", ".test.js", ".test.jsx", ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx")
                    )
                ]
            pkg_rel, js_runner, js_selectors, js_ignores = resolve_js_selectors(
                source_path, integration=(check.capability_id == "jest_integration")
            )
            if not js_selectors and not draft_js_paths:
                check.state = "unsupported"
                check.reason = "No non-overlapping Jest/Vitest selectors found."
                continue
            jest_scoping_spec = None
            if scoping_active and not scoping_uncertain:
                def _to_pkg_rel(rel: str, _pkg_rel: str = pkg_rel) -> str | None:
                    if _pkg_rel in {"", "."}:
                        return rel
                    prefix = f"{_pkg_rel}/"
                    return rel[len(prefix) :] if rel.startswith(prefix) else None

                impacted_js = sorted(
                    r
                    for r in (_to_pkg_rel(f) for f in changed_mapping.impacted_files)
                    if r is not None and r in js_selectors
                )
                if not impacted_js and not draft_js_paths:
                    _exclude_unimpacted(check, _changed_since_spec("impacted", impacted_js))
                    continue
                js_selectors = impacted_js
                jest_scoping_spec = _changed_since_spec("impacted", impacted_js)
            elif scoping_active and scoping_uncertain:
                jest_scoping_spec = _changed_since_spec(
                    "uncertain_fallback", list(changed_mapping.impacted_files)
                )
            elif changed_result is not None and full_suite:
                jest_scoping_spec = _changed_since_spec(
                    "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                )
            js_adapter = JestAdapter(JEST_ADAPTER_MANIFEST)
            js_coverage = (
                js_coverage_supported(source_path, pkg_rel) if js_runner == "vitest" else True
            )
            limits_dict = _limits_from_manifest(
                JEST_ADAPTER_MANIFEST,
                min(timeout_ceiling, JEST_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            workdir = "/workspace/source" if pkg_rel in {"", "."} else f"/workspace/source/{pkg_rel}"
            container_draft_selectors = draft_js_paths
            effective_selectors = list(js_selectors)
            check.limits = dict(limits_dict)
            spec_payload = {
                "schema_version": "1.0",
                "adapter_id": JEST_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": JEST_ADAPTER_MANIFEST.adapter_version,
                "tool_name": js_runner,
                "runner": js_runner,
                "tool_versions": {js_runner: JEST_ADAPTER_MANIFEST.tool_version},
                "command_argv": js_adapter.build_command(
                    selectors=effective_selectors,
                    ignore_paths=js_ignores,
                    runner=js_runner,
                    coverage=js_coverage,
                    draft_selectors=container_draft_selectors,
                ),
                "selectors": effective_selectors + container_draft_selectors,
                **(
                    {
                        "draft_dir": draft_binding["draft_dir"],
                        "draft_file_hashes": draft_binding["draft_file_hashes"],
                        "draft_bundle_sha256": draft_binding["draft_bundle_sha256"],
                    }
                    if draft_binding and container_draft_selectors
                    else {}
                ),
                "ignore_paths": js_ignores,
                "workdir": workdir,
                "package_dir": pkg_rel or ".",
                "source_path": resolved_source,
                "target": check.target or "local",
                "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                "limits": limits_dict,
                "expectation_source": "ai_draft_human_approved" if draft_binding and container_draft_selectors else "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
            }
            if service_sidecars and check.capability_id == "jest_integration":
                spec_payload["service_sidecars"] = service_sidecars
            if jest_scoping_spec is not None:
                spec_payload["changed_since"] = jest_scoping_spec
            check.execution_spec = spec_payload
            continue

        if check.adapter_id == "go_test_adapter":
            go_rel = resolve_subproject_dir(source_path, ("go.mod",))
            go_selectors = ["./..."]
            go_scoping_spec = None
            if scoping_active and not scoping_uncertain:
                go_dirs = sorted(
                    {
                        str(Path(f).parent.as_posix())
                        for f in changed_mapping.impacted_files
                        if f.endswith("_test.go")
                    }
                )
                rel_dirs = []
                for d in go_dirs:
                    if go_rel in {"", "."}:
                        rel_dirs.append(d)
                    elif d == go_rel or d.startswith(f"{go_rel}/"):
                        rel_dirs.append(d[len(go_rel) + 1 :] if d != go_rel else ".")
                go_selectors = sorted(
                    {"./..." if d in {".", ""} else f"./{d}/..." for d in rel_dirs}
                )
                if not go_selectors:
                    _exclude_unimpacted(check, _changed_since_spec("impacted", []))
                    continue
                go_scoping_spec = _changed_since_spec("impacted", list(changed_mapping.impacted_files))
            elif scoping_active and scoping_uncertain:
                go_scoping_spec = _changed_since_spec(
                    "uncertain_fallback", list(changed_mapping.impacted_files)
                )
            elif changed_result is not None and full_suite:
                go_scoping_spec = _changed_since_spec(
                    "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                )
            go_adapter = GoTestAdapter(GOTEST_ADAPTER_MANIFEST)
            limits_dict = _limits_from_manifest(
                GOTEST_ADAPTER_MANIFEST,
                min(timeout_ceiling, GOTEST_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            workdir = "/workspace/source" if go_rel in {"", "."} else f"/workspace/source/{go_rel}"
            check.limits = dict(limits_dict)
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": GOTEST_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": GOTEST_ADAPTER_MANIFEST.adapter_version,
                "tool_name": GOTEST_ADAPTER_MANIFEST.tool_name,
                "tool_versions": {"go": GOTEST_ADAPTER_MANIFEST.tool_version},
                "command_argv": go_adapter.build_command(selectors=go_selectors),
                "selectors": go_selectors,
                **({"changed_since": go_scoping_spec} if go_scoping_spec else {}),
                "ignore_paths": [],
                "workdir": workdir,
                "package_dir": go_rel or ".",
                "source_path": resolved_source,
                "target": check.target or "local",
                "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                "limits": limits_dict,
                "expectation_source": "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr"],
            }
            continue

        if check.adapter_id == "junit_adapter":
            java_rel = resolve_subproject_dir(
                source_path, ("pom.xml", "build.gradle", "build.gradle.kts")
            )
            java_dir = source_path if java_rel in {"", "."} else source_path / java_rel
            java_tool = "mvn"
            if not (java_dir / "pom.xml").is_file() and (
                (java_dir / "build.gradle").is_file() or (java_dir / "build.gradle.kts").is_file()
            ):
                java_tool = "gradle"
            java_adapter = JUnitAdapter(JUNIT_ADAPTER_MANIFEST)
            limits_dict = _limits_from_manifest(
                JUNIT_ADAPTER_MANIFEST,
                min(timeout_ceiling, JUNIT_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            workdir = "/workspace/source" if java_rel in {"", "."} else f"/workspace/source/{java_rel}"
            check.limits = dict(limits_dict)
            java_argv = java_adapter.build_command(selectors=["."], build_tool=java_tool)
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": JUNIT_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": JUNIT_ADAPTER_MANIFEST.adapter_version,
                "tool_name": JUNIT_ADAPTER_MANIFEST.tool_name,
                "tool_versions": {"junit": JUNIT_ADAPTER_MANIFEST.tool_version},
                "command_argv": java_argv,
                "selectors": ["."],
                **(
                    {
                        "changed_since": _changed_since_spec(
                            "full_suite" if full_suite else "uncertain_fallback",
                            list(getattr(changed_mapping, "impacted_files", []) or []),
                        )
                    }
                    if changed_result is not None
                    else {}
                ),
                "ignore_paths": [],
                "workdir": workdir,
                "package_dir": java_rel or ".",
                "source_path": resolved_source,
                "target": check.target or "local",
                "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                "limits": limits_dict,
                "expectation_source": "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
            }
            continue

        if check.adapter_id == "dotnet_test_adapter":
            dotnet_rel = resolve_subproject_dir(source_path, ("*.sln", "*.csproj"))
            dotnet_adapter = DotNetTestAdapter(DOTNET_TEST_ADAPTER_MANIFEST)
            limits_dict = _limits_from_manifest(
                DOTNET_TEST_ADAPTER_MANIFEST,
                min(timeout_ceiling, DOTNET_TEST_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            workdir = (
                "/workspace/source" if dotnet_rel in {"", "."} else f"/workspace/source/{dotnet_rel}"
            )
            check.limits = dict(limits_dict)
            check.execution_spec = {
                "schema_version": "1.0",
                "adapter_id": DOTNET_TEST_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": DOTNET_TEST_ADAPTER_MANIFEST.adapter_version,
                "tool_name": DOTNET_TEST_ADAPTER_MANIFEST.tool_name,
                "tool_versions": {"dotnet": DOTNET_TEST_ADAPTER_MANIFEST.tool_version},
                "command_argv": dotnet_adapter.build_command(selectors=["."]),
                "selectors": ["."],
                **(
                    {
                        "changed_since": _changed_since_spec(
                            "full_suite" if full_suite else "uncertain_fallback",
                            list(getattr(changed_mapping, "impacted_files", []) or []),
                        )
                    }
                    if changed_result is not None
                    else {}
                ),
                "ignore_paths": [],
                "workdir": workdir,
                "package_dir": dotnet_rel or ".",
                "source_path": resolved_source,
                "target": check.target or "local",
                "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                "limits": limits_dict,
                "expectation_source": "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr", "trx"],
            }
            continue

        if check.adapter_id == "playwright_adapter":
            target_url = api.get("target_url")
            allowed_targets = list(api.get("allowed_targets") or [])
            if not target_url or not allowed_targets:
                check.state = "blocked"
                check.reason = (
                    "Blocked: Playwright checks require --target-url or --sidecar target authorization."
                )
                continue
            pw_rel = resolve_subproject_dir(
                source_path, ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs")
            )
            has_repo_pw = any(
                (source_path / pw_rel / cfg_name).exists()
                for cfg_name in ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs")
            )
            bb_exec = authorization_manifest.get("black_box_execution") or {}
            ws_specs = list(bb_exec.get("workspace_specs") or [])
            pw_adapter = PlaywrightAdapter(PLAYWRIGHT_ADAPTER_MANIFEST)
            _pw_shard = authorization_manifest.get("playwright_shard")
            if _pw_shard is not None:
                try:
                    pw_adapter.build_command(selectors=["."], shard=str(_pw_shard))
                except ManifestValidationError as _shard_exc:
                    check.state = "blocked"
                    check.reason = f"Blocked: invalid Playwright shard '{_pw_shard}': {_shard_exc}"
                    continue

            draft_binding = authorization_manifest.get("draft_binding")
            expected_pw_types = (
                {"accessibility", "playwright_accessibility"}
                if check.capability_id == "playwright_accessibility"
                else {"ui", "e2e", "acceptance", "requirement_oracle", "playwright_ui"}
            )
            draft_specs: list[str] = []
            if draft_binding:
                draft_specs = [
                    f["path"]
                    for f in draft_binding.get("files", [])
                    if f.get("stack", "").lower() == "playwright"
                    and f.get("test_type", "ui").lower() in expected_pw_types
                    and f["path"].endswith((".spec.ts", ".spec.js", ".spec.mjs"))
                ]
            use_black_box_web = bool(ws_specs) or (
                not has_repo_pw
                and (bool(draft_specs) or getattr(project, "intake_mode", "local") == "black_box")
            )
            _pw_auth = authorization_manifest.get("auth_session")
            if (
                not use_black_box_web
                and isinstance(_pw_auth, dict)
                and _pw_auth.get("mode") in {"header_token", "token_exchange"}
            ):
                check.state = "blocked"
                check.reason = (
                    "Blocked: header_token/token_exchange auth applies to API or black_box_web checks; "
                    "repo Playwright checks require storage_state sessions."
                )
                continue
            if use_black_box_web:
                from asta.worker.black_box_web_worker import BLACKBOX_WORKER_ARGV

                limits_dict = _limits_from_manifest(
                    PLAYWRIGHT_ADAPTER_MANIFEST,
                    min(timeout_ceiling, PLAYWRIGHT_ADAPTER_MANIFEST.limits.timeout_seconds),
                )
                bb_urls = list(bb_exec.get("urls") or [target_url])
                ws_specs_hash = bb_exec.get("workspace_specs_sha256")
                has_oracles = bool(authorization_manifest.get("has_requirement_oracles"))
                expectation_src = (
                    "user_criteria" if (ws_specs or has_oracles) else "defined_universal_check"
                )
                check.target = target_url
                check.limits = dict(limits_dict)
                spec_payload = {
                    "schema_version": "1.0",
                    "execution_mode": "black_box_web",
                    "adapter_id": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": "playwright",
                    "tool_versions": {"playwright": PLAYWRIGHT_ADAPTER_MANIFEST.tool_version},
                    "command_argv": list(BLACKBOX_WORKER_ARGV),
                    "selectors": [target_url],
                    **(
                        {
                            "draft_specs": draft_specs,
                            "draft_dir": draft_binding["draft_dir"],
                            "draft_file_hashes": draft_binding["draft_file_hashes"],
                            "draft_bundle_sha256": draft_binding["draft_bundle_sha256"],
                        }
                        if draft_binding and draft_specs
                        else {}
                    ),
                    "ignore_paths": [],
                    "workdir": "/workspace/outputs",
                    "package_dir": ".",
                    "source_path": resolved_source,
                    "target": target_url,
                    "target_url": target_url,
                    "black_box_urls": bb_urls,
                    "accessibility": check.capability_id == "playwright_accessibility",
                    "workspace_specs": ws_specs,
                    "workspace_specs_sha256": ws_specs_hash,
                    **({"shard": str(_pw_shard)} if _pw_shard is not None else {}),
                    "network_policy": {
                        "enabled": True,
                        "allowed_targets": allowed_targets,
                        "allowed_hosts": list(api.get("allowed_hosts") or []),
                        "allow_dns": True,
                        "allow_private_targets": bool(api.get("allow_private_targets", False)),
                        "allow_loopback_targets": bool(api.get("allow_loopback_targets", False)),
                    },
                    "limits": limits_dict,
                    "expectation_source": "ai_draft_human_approved" if draft_binding and draft_specs else expectation_src,
                    "evidence_requirements": [
                        "exit_code",
                        "stdout",
                        "stderr",
                        "junit_xml",
                        *(["axe_results"] if check.capability_id == "playwright_accessibility" else []),
                    ],
                    **_build_visual_spec_fields(check.key, visual_cfg),
                }
                _pw_auth = authorization_manifest.get("auth_session")
                if isinstance(_pw_auth, dict) and _pw_auth.get("mode"):
                    bound_auth = dict(_pw_auth)
                    if bound_auth.get("mode") == "storage_state":
                        bound_auth["storage_state_path"] = "/workspace/outputs/storageState.json"
                    elif bound_auth.get("mode") in {"header_token", "token_exchange"}:
                        bound_auth["auth_headers_path"] = "/workspace/outputs/.asta_auth_headers.json"
                    spec_payload["auth_session"] = bound_auth
                if sidecar_cfg.get("enabled"):
                    spec_payload["sidecar"] = sidecar_cfg
                if service_sidecars:
                    spec_payload["service_sidecars"] = service_sidecars
                check.execution_spec = spec_payload
                continue

            pw_selectors = ["."]
            pw_scoping_spec = None
            draft_pw_paths = [f"/workspace/drafts/{p}" for p in draft_specs]
            if scoping_active and not scoping_uncertain:
                def _to_pw_rel(rel: str, _pw_rel: str = pw_rel) -> str | None:
                    if _pw_rel in {"", "."}:
                        return rel
                    prefix = f"{_pw_rel}/"
                    return rel[len(prefix) :] if rel.startswith(prefix) else None

                impacted_pw = sorted(
                    r
                    for r in (_to_pw_rel(f) for f in changed_mapping.impacted_files)
                    if r is not None
                    and (".spec." in r or ".test." in r)
                    and (source_path / pw_rel / r).exists()
                )
                if not impacted_pw and not draft_pw_paths:
                    _exclude_unimpacted(check, _changed_since_spec("impacted", impacted_pw))
                    continue
                pw_selectors = impacted_pw
                pw_scoping_spec = _changed_since_spec("impacted", impacted_pw)
            elif scoping_active and scoping_uncertain:
                pw_scoping_spec = _changed_since_spec(
                    "uncertain_fallback", list(changed_mapping.impacted_files)
                )
            elif changed_result is not None and full_suite:
                pw_scoping_spec = _changed_since_spec(
                    "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                )
            limits_dict = _limits_from_manifest(
                PLAYWRIGHT_ADAPTER_MANIFEST,
                min(timeout_ceiling, PLAYWRIGHT_ADAPTER_MANIFEST.limits.timeout_seconds),
            )
            workdir = "/workspace/source" if pw_rel in {"", "."} else f"/workspace/source/{pw_rel}"
            check.target = target_url
            check.limits = dict(limits_dict)
            container_draft_selectors = draft_pw_paths
            effective_selectors = pw_selectors if pw_selectors != ["."] else ([] if container_draft_selectors else ["."])
            spec_payload = {
                "schema_version": "1.0",
                "adapter_id": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_id,
                "adapter_version": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_version,
                "tool_name": "playwright",
                "tool_versions": {"playwright": PLAYWRIGHT_ADAPTER_MANIFEST.tool_version},
                "command_argv": pw_adapter.build_command(
                    selectors=effective_selectors,
                    accessibility=(check.capability_id == "playwright_accessibility"),
                    shard=(str(_pw_shard) if _pw_shard is not None else None),
                    draft_selectors=container_draft_selectors,
                ),
                "selectors": effective_selectors + container_draft_selectors,
                **(
                    {
                        "draft_dir": draft_binding["draft_dir"],
                        "draft_file_hashes": draft_binding["draft_file_hashes"],
                        "draft_bundle_sha256": draft_binding["draft_bundle_sha256"],
                    }
                    if draft_binding and container_draft_selectors
                    else {}
                ),
                **({"changed_since": pw_scoping_spec} if pw_scoping_spec else {}),
                "ignore_paths": [],
                "workdir": workdir,
                "package_dir": pw_rel or ".",
                "source_path": resolved_source,
                "target": target_url,
                "target_url": target_url,
                "network_policy": {
                    "enabled": True,
                    "allowed_targets": allowed_targets,
                    "allowed_hosts": list(api.get("allowed_hosts") or []),
                    "allow_dns": True,
                    "allow_private_targets": bool(api.get("allow_private_targets", False)),
                    "allow_loopback_targets": bool(api.get("allow_loopback_targets", False)),
                },
                "limits": limits_dict,
                "expectation_source": "ai_draft_human_approved" if draft_binding and container_draft_selectors else "existing_test",
                "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
                **_build_visual_spec_fields(check.key, visual_cfg),
            }
            _pw_auth = authorization_manifest.get("auth_session")
            if isinstance(_pw_auth, dict) and _pw_auth.get("mode"):
                bound_auth = dict(_pw_auth)
                if bound_auth.get("mode") == "storage_state":
                    bound_auth["storage_state_path"] = "/workspace/outputs/storageState.json"
                spec_payload["auth_session"] = bound_auth
            if sidecar_cfg.get("enabled"):
                spec_payload["sidecar"] = sidecar_cfg
            if service_sidecars:
                spec_payload["service_sidecars"] = service_sidecars
            check.execution_spec = spec_payload
            continue

        # Plan-time selector guard: an included check whose selectors do not
    # exist (respecting package_dir) is downgraded with a reason here,
    # never left to block the whole run at preflight.
    for check in checks:
        if check.state != "included" or not source_path.is_dir():
            continue
        spec = check.execution_spec or {}
        if spec.get("execution_mode") == "black_box_web":
            continue
        pkg_dir = str(spec.get("package_dir") or ".").strip("/") or "."
        check_root = source_path if pkg_dir == "." else source_path / pkg_dir
        missing = []
        for sel in spec.get("selectors") or []:
            sel_path = str(sel).split("::", 1)[0]
            if (
                not sel_path or sel_path in {".", "./..."}
                or sel_path.startswith(("/workspace/", "http://", "https://"))
            ):
                continue
            if not (check_root / sel_path).exists() and not (
                source_path / sel_path
            ).exists():
                missing.append(str(sel))
        if missing:
            check.state = "unsupported"
            check.reason = (
                "Unsupported: configured test selector(s) do not exist in "
                f"target project: {', '.join(missing)}"
            )

    for check in checks:
        if id(check) in _spec_selected:
            check.limits = {**check.limits, "spec_selected": True}
    return checks
