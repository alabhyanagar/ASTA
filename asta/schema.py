"""Versioned schema and parser for ASTA project configuration."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import jsonschema

MAX_WORKERS_LIMIT = 16

ASTA_TOML_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "ASTA project configuration v1",
    "type": "object",
    "required": ["schema_version", "project", "scope", "execution"],
    "properties": {
        "schema_version": {"const": 1},
        "project": {
            "type": "object",
            "required": ["name", "source"],
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "source": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "scope": {
            "type": "object",
            "required": ["types", "risk_approval"],
            "properties": {
                "types": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string", "minLength": 1},
                },
                "risk_approval": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
            },
            "additionalProperties": False,
        },
        "execution": {
            "type": "object",
            "required": ["timeout_seconds", "max_workers"],
            "properties": {
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
                "max_workers": {"type": "integer", "minimum": 1, "maximum": MAX_WORKERS_LIMIT},
            },
            "additionalProperties": False,
        },
        "dependencies": {
            "type": "object",
            "properties": {
                "pytest": {"type": "string"},
                "requests": {"type": "string"},
                "schemathesis": {"type": "string"},
                "httpx": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "credentials": {
            "type": "object",
            "properties": {"reference": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        "quality_gates": {
            "type": "object",
            "properties": {
                "coverage_threshold": {"type": "number", "minimum": 0, "maximum": 100},
                "branch_coverage_threshold": {"type": "number", "minimum": 0, "maximum": 100},
                "mutation_threshold": {"type": "number", "minimum": 0, "maximum": 100},
                "fail_on_gate_breach": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "security": {
            "type": "object",
            "properties": {
                "tools": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["semgrep", "bandit", "gitleaks", "pip-audit", "osv-scanner"],
                    },
                },
                "fail_on_severity": {
                    "type": "string",
                    "enum": ["critical", "high", "medium", "low"],
                },
            },
            "additionalProperties": False,
        },
        "auth": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["header_token", "token_exchange", "storage_state"],
                },
                "credential_reference": {
                    "type": "string",
                    "pattern": "^(os-keyring:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|env:[A-Za-z_][A-Za-z0-9_]*)$",
                },
                "header": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9-]{0,63}$"},
                "prefix": {"type": "string", "maxLength": 64},
                "login_path": {"type": "string", "pattern": "^/(?!/)\\S*$", "maxLength": 512},
                "token_field": {"type": "string", "minLength": 1, "maxLength": 120},
                "storage_state_ref": {"type": "string", "minLength": 1, "maxLength": 2048},
            },
            "additionalProperties": False,
        },
        "api": {
            "type": "object",
            "properties": {
                "target_url": {"type": "string", "minLength": 8},
                "openapi_spec": {"type": "string", "minLength": 1},
                "allow_private_targets": {"type": "boolean"},
                "allow_loopback_targets": {"type": "boolean"},
                "max_operations": {"type": "integer", "minimum": 1, "maximum": 20},
                "credential_reference": {
                    "type": "string",
                    "pattern": "^(os-keyring:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|env:[A-Za-z_][A-Za-z0-9_]*)$",
                },
                "credential_header": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9-]{0,63}$"},
                "credential_prefix": {"type": "string", "maxLength": 64},
                "assertions": {
                    "type": "array",
                    "maxItems": 100,
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "id": {"type": "string", "minLength": 1, "maxLength": 120},
                            "method": {
                                "type": "string",
                                "enum": [
                                    "GET",
                                    "HEAD",
                                    "POST",
                                    "PUT",
                                    "PATCH",
                                    "DELETE",
                                    "OPTIONS",
                                    "get",
                                    "head",
                                    "post",
                                    "put",
                                    "patch",
                                    "delete",
                                    "options",
                                ],
                            },
                            "path": {"type": "string", "pattern": "^/(?!/)"},
                            "headers": {
                                "type": "object",
                                "maxProperties": 20,
                                "additionalProperties": {"type": "string", "maxLength": 2048},
                            },
                            "json_body": {},
                            "expected_status": {
                                "oneOf": [
                                    {"type": "integer", "minimum": 100, "maximum": 599},
                                    {
                                        "type": "array",
                                        "minItems": 1,
                                        "maxItems": 10,
                                        "items": {
                                            "type": "integer",
                                            "minimum": 100,
                                            "maximum": 599,
                                        },
                                    },
                                ]
                            },
                            "json_equals": {"type": "object", "maxProperties": 50},
                            "body_contains": {"type": "string", "maxLength": 4096},
                            "max_response_ms": {
                                "type": "number",
                                "exclusiveMinimum": 0,
                                "maximum": 300000,
                            },
                        },
                        "anyOf": [
                            {"required": ["expected_status"]},
                            {"required": ["json_equals"]},
                            {"required": ["body_contains"]},
                            {"required": ["max_response_ms"]},
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
        "ai": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "provider": {
                    "type": "string",
                    "enum": ["ollama", "anthropic", "openai", "gemini"],
                },
                "model": {"type": "string", "minLength": 1, "maxLength": 120},
                "vision_model": {"type": "string", "minLength": 1, "maxLength": 120},
                "endpoint": {"type": "string", "minLength": 8, "maxLength": 512},
                "credential_ref": {
                    "type": "string",
                    "pattern": "^(os-keyring:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|env:[A-Za-z_][A-Za-z0-9_]*)$",
                },
                "allow_remote": {"type": "boolean"},
                "require_preview_confirmation": {"type": "boolean"},
                "max_tokens_per_run": {"type": "integer", "minimum": 256, "maximum": 1000000},
                "max_retries": {"type": "integer", "minimum": 0, "maximum": 5},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300},
                "task_routing": {
                    "type": "object",
                    "maxProperties": 10,
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": ["ollama", "anthropic", "openai", "gemini"],
                            },
                            "model": {"type": "string", "minLength": 1, "maxLength": 120},
                            "endpoint": {"type": "string", "minLength": 8, "maxLength": 512},
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
        "integrations": {
            "type": "object",
            "properties": {
                "allowed_repos": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
                "allowed_issue_projects": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
                "github_api_base": {"type": "string", "minLength": 8, "maxLength": 512},
                "gitlab_api_base": {"type": "string", "minLength": 8, "maxLength": 512},
                "jira_base_url": {"type": "string", "minLength": 8, "maxLength": 512},
                "linear_api_base": {"type": "string", "minLength": 8, "maxLength": 512},
                "credential_ref": {
                    "type": "string",
                    "pattern": "^(os-keyring:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|env:[A-Za-z_][A-Za-z0-9_]*)$",
                },
            },
            "additionalProperties": False,
        },
        "visual": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "browsers": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "enum": ["chromium", "firefox", "webkit"],
                    },
                },
                "viewports": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "string",
                        "pattern": "^(mobile|tablet|desktop|[0-9]{3,4}x[0-9]{3,4})$",
                    },
                },
                "themes": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "enum": ["light", "dark"]},
                },
                "max_diff_ratio": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "channel_tolerance": {"type": "integer", "minimum": 0, "maximum": 255},
                "fail_on_missing_baseline": {"type": "boolean"},
                "responsive_checks": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "enum": [
                            "horizontal_overflow",
                            "element_overlap",
                            "clipped_text",
                            "contrast_low",
                        ],
                    },
                },
            },
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}


def load_toml(config_path: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """Read and validate asta.toml without creating or changing files."""
    config_path = Path(config_path)
    try:
        raw = config_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return None, [f"Cannot read configuration file {config_path}: {exc}"]

    try:
        config = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        return None, [f"Invalid TOML in {config_path}: {exc}"]

    validator = jsonschema.Draft7Validator(ASTA_TOML_SCHEMA)
    errors = []
    for error in sorted(
        validator.iter_errors(config), key=lambda err: list(map(str, err.absolute_path))
    ):
        location = ".".join(str(part) for part in error.absolute_path) or "<root>"
        errors.append(f"Invalid asta.toml field '{location}': {error.message}")
    if errors:
        return None, errors

    try:
        from asta.scope import normalize_scope_types

        config["scope"]["types"] = normalize_scope_types(config["scope"]["types"])
    except ValueError as exc:
        return None, [f"Invalid asta.toml scope.types: {exc}"]

    reference = config.get("credentials", {}).get("reference")
    if reference and not reference.startswith(("env:", "os-keyring:", "file:")):
        return None, [
            "Invalid asta.toml credentials.reference: use env:, os-keyring:, or file: reference; do not put a secret value in configuration."
        ]
    api_reference = config.get("api", {}).get("credential_reference")
    if api_reference and not api_reference.startswith(("env:", "os-keyring:")):
        return None, [
            "Invalid asta.toml api.credential_reference: use env:NAME or os-keyring:SERVICE:ACCOUNT; do not put a secret value in configuration."
        ]
    auth_reference = config.get("auth", {}).get("credential_reference")
    if auth_reference and not auth_reference.startswith(("env:", "os-keyring:")):
        return None, [
            "Invalid asta.toml auth.credential_reference: use env:NAME or os-keyring:SERVICE:ACCOUNT; do not put a secret value in configuration."
        ]
    storage_state_ref = config.get("auth", {}).get("storage_state_ref")
    if storage_state_ref and not storage_state_ref.startswith(("env:", "os-keyring:")):
        return None, [
            "Invalid asta.toml auth.storage_state_ref: use env:NAME or os-keyring:SERVICE:ACCOUNT holding storageState JSON; do not put session contents in configuration."
        ]
    auth_cfg = config.get("auth") or {}
    if auth_cfg:
        # Per-mode requirements: a mode without its inputs must fail at
        # config time, not silently run unauthenticated or block at runtime.
        mode_errors: list[str] = []
        auth_mode = auth_cfg.get("mode")
        if auth_mode == "header_token" and not (
            auth_cfg.get("credential_reference") or config.get("api", {}).get("credential_reference")
        ):
            mode_errors.append(
                "Invalid asta.toml auth: header_token mode requires credential_reference (in [auth] or [api])."
            )
        elif auth_mode == "token_exchange":
            if not auth_cfg.get("login_path"):
                mode_errors.append(
                    "Invalid asta.toml auth: token_exchange mode requires login_path."
                )
            if not auth_cfg.get("token_field"):
                mode_errors.append(
                    "Invalid asta.toml auth: token_exchange mode requires token_field."
                )
            if not (
                auth_cfg.get("credential_reference")
                or config.get("api", {}).get("credential_reference")
            ):
                mode_errors.append(
                    "Invalid asta.toml auth: token_exchange mode requires credential_reference (in [auth] or [api])."
                )
        elif auth_mode == "storage_state":
            if not auth_cfg.get("storage_state_ref"):
                mode_errors.append(
                    "Invalid asta.toml auth: storage_state mode requires storage_state_ref."
                )
        if mode_errors:
            return None, mode_errors
    for index, assertion in enumerate(config.get("api", {}).get("assertions", [])):
        if any(
            name.lower() in {"authorization", "proxy-authorization", "cookie", "set-cookie"}
            for name in assertion.get("headers", {})
        ):
            return None, [
                f"Invalid asta.toml api.assertions[{index}].headers: authentication and cookie headers must use api.credential_reference."
            ]
    ai_cfg = config.get("ai") or {}
    if ai_cfg:
        ai_cred = ai_cfg.get("credential_ref")
        if ai_cred and not ai_cred.startswith(("env:", "os-keyring:")):
            return None, [
                "Invalid asta.toml ai.credential_ref: use env:NAME or os-keyring:SERVICE:ACCOUNT; do not put an API key in configuration."
            ]
        ai_provider = ai_cfg.get("provider", "ollama")
        if ai_provider != "ollama" and not ai_cfg.get("allow_remote", False):
            return None, [
                f"Invalid asta.toml ai: remote provider '{ai_provider}' requires ai.allow_remote = true."
            ]
        if ai_cfg.get("endpoint"):
            from urllib.parse import urlsplit

            parsed_ep = urlsplit(str(ai_cfg["endpoint"]))
            if parsed_ep.scheme not in {"http", "https"} or not parsed_ep.hostname or parsed_ep.username or parsed_ep.password:
                return None, [
                    "Invalid asta.toml ai.endpoint: must be an http(s) URL without embedded credentials."
                ]
    # --- Wave-3 hardening: URLs, refs, secret headers, non-finite numbers ---
    import math as _math
    import re as _re
    from urllib.parse import urlsplit as _urlsplit

    def _bad_url(value: object) -> bool:
        parsed = _urlsplit(str(value))
        return (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or bool(parsed.username or parsed.password)
        )

    for _field, _value in (
        ("api.target_url", (config.get("api") or {}).get("target_url")),
        ("integrations.github_api_base", (config.get("integrations") or {}).get("github_api_base")),
        ("integrations.gitlab_api_base", (config.get("integrations") or {}).get("gitlab_api_base")),
        ("integrations.jira_base_url", (config.get("integrations") or {}).get("jira_base_url")),
        ("integrations.linear_api_base", (config.get("integrations") or {}).get("linear_api_base")),
    ):
        if _value and _bad_url(_value):
            return None, [
                f"Invalid asta.toml {_field}: must be an http(s) URL without embedded credentials."
            ]
    _ref_re = _re.compile(r"^(os-keyring:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|env:[A-Za-z_][A-Za-z0-9_]*)$")
    for _field, _value in (
        ("api.credential_reference", (config.get("api") or {}).get("credential_reference")),
        ("auth.credential_reference", (config.get("auth") or {}).get("credential_reference")),
        ("auth.storage_state_ref", (config.get("auth") or {}).get("storage_state_ref")),
        ("ai.credential_ref", (config.get("ai") or {}).get("credential_ref")),
        ("integrations.credential_ref", (config.get("integrations") or {}).get("credential_ref")),
    ):
        if _value and not _ref_re.match(str(_value)):
            return None, [
                f"Invalid asta.toml {_field}: use env:NAME or os-keyring:SERVICE:ACCOUNT."
            ]
    _cred_ref = (config.get("credentials") or {}).get("reference")
    if _cred_ref and str(_cred_ref).startswith("file:"):
        _file_part = str(_cred_ref)[5:]
        if not _file_part or _file_part.startswith(("/", "\\")) or ".." in _file_part.split("/"):
            return None, [
                "Invalid asta.toml credentials.reference: file: must be a relative path inside the project."
            ]
    for _index, _assertion in enumerate(config.get("api", {}).get("assertions", [])):
        for _name in _assertion.get("headers", {}):
            _lname = str(_name).lower()
            if any(tok in _lname for tok in ("api-key", "apikey", "token", "secret", "password")):
                return None, [
                    f"Invalid asta.toml api.assertions[{_index}].headers: secret headers must use api.credential_reference."
                ]

    def _nonfinite(value: object, path: str) -> str | None:
        if isinstance(value, float) and not _math.isfinite(value):
            return path
        if isinstance(value, dict):
            for _k, _v in value.items():
                _found = _nonfinite(_v, f"{path}.{_k}" if path else str(_k))
                if _found:
                    return _found
        if isinstance(value, list):
            for _i, _v in enumerate(value):
                _found = _nonfinite(_v, f"{path}[{_i}]")
                if _found:
                    return _found
        return None

    _bad_num = _nonfinite(config, "")
    if _bad_num:
        return None, [f"Invalid asta.toml {_bad_num}: value must be a finite number."]
    # Task routing must obey the same remote/endpoint rules as top-level ai.
    for _task, _route in ((config.get("ai") or {}).get("task_routing") or {}).items():
        if not isinstance(_route, dict):
            continue
        _provider = _route.get("provider", "ollama")
        if _provider != "ollama" and not (config.get("ai") or {}).get("allow_remote", False):
            return None, [
                f"Invalid asta.toml ai.task_routing.{_task}: remote provider '{_provider}' requires ai.allow_remote = true."
            ]
        if _route.get("endpoint") and _bad_url(_route["endpoint"]):
            return None, [
                f"Invalid asta.toml ai.task_routing.{_task}.endpoint: must be an http(s) URL without embedded credentials."
            ]
    visual_cfg = config.get("visual") or {}
    if visual_cfg:
        from asta.worker.layout_audit import (
            parse_browsers_list,
            parse_themes_list,
            parse_viewports_list,
        )

        visual_errors: list[str] = []
        if "browsers" in visual_cfg:
            try:
                parse_browsers_list(visual_cfg["browsers"])
            except ValueError as exc:
                visual_errors.append(f"Invalid asta.toml visual.browsers: {exc}")
        if "viewports" in visual_cfg:
            try:
                parse_viewports_list(visual_cfg["viewports"])
            except ValueError as exc:
                visual_errors.append(f"Invalid asta.toml visual.viewports: {exc}")
        if "themes" in visual_cfg:
            try:
                parse_themes_list(visual_cfg["themes"])
            except ValueError as exc:
                visual_errors.append(f"Invalid asta.toml visual.themes: {exc}")
        if visual_errors:
            return None, visual_errors
    return config, []


def validate_config(config_path: Path) -> list[str]:
    """Return validation errors for an asta.toml file; empty means valid."""
    _, errors = load_toml(config_path)
    return errors


def can_run_with_config(config_path: Path) -> bool:
    """Whether the configuration is syntactically and structurally valid."""
    return not validate_config(config_path)
