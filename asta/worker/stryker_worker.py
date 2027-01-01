"""StrykerJS sandbox worker (M5b step 4).

Runs only inside the Docker Node worker on a copy of the source under
``/workspace/outputs``; the read-only source mount is never written and
the project's own Stryker config is overridden in the copy so it cannot
widen the approved scope.  Total wall-clock is bounded by the approved
timeout; a timeout produces a structured error, never a partial score.

Stryker has no max-mutants cap, so scope globs + total timeout are the
runtime controls.  If the report exceeds the approved cap, mutants are
deterministically truncated after the run and labelled
``cap_enforced_before_run=False`` rather than pretending otherwise.

Verification honesty: this path is fixture/fake-runner tested; until a
live Docker run is recorded, results say ``not verified live``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from asta.adapters.stryker_adapter import parse_stryker_report, truncate_mutants
from asta.mutation.models import STRYKER_VERSION, MutationConfig, MutationResult

_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".asta", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".ruff_cache", "mutants", ".stryker-tmp", "htmlcov",
    "coverage", "dist", "build", "*.pyc",
)
Runner = Callable[..., subprocess.CompletedProcess]

NOT_VERIFIED_LABEL = "not verified live (StrykerJS fixture-tested only)"


def _run(argv: list[str], *, cwd: Path, timeout: float,
         env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, cwd=str(cwd), timeout=max(1.0, timeout), env=env,
        capture_output=True, text=True, check=False,
    )


def _relative_to_package(path: str, package_dir: str) -> str | None:
    clean = str(path).replace("\\", "/").strip("/")
    if package_dir in {"", "."}:
        return clean
    prefix = package_dir.strip("/") + "/"
    if clean == package_dir.strip("/"):
        return "."
    if clean.startswith(prefix):
        return clean[len(prefix):]
    return None


def build_stryker_config(
    *,
    target_paths: list[str],
    test_paths: list[str],
    test_runner: str,
    package_dir: str,
    per_mutant_timeout_seconds: int,
    report_path: str,
) -> dict[str, Any]:
    """Approved-scope Stryker config (written only into the copy)."""
    mutate: list[str] = []
    for target in sorted(target_paths):
        rel = _relative_to_package(target, package_dir)
        if rel and rel != ".":
            mutate.append(rel)
    mutate.extend([
        "!**/*.test.*", "!**/*.spec.*", "!**/__tests__/**",
        "!**/*.d.ts", "!**/node_modules/**", "!**/dist/**",
        "!**/build/**", "!**/coverage/**", "!**/.stryker-tmp/**",
    ])
    config: dict[str, Any] = {
        "packageManager": "npm",
        "testRunner": test_runner,
        "mutate": mutate,
        "reporters": ["json", "clear-text"],
        "jsonReporter": {"fileName": report_path},
        "timeoutMS": max(1000, int(per_mutant_timeout_seconds) * 1000),
        "timeoutFactor": 1.0,
        "concurrency": 2,
        "inPlace": False,
        "incremental": False,
        "cleanTempDir": True,
        "tempDirName": ".stryker-tmp",
        # ASTA's deterministic gate decides; Stryker must not fail the
        # run on its own (differently computed) score threshold.
        "thresholds": {"high": 100, "low": 0, "break": None},
        "coverageAnalysis": "perTest",
    }
    if test_paths:
        rel_tests = [
            rel for rel in (
                _relative_to_package(p.split("::", 1)[0], package_dir)
                for p in test_paths
            ) if rel
        ]
        if test_runner == "jest":
            config["jest"] = {"testFiles": rel_tests}
        else:
            config["vitest"] = {"related": False}
    return config


def _stryker_argv() -> list[str]:
    exe = shutil.which("stryker")
    if exe:
        return [exe, "run", "stryker.asta.config.json"]
    for candidate in (
        Path("/workspace/env_cache/node/node_modules/.bin/stryker"),
        Path("/opt/stryker/node_modules/.bin/stryker"),
        Path("/usr/local/bin/stryker"),
    ):
        if candidate.exists():
            return [str(candidate), "run", "stryker.asta.config.json"]
    return ["npx", "--no-install", "stryker", "run", "stryker.asta.config.json"]


def run_stryker(
    *,
    source: Path,
    outputs: Path,
    config: MutationConfig,
    target_paths: list[str],
    test_paths: list[str],
    test_runner: str = "vitest",
    package_dir: str = ".",
    runner: Runner = _run,
) -> MutationResult:
    """Execute one Stryker run on a copy; never writes to ``source``."""
    started = time.monotonic()
    deadline = started + config.timeout_seconds
    source = Path(source).resolve()
    outputs = Path(outputs).resolve()
    outputs.mkdir(parents=True, exist_ok=True)
    work = outputs / "mutation_work"
    result = MutationResult(
        tool="stryker",
        tool_version=STRYKER_VERSION,
        capability_id="stryker_mutation",
        config=config,
        target_paths=list(target_paths),
        test_paths=list(test_paths),
        verified_live=False,
        verification_label=NOT_VERIFIED_LABEL,
        notes=[
            "ASTA score is killed/(killed+survived); Stryker's own score "
            "(which counts timeout/no-coverage differently) is not used.",
            "Stryker has no pre-run mutant cap; scope and total timeout "
            "bound the run, and any excess over max_mutants is "
            "deterministically truncated after the run.",
        ],
    )
    if test_runner not in {"jest", "vitest"}:
        result.error = (
            f"Unsupported Stryker test runner {test_runner!r}; "
            "mutation score not measured"
        )
        return result
    env = dict(os.environ)
    env.setdefault("CI", "true")
    env.setdefault("TERM", "dumb")
    node_paths = [
        p for p in env.get("NODE_PATH", "").split(os.pathsep)
        if p and Path(p) != Path("/workspace/source")
    ]
    if node_paths:
        env["NODE_PATH"] = os.pathsep.join(node_paths)
    try:
        if work.exists():
            shutil.rmtree(work)
        shutil.copytree(source, work, ignore=_COPY_IGNORE, symlinks=False)
        package_root = work if package_dir in {"", "."} else (
            work / Path(*package_dir.strip("/").split("/"))
        )
        if not package_root.is_dir():
            result.error = (
                f"Stryker package_dir {package_dir!r} not found in source "
                "copy; mutation score not measured"
            )
            return result
        env_modules = Path("/workspace/env_cache/node/node_modules")
        copy_modules = package_root / "node_modules"
        if env_modules.is_dir() and not copy_modules.exists():
            try:
                copy_modules.symlink_to(env_modules, target_is_directory=True)
            except OSError:
                pass
        report_rel = "reports/mutation/mutation.json"
        stryker_config = build_stryker_config(
            target_paths=target_paths,
            test_paths=test_paths,
            test_runner=test_runner,
            package_dir=package_dir,
            per_mutant_timeout_seconds=config.per_mutant_timeout_seconds,
            report_path=report_rel,
        )
        if not any(not entry.startswith("!") for entry in stryker_config["mutate"]):
            result.error = (
                "No JS/TS mutation targets inside the approved package "
                "scope; mutation score not measured"
            )
            return result
        (package_root / "stryker.asta.config.json").write_text(
            json.dumps(stryker_config, indent=2), encoding="utf-8"
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.error = "mutation timeout before run phase; score not measured"
            return result
        proc = runner(
            _stryker_argv(), cwd=package_root, timeout=remaining, env=env
        )
        report_path = package_root / Path(*report_rel.split("/"))
        if not report_path.is_file():
            tail = ((proc.stdout or "") + (proc.stderr or ""))[-1000:]
            result.error = (
                f"Stryker run produced no JSON report "
                f"(exit_code={proc.returncode}): {tail.strip()}; "
                "mutation score not measured"
            )
            return result
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        records = parse_stryker_report(payload, package_dir=package_dir)
        approved = set(target_paths)
        records = [r for r in records if r.file in approved]
        result.total_generated = len(records)
        selected, capped = truncate_mutants(records, config.max_mutants)
        result.selected_count = len(selected)
        result.capped = capped
        result.truncated = capped
        result.cap_enforced_before_run = False
        if capped:
            result.notes.append(
                f"Generated {len(records)} mutants exceeded the approved "
                f"cap of {config.max_mutants}; deterministically truncated "
                "after the run (cap_enforced_before_run=false)."
            )
        if not selected:
            result.error = (
                "Stryker generated no mutants for the approved scope; "
                "mutation score not measured"
            )
            return MutationResult.model_validate(result.model_dump())
        result.mutants = selected
        return MutationResult.model_validate(result.model_dump())
    except subprocess.TimeoutExpired:
        result.error = (
            f"Stryker run exceeded the approved {config.timeout_seconds}s "
            "cap; mutation score not measured"
        )
        result.mutants = []
        return MutationResult.model_validate(result.model_dump())
    except Exception as exc:  # structured error, never a fabricated score
        result.error = f"Stryker worker error: {type(exc).__name__}: {exc}"
        result.mutants = []
        return MutationResult.model_validate(result.model_dump())
    finally:
        shutil.rmtree(work, ignore_errors=True)
