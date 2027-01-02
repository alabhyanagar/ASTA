"""Deterministic Maestro flow YAML generation from approved mobile specs.

Pure function of the spec: same spec => same YAML (unit-tested).
Permission/airplane steps are NOT Maestro commands; they split the flow
into segments the worker interleaves with adb commands, so ordering is
preserved exactly. Credential input is a ${ASTA_MOBILE_INPUT} placeholder
resolved by Maestro from the worker environment — the value never lands
in the generated flow file.
"""
from __future__ import annotations

from typing import Any

import yaml

from asta.mobile.models import MobileCheckSpec, MobileStep

ADB_STEP_ACTIONS = frozenset({"permission", "airplane_mode"})
CREDENTIAL_ENV = "ASTA_MOBILE_INPUT"


def _selector(step: MobileStep) -> dict[str, Any]:
    if step.id:
        return {"id": step.id}
    return {"text": step.text}


def step_to_maestro(step: MobileStep, *, app_id: str,
                    screenshot_index: int = 1) -> dict[str, Any] | str:
    """One Maestro command for a step (adb steps raise ValueError)."""
    a = step.action
    if a in ADB_STEP_ACTIONS:
        raise ValueError(f"step {a!r} is an adb step, not a Maestro command")
    if a == "launch":
        cmd: dict[str, Any] = {"appId": app_id}
        if step.clear_state:
            cmd["clearState"] = True
        return {"launchApp": cmd}
    if a == "stop_app":
        return {"stopApp": app_id}
    if a == "clear_state":
        return {"clearState": app_id}
    if a == "tap":
        return {"tapOn": _selector(step)}
    if a == "input":
        value = f"${{{CREDENTIAL_ENV}}}" if step.from_credential else (step.value or "")
        return {"inputText": value}
    if a == "swipe":
        return {"swipe": {"direction": (step.direction or "up").upper()}}
    if a == "scroll":
        return {"scroll": {"direction": (step.direction or "down").upper()}}
    if a == "assert_visible":
        return {"assertVisible": _selector(step)}
    if a == "assert_not_visible":
        return {"assertNotVisible": _selector(step)}
    if a == "assert_text":
        return {"assertVisible": {"text": step.text}}
    if a == "wait":
        return {"waitForAnimationToEnd": {
            "timeout": int((step.timeout_seconds or 5) * 1000)}}
    if a == "screenshot":
        return {"takeScreenshot": step.name or f"screenshot-{screenshot_index}"}
    if a == "back":
        return {"pressKey": "Back"}
    if a == "home":
        return {"pressKey": "Home"}
    if a == "open_link":
        return {"openLink": step.url}
    raise ValueError(f"unknown mobile step action {a!r}")


def flow_segments(check: MobileCheckSpec) -> list[dict[str, Any]]:
    """Ordered segments: maestro command lists + adb steps between them."""
    segments: list[dict[str, Any]] = []
    current: list[Any] = []
    shot = 0
    for step in check.steps:
        if step.action in ADB_STEP_ACTIONS:
            if current:
                segments.append({"kind": "maestro", "commands": current})
                current = []
            segments.append({"kind": "adb", "step": step.model_dump()})
            continue
        if step.action == "screenshot":
            shot += 1
        current.append(step_to_maestro(step, app_id=check.app_id,
                                       screenshot_index=shot))
    if current:
        segments.append({"kind": "maestro", "commands": current})
    return segments


def render_flow_yaml(check: MobileCheckSpec, commands: list[Any]) -> str:
    """Maestro flow file text: appId header, ---, command list."""
    header = yaml.safe_dump({"appId": check.app_id}, sort_keys=False)
    body = yaml.safe_dump(commands, sort_keys=False, allow_unicode=True)
    return f"{header}---\n{body}"


def generate_flow(check: MobileCheckSpec) -> str:
    """Full flow YAML when the check has no adb steps (else first segment)."""
    segments = flow_segments(check)
    for segment in segments:
        if segment["kind"] == "maestro":
            return render_flow_yaml(check, segment["commands"])
    return render_flow_yaml(check, [])
