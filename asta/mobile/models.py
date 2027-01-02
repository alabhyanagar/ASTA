"""Approval-bound M6a mobile specs (hash-bound, credential refs only).

Android flows run in a dedicated emulator runner container, never against
a host/personal device. iOS is host-gated (macOS + Xcode simulator) and
labelled unsupported elsewhere — never fake-passed. AI never verdicts;
inferred expectations cannot pass/fail until user-confirmed.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asta.protocols.models import (
    validate_credential_reference,
    validate_relative_source_file,
)

MOBILE_ADAPTER_ID = "mobile_adapter"
IOS_ADAPTER_ID = "mobile_ios_adapter"
ANDROID_IMAGE = "asta-worker-android:1.0"
# Pinned runner tooling (Dockerfile.android). Maestro is Apache-2.0.
MAESTRO_VERSION = "2.14.0"
ANDROID_API_LEVEL = 34
ANDROID_SDK_PACKAGES = (
    "platform-tools",
    "emulator",
    f"platforms;android-{ANDROID_API_LEVEL}",
    f"system-images;android-{ANDROID_API_LEVEL};google_apis;x86_64",
)
PLATFORM_CAPABILITY = {"android": "android_mobile", "ios": "ios_mobile"}
CAPABILITY_PLATFORM = {v: k for k, v in PLATFORM_CAPABILITY.items()}
ALL_MOBILE_CAPABILITY_IDS = frozenset(PLATFORM_CAPABILITY.values())
MOBILE_TYPES = ("system", "ui", "integration")
MAX_STEPS = 200
# TCG (no KVM) first boot alone exceeded the old 600s cap in manual
# run m6a-run-10 (boot timeout, modem/update-check noise); 1200s bounds
# a single check while giving software emulation room to boot+install.
MAX_TIMEOUT = 1200.0
MAX_SCREENSHOTS = 50
MAX_CHECKS = 50
MAX_SPEC_BYTES = 2 * 1024 * 1024
MAX_APP_BYTES = 500 * 1024 * 1024
# Sandbox scratch-disk cap for the Android adapter only: the AVD
# (userdata/system images) + installed APK live under /workspace/outputs
# and exceed the generic 2 GiB adapter cap (container killed with
# disk_limit_exceeded in manual testing). 16 GiB bounds a single
# emulator run while leaving headroom for AVD growth + screenshots.
ANDROID_DISK_MB = 16 * 1024
# Sandbox process/CPU caps for the Android adapter only: Docker's
# pids_limit counts threads, and qemu (TCG software emulation) +
# adb + Maestro JVM spawn far more than the generic 50 -- manual run
# m6a-run-9 died with qemu_thread_create "Resource temporarily
# unavailable". 1024 pids / 4 cores bound a single emulator run;
# memory stays 4096 MB in the adapter manifest.
ANDROID_MAX_PROCESSES = 1024
ANDROID_CPU_CORES = 4.0
ANDROID_MEMORY_MB = 4096
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_APP_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
_SECRET = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|authorization|(?<!from_)credential(?!_reference))",
    re.I,
)

StepAction = Literal[
    "launch", "tap", "input", "swipe", "scroll", "assert_visible",
    "assert_not_visible", "assert_text", "wait", "permission",
    "airplane_mode", "screenshot", "back", "home", "open_link",
    "clear_state", "stop_app",
]


def _no_secrets(v: Any, where: str = "mobile spec") -> None:
    if isinstance(v, dict):
        for k, c in v.items():
            if _SECRET.search(str(k)) and c not in (None, ""):
                raise ValueError(
                    f"{where}: field {k!r} looks like a literal secret; "
                    "use credential_reference (never a value)")
            _no_secrets(c, where)
    elif isinstance(v, list):
        for c in v:
            _no_secrets(c, where)


class DeviceProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_level: int = Field(default=ANDROID_API_LEVEL, ge=26, le=35)
    width: int = Field(default=1080, ge=320, le=2560)
    height: int = Field(default=2400, ge=480, le=3200)
    ram_mb: int = Field(default=2048, ge=1024, le=4096)
    locale: str = Field(default="en-US", max_length=16)


class MobileStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: StepAction
    id: str | None = Field(default=None, max_length=200)
    text: str | None = Field(default=None, max_length=500)
    value: str | None = Field(default=None, max_length=500)
    # Input the resolved credential_reference value (never stored in spec).
    from_credential: bool = False
    direction: Literal["up", "down", "left", "right"] | None = None
    permission: str | None = Field(default=None, max_length=120)
    grant: bool | None = None
    enabled: bool | None = None
    name: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=512)
    clear_state: bool = False
    timeout_seconds: float | None = Field(default=None, gt=0, le=120)

    @model_validator(mode="after")
    def _shape(self) -> MobileStep:
        a = self.action
        if a in {"tap", "assert_visible", "assert_not_visible"} and not (self.id or self.text):
            raise ValueError(f"step {a!r} requires id or text selector")
        if a == "assert_text" and not self.text:
            raise ValueError("step 'assert_text' requires text")
        if a == "input":
            if self.from_credential and self.value:
                raise ValueError("input step: use value or from_credential, not both")
            if not self.from_credential and self.value is None:
                raise ValueError("input step requires value or from_credential=true")
        if a in {"swipe", "scroll"} and a == "swipe" and not self.direction:
            raise ValueError("swipe step requires direction")
        if a == "permission":
            if not self.permission or self.grant is None:
                raise ValueError("permission step requires permission + grant")
            if not re.match(r"^[A-Za-z0-9_.]+$", self.permission):
                raise ValueError(f"permission name invalid: {self.permission!r}")
        if a == "airplane_mode" and self.enabled is None:
            raise ValueError("airplane_mode step requires enabled")
        if a == "screenshot" and self.name and not _ID.match(self.name):
            raise ValueError(f"screenshot name invalid: {self.name!r}")
        if a == "open_link":
            if not self.url:
                raise ValueError("open_link step requires url")
            parts = urlsplit(self.url)
            if parts.scheme in {"http", "https"} and parts.hostname != "sidecar":
                raise ValueError(
                    "open_link http(s) targets are sandbox-only "
                    "(host 'sidecar'); external/production links rejected")
            if not parts.scheme:
                raise ValueError("open_link url requires a scheme (deep link)")
        if a == "wait" and self.timeout_seconds is None:
            raise ValueError("wait step requires timeout_seconds")
        return self


class MobileCheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = Field(min_length=1, max_length=200)
    platform: Literal["android", "ios"] = "android"
    app_id: str
    # APK/AAB (android) or .app/.ipa (ios) inside the project, hash-bound.
    app_path: str | None = None
    device: DeviceProfile = Field(default_factory=DeviceProfile)
    steps: list[MobileStep] = Field(min_length=1, max_length=MAX_STEPS)
    # 900 default: TCG (no KVM) first boot can take >10 minutes
    # (m6a-run-10 timed out at 660s planned); adapter/planner limit
    # 1500s, spec cap MAX_TIMEOUT=1200.
    timeout_seconds: float = Field(default=900.0, gt=0, le=MAX_TIMEOUT)
    max_screenshots: int = Field(default=10, ge=0, le=MAX_SCREENSHOTS)
    expected_source: Literal["spec", "evidence", "inferred"] = "spec"
    expected_confirmed: bool = False
    credential_reference: str | None = None
    case_id: str | None = Field(default=None, max_length=64)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(str(v or "")):
            raise ValueError(f"mobile check id invalid: {v!r}")
        return v

    @field_validator("app_id")
    @classmethod
    def _app_id(cls, v: str) -> str:
        if not _APP_ID.match(str(v or "")):
            raise ValueError(f"app_id must be a package/bundle id: {v!r}")
        return v

    @field_validator("credential_reference")
    @classmethod
    def _cred(cls, v: str | None) -> str | None:
        return validate_credential_reference(v)

    @model_validator(mode="after")
    def _shape(self) -> MobileCheckSpec:
        if self.app_path:
            validate_relative_source_file(self.app_path, kind="app_path")
            suffix = Path(self.app_path).suffix.lower()
            allowed = {".apk", ".aab"} if self.platform == "android" else {".app", ".ipa"}
            if suffix not in allowed:
                raise ValueError(
                    f"{self.platform} app_path must end with "
                    f"{'/'.join(sorted(allowed))}: {self.app_path!r}")
        elif self.platform == "android":
            raise ValueError(
                "android mobile check requires app_path (APK inside the "
                "project, hash-bound); host/personal devices are never used")
        shots = sum(1 for s in self.steps if s.action == "screenshot")
        if shots > self.max_screenshots:
            raise ValueError(
                f"screenshot steps ({shots}) exceed max_screenshots "
                f"({self.max_screenshots}, cap {MAX_SCREENSHOTS})")
        if any(s.from_credential for s in self.steps) and not self.credential_reference:
            raise ValueError(
                "input from_credential requires credential_reference on the check")
        return self

    @property
    def oracle_authoritative(self) -> bool:
        return self.expected_source != "inferred" or self.expected_confirmed


def parse_mobile_check(raw: dict[str, Any]) -> MobileCheckSpec:
    _no_secrets(raw)
    return MobileCheckSpec.model_validate(raw)


def load_mobile_spec_file(path: Path, *, source_root: Path) -> dict[str, Any]:
    root = source_root.resolve()
    candidate = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if root not in candidate.parents and candidate != root:
        raise ValueError(f"mobile spec file must be inside the project: {path}")
    if not candidate.is_file():
        raise ValueError(f"mobile spec file not found: {path}")
    raw_bytes = candidate.read_bytes()
    if len(raw_bytes) > MAX_SPEC_BYTES:
        raise ValueError("mobile spec file exceeds 2 MiB")
    text = raw_bytes.decode("utf-8-sig")  # PowerShell utf8 = BOM
    if candidate.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list) \
            or not data["checks"]:
        raise ValueError("mobile spec file must contain a non-empty 'checks' list")
    if len(data["checks"]) > MAX_CHECKS:
        raise ValueError(f"mobile spec file exceeds {MAX_CHECKS} checks")
    checks = [parse_mobile_check(c) for c in data["checks"]]
    ids = [c.id for c in checks]
    if len(set(ids)) != len(ids):
        raise ValueError("mobile spec check ids must be unique")
    return {
        "checks": [c.model_dump() for c in checks],
        "files": [{
            "file": candidate.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }],
    }


def merge_mobile_payloads(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for p in payloads:
        checks.extend(p["checks"])
        files.extend(p["files"])
    if len(checks) > MAX_CHECKS:
        raise ValueError(f"mobile spec exceeds {MAX_CHECKS} checks across files")
    ids = [c["id"] for c in checks]
    if len(set(ids)) != len(ids):
        raise ValueError("mobile spec check ids must be unique across files")
    return {"checks": checks, "files": files}


def ios_host_gate(host_platform: str | None = None) -> str | None:
    """Reason iOS cannot execute on this host, or None on macOS.

    Even on macOS, live iOS execution is deferred until a Mac runner
    exists; the gate reason says so instead of fake-passing.
    """
    host = (host_platform or sys.platform).lower()
    if host.startswith("darwin"):
        return ("iOS live execution deferred: requires macOS + Xcode "
                "simulator runner (not yet live-verified; no Mac runner "
                "in this release)")
    return ("unsupported on this host: iOS requires macOS + Xcode "
            f"simulator (host platform: {host})")


def finalize_result(
    check: MobileCheckSpec, *, assertions: list[dict[str, Any]],
    duration: float, error: str | None = None,
    unsupported: str | None = None, evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    failed = [a for a in assertions if not a.get("passed")]
    if unsupported:
        status = "unsupported"
    elif error:
        status = "error"
    elif not check.oracle_authoritative:
        status = "inconclusive"
    elif failed:
        status = "failed"
    elif assertions:
        status = "passed"
    else:
        status = "inconclusive"
    first = error or unsupported or (
        str(failed[0].get("message")) if failed else None)
    if status == "inconclusive" and not check.oracle_authoritative:
        first = "inferred expectation not user-confirmed; cannot pass/fail"
    return {
        "id": check.id, "name": check.name, "kind": check.platform,
        "platform": check.platform, "status": status,
        "duration_seconds": round(duration, 3), "assertions": assertions,
        "first_error": first, "evidence": evidence or {},
        "expected_source": check.expected_source,
        "expected_confirmed": check.expected_confirmed,
        "case_id": check.case_id,
    }


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {s: sum(1 for r in results if r["status"] == s)
              for s in ("passed", "failed", "error", "inconclusive", "unsupported")}
    if counts["error"]:
        outcome = "error"
    elif counts["failed"]:
        outcome = "failed"
    elif counts["inconclusive"]:
        outcome = "inconclusive"
    elif counts["unsupported"] and not counts["passed"]:
        outcome = "unsupported"
    elif counts["passed"]:
        outcome = "passed"
    else:
        outcome = "no_tests_collected"
    first = next((r.get("first_error") for r in results
                  if r["status"] in {"error", "failed"} and r.get("first_error")), None)
    return {
        "raw_outcome": outcome,
        "tests_total": len(results),
        "tests_executed": counts["passed"] + counts["failed"],
        "passed_count": counts["passed"], "failed_count": counts["failed"],
        "error_count": counts["error"],
        "skipped_count": counts["unsupported"] + counts["inconclusive"],
        "failure_reason": first or "",
    }
