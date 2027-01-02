"""Deterministic M6a mobile discovery (G1 evidence, file:line).

Static text scanning only — target code/apps are never executed.
Proposals built from signals are inferred until the user confirms
expected values in an approved --mobile-check spec file.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

MAX_SIGNALS_PER_FILE = 50

# filename -> (kind, group)
_FILE_KINDS = {
    "AndroidManifest.xml": ("android_manifest", "android"),
    "build.gradle": ("android_gradle", "android"),
    "build.gradle.kts": ("android_gradle", "android"),
    "settings.gradle": ("android_gradle", "android"),
    "settings.gradle.kts": ("android_gradle", "android"),
    "Info.plist": ("ios_info_plist", "ios"),
    "Podfile": ("ios_podfile", "ios"),
    "pubspec.yaml": ("flutter_pubspec", "mobile"),
}
_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("android_application_plugin", "android",
     re.compile(r"com\.android\.application|android\s*\{")),
    ("android_activity", "android",
     re.compile(r"class\s+(?P<name>\w+Activity)\b|android:name\s*=\s*\"(?P<name2>[^\"]+)\"")),
    ("android_permission", "android",
     re.compile(r"uses-permission[^>]*android:name\s*=\s*\"(?P<name>[^\"]+)\"")),
    ("ios_view_controller", "ios",
     re.compile(r"class\s+(?P<name>\w+ViewController)\b")),
    ("ios_bundle_id", "ios",
     re.compile(r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*(?P<name>[A-Za-z0-9_.-]+)")),
    ("maestro_flow", "mobile",
     re.compile(r"^appId:\s*(?P<name>\S+)", re.M)),
    ("appium_usage", "mobile",
     re.compile(r"\bappium\b|webdriverio|@wdio/", re.I)),
    ("react_native", "mobile",
     re.compile(r'"react-native"\s*:|"expo"\s*:')),
    ("flutter_usage", "mobile",
     re.compile(r"^\s*flutter:\s*$|sdk:\s*flutter", re.M)),
]

MOBILE_FILENAMES = frozenset(_FILE_KINDS)


def is_mobile_discovery_file(rel_posix: str) -> bool:
    name = Path(rel_posix).name
    if name in MOBILE_FILENAMES:
        return True
    parts = [p.lower() for p in rel_posix.split("/")]
    if ".maestro" in parts and name.lower().endswith((".yaml", ".yml")):
        return True
    return name.lower().endswith((".maestro.yaml", ".maestro.yml"))


def scan_mobile_text(rel_path: str, source: str) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    name = Path(rel_path).name

    def add(kind: str, group: str, line: int, sig_name: str = "",
            detail: str = "") -> None:
        if len(signals) >= MAX_SIGNALS_PER_FILE:
            return
        sig = {"kind": kind, "group": group, "file": rel_path, "line": line,
               "name": sig_name or name, "detail": detail[:200],
               "citation": f"{rel_path}:{line}"}
        if sig not in signals:
            signals.append(sig)

    if name in _FILE_KINDS:
        kind, group = _FILE_KINDS[name]
        # build.gradle only counts with android evidence in the text.
        if kind != "android_gradle" or "android" in source.lower():
            add(kind, group, 1)
    if is_mobile_discovery_file(rel_path) and name.lower().endswith((".yaml", ".yml")) \
            and "appId:" in source:
        add("maestro_flow_file", "mobile", 1)
    for idx, line in enumerate(source.splitlines(), start=1):
        for kind, group, pattern in _PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            sig_name = ""
            for group_name in ("name", "name2"):
                if group_name in pattern.groupindex:
                    sig_name = match.group(group_name) or sig_name
            add(kind, group, idx, sig_name, line.strip())
    return signals


def propose_mobile_spec_checks(
        signals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Inferred scaffolds; user edits/confirms in spec files."""
    out: dict[str, list[dict[str, Any]]] = {"android": [], "ios": []}
    groups = {s["group"] for s in signals}
    if groups & {"android", "mobile"}:
        out["android"].append({
            "id": "android-main-journey", "name": "Main journey (confirm steps)",
            "platform": "android", "app_id": "com.example.app",
            "app_path": "app.apk",
            "steps": [{"action": "launch"},
                      {"action": "assert_visible", "text": "TODO"}],
            "expected_source": "inferred", "expected_confirmed": False})
    if "ios" in groups:
        out["ios"].append({
            "id": "ios-main-journey", "name": "Main journey (confirm steps)",
            "platform": "ios", "app_id": "com.example.app",
            "steps": [{"action": "launch"},
                      {"action": "assert_visible", "text": "TODO"}],
            "expected_source": "inferred", "expected_confirmed": False})
    return out
