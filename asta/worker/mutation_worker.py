"""Sandbox mutation worker (M5b): runs mutmut/Stryker on a source copy.

This module executes ONLY inside the Docker worker (fixed argv from the
adapter manifests).  Invariants:

- The read-only source mount (``/workspace/source``) is never written;
  all mutation happens on a copy under ``/workspace/outputs``.
- Scope/caps come from the approval-bound input JSON staged by the
  runner; the target project's own mutmut/Stryker config is overridden
  in the copy so it cannot widen the approved scope.
- The mutant cap is enforced before the mutmut run phase by generating
  mutants first and selecting a deterministic subset.
- Total wall-clock is bounded by the approved timeout; a timeout
  produces a structured error result, never a partial score.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from asta.adapters.mutmut_adapter import parse_meta_file, select_mutants
from asta.mutation.models import (
    MUTMUT_VERSION,
    STRYKER_VERSION,
    MutationConfig,
    MutationResult,
)

SOURCE_ROOT = Path("/workspace/source")
OUTPUTS_ROOT = Path("/workspace/outputs")
_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".asta", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".ruff_cache", "mutants", ".stryker-tmp", "htmlcov",
    "*.pyc",
)
Runner = Callable[..., subprocess.CompletedProcess]


def _run(argv: list[str], *, cwd: Path, timeout: float,
         env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, cwd=str(cwd), timeout=max(1.0, timeout), env=env,
        capture_output=True, text=True, check=False,
    )


def scrub_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for tool subprocesses without the original source path.

    ``/workspace/source`` on PYTHONPATH would let tests import the
    unmutated original instead of the mutated copy, silently inflating
    the score; it is always removed.
    """
    env = dict(base if base is not None else os.environ)
    parts = [
        p for p in env.get("PYTHONPATH", "").split(os.pathsep)
        if p and Path(p) != SOURCE_ROOT
    ]
    if parts:
        env["PYTHONPATH"] = os.pathsep.join(parts)
    else:
        env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("TERM", "dumb")
    return env


def copy_source(source: Path, work: Path) -> Path:
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(source, work, ignore=_COPY_IGNORE, symlinks=False)
    return work


def _strip_ini_section(text: str, section: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    for line in lines:
        match = header_re.match(line)
        if match:
            skipping = match.group(1).strip().lower() == section.lower()
            if skipping:
                continue
        if not skipping:
            out.append(line)
    return "\n".join(out).rstrip() + "\n"


def _strip_toml_section(text: str, section: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    for line in lines:
        match = header_re.match(line)
        if match:
            name = match.group(1).strip()
            skipping = name == section or name.startswith(section + ".")
            if skipping:
                continue
        if not skipping:
            out.append(line)
    return "\n".join(out).rstrip() + "\n"


def source_paths_for(target_paths: list[str]) -> list[str]:
    """mutmut source_paths: top-level dir per target, or the file itself."""
    out: list[str] = []
    for target in target_paths:
        parts = target.split("/")
        entry = parts[0] if len(parts) > 1 else target
        if entry not in out:
            out.append(entry)
    return sorted(out)


def also_copy_for(work: Path, target_paths: list[str],
                  test_paths: list[str]) -> list[str]:
    """Paths mutmut must copy into mutants/ besides the mutated sources.

    Test paths (even inside a source top-level dir) plus every other
    top-level entry, so sibling imports/config/data keep working in the
    mutants tree.  The mutants dir itself and tool state are excluded.
    """
    source_tops = {p.split("/")[0] for p in source_paths_for(target_paths)}
    out: list[str] = []
    for test_path in test_paths:
        clean = test_path.split("::", 1)[0].strip("/")
        if clean and clean != "." and clean not in out:
            if (work / Path(*clean.split("/"))).exists():
                out.append(clean)
    for child in sorted(work.iterdir(), key=lambda p: p.name):
        if child.name in source_tops or child.name in {
            "mutants", ".git", ".asta", "node_modules", ".venv",
        }:
            continue
        if child.name not in out:
            out.append(child.name)
    return out


def write_mutmut_config(
    work: Path,
    *,
    target_paths: list[str],
    test_paths: list[str],
    per_mutant_timeout_seconds: int,
    marker: str | None = None,
) -> Path:
    """Override mutmut config in the COPY with the approved scope/caps."""
    pyproject = work / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        if "[tool.mutmut]" in text:
            pyproject.write_text(
                _strip_toml_section(text, "tool.mutmut"), encoding="utf-8"
            )
    setup_cfg = work / "setup.cfg"
    existing = (
        setup_cfg.read_text(encoding="utf-8", errors="replace")
        if setup_cfg.is_file() else ""
    )
    existing = _strip_ini_section(existing, "mutmut") if existing else ""
    selections = [
        p.split("::", 1)[0] for p in test_paths
        if p and p.split("::", 1)[0] not in {".", ""}
    ]

    def _list_block(key: str, values: list[str]) -> str:
        if not values:
            return ""
        body = "\n    ".join(values)
        return f"{key}=\n    {body}\n"

    # mutmut derives a per-mutant CPU limit from estimated test time x
    # multiplier + constant; there is no absolute per-mutant timeout.
    # multiplier=1 with constant=budget/2 approximates the approved
    # per-mutant budget, and the worker enforces the total wall-clock
    # cap exactly.  This approximation is recorded in result notes.
    constant = max(1.0, per_mutant_timeout_seconds / 2.0)
    section = (
        "[mutmut]\n"
        + _list_block("source_paths", source_paths_for(target_paths))
        + _list_block("only_mutate", sorted(target_paths))
        + _list_block(
            "do_not_mutate",
            ["*/test_*.py", "*/tests/*", "*/conftest.py", "test_*.py"],
        )
        + _list_block("also_copy", also_copy_for(work, target_paths, test_paths))
        + _list_block("pytest_add_cli_args_test_selection", selections)
        + "pytest_add_cli_args=\n    -p\n    no:cacheprovider\n"
        + (f"    -m\n    {marker}\n" if marker else "")
        + "timeout_multiplier=1.0\n"
        + f"timeout_constant={constant}\n"
        + "use_git_change_detection=false\n"
        + "track_dependencies=false\n"
    )
    setup_cfg.write_text(
        (existing.rstrip() + "\n\n" if existing.strip() else "") + section,
        encoding="utf-8",
    )
    return setup_cfg


def _generate_mutants(work: Path) -> int:
    """Generation-only phase using pinned mutmut internals (subprocess).

    Runs in a child process so mutmut's fork/import side effects never
    touch the worker.  Returns the child exit code.
    """
    code = (
        "import os, sys\n"
        "os.chdir(sys.argv[1])\n"
        "from mutmut.__main__ import create_mutants\n"
        "from mutmut.configuration import config\n"
        "from mutmut.utils.file_utils import (\n"
        "    copy_also_copy_files, copy_src_dir, setup_source_paths)\n"
        "from mutmut.__main__ import store_lines_covered_by_tests\n"
        "config()\n"
        "os.makedirs('mutants', exist_ok=True)\n"
        "copy_src_dir()\n"
        "copy_also_copy_files()\n"
        "setup_source_paths()\n"
        "store_lines_covered_by_tests()\n"
        "create_mutants(2)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(work)],
        cwd=str(work), env=scrub_env(), capture_output=True, text=True,
        check=False,
    )
    if proc.returncode != 0:
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:].strip()
        sys.stderr.write(tail)
        return (proc.returncode, tail)
    return proc.returncode


def collect_meta(work: Path) -> dict[str, dict[str, Any]]:
    """file -> .meta payload for every generated mutant file."""
    mutants_dir = work / "mutants"
    out: dict[str, dict[str, Any]] = {}
    if not mutants_dir.is_dir():
        return out
    for meta_path in sorted(mutants_dir.rglob("*.py.meta")):
        rel = meta_path.relative_to(mutants_dir).as_posix()
        source_file = rel[: -len(".meta")]
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            out[source_file] = payload
    return out


def _mutmut_argv(*args: str) -> list[str]:
    exe = shutil.which("mutmut")
    if exe:
        return [exe, *args]
    return [sys.executable, "-m", "mutmut", *args]


def run_mutmut(
    *,
    source: Path,
    outputs: Path,
    config: MutationConfig,
    target_paths: list[str],
    test_paths: list[str],
    marker: str | None = None,
    runner: Runner = _run,
    generate: Callable[[Path], int] | None = None,
) -> MutationResult:
    """Execute one mutmut run on a copy; never writes to ``source``."""
    started = time.monotonic()
    deadline = started + config.timeout_seconds
    source = Path(source).resolve()
    outputs = Path(outputs).resolve()
    outputs.mkdir(parents=True, exist_ok=True)
    work = outputs / "mutation_work"
    result = MutationResult(
        tool="mutmut",
        tool_version=MUTMUT_VERSION,
        capability_id="mutmut_mutation",
        config=config,
        target_paths=list(target_paths),
        test_paths=list(test_paths),
        verified_live=True,
        verification_label="sandbox copy run (mutmut pinned in worker image)",
        notes=[
            "Per-mutant timeout is approximated via mutmut "
            "timeout_multiplier/timeout_constant; the total wall-clock "
            "cap is enforced exactly by the worker.",
            "mutmut does not record which test killed a mutant; "
            "killing_test_node is null.",
        ],
    )
    env = scrub_env()
    try:
        copy_source(source, work)
        write_mutmut_config(
            work,
            target_paths=target_paths,
            test_paths=test_paths,
            per_mutant_timeout_seconds=config.per_mutant_timeout_seconds,
            marker=marker,
        )
        generate_fn = generate or _generate_mutants
        gen = generate_fn(work)
        gen_code, gen_tail = gen if isinstance(gen, tuple) else (gen, "")
        if gen_code != 0:
            hint = ""
            if "No space left" in gen_tail:
                hint = " (Docker disk full: free space and rerun)"
            elif "mutmut" in gen_tail and ("No module" in gen_tail or "not found" in gen_tail):
                hint = " (mutmut missing from worker image: rebuild asta-worker:1.0)"
            result.error = (
                f"mutmut environment/generation error (exit={gen_code}){hint}: "
                f"{gen_tail[-500:]}; mutation score not measured"
            ).strip()
            return result
        meta_by_file = collect_meta(work)
        all_names: list[str] = []
        file_by_name: dict[str, str] = {}
        for file, meta in meta_by_file.items():
            if file not in target_paths:
                continue
            for name in (meta.get("exit_code_by_key") or {}):
                all_names.append(str(name))
                file_by_name[str(name)] = file
        result.total_generated = len(all_names)
        selected, capped = select_mutants(all_names, config.max_mutants)
        result.selected_count = len(selected)
        result.capped = capped
        result.cap_enforced_before_run = True
        if not selected:
            result.error = (
                "mutmut generated no mutants for the approved scope; "
                "mutation score not measured"
            )
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.error = "mutation timeout before run phase; score not measured"
            return result
        proc = runner(
            _mutmut_argv("run", "--max-children", "2", *selected),
            cwd=work, timeout=remaining, env=env,
        )
        if proc.returncode not in (0, 1):
            tail = ((proc.stdout or "") + (proc.stderr or ""))[-1000:]
            result.error = (
                f"mutmut run failed (exit_code={proc.returncode}): {tail.strip()}"
            )
            return result
        meta_by_file = collect_meta(work)
        # Diffs: survivors first (they drive suggested cases), then the
        # rest while time remains.
        records_by_name: dict[str, Any] = {}
        for file, meta in meta_by_file.items():
            if file not in target_paths:
                continue
            for record in parse_meta_file(meta, file=file):
                if record.id in selected:
                    records_by_name[record.id] = record
        ordered = sorted(
            records_by_name.values(),
            key=lambda r: (r.status != "survived", r.file, r.line, r.id),
        )
        for record in ordered:
            remaining = deadline - time.monotonic()
            if remaining <= 2:
                break
            try:
                show = runner(
                    _mutmut_argv("show", record.id),
                    cwd=work, timeout=min(30.0, remaining), env=env,
                )
            except (subprocess.TimeoutExpired, OSError):
                continue
            if show.returncode == 0 and show.stdout:
                diff_lines = [
                    line for line in show.stdout.splitlines()
                    if not line.startswith("# ")
                ]
                diff = "\n".join(diff_lines).strip()
                if diff:
                    from asta.adapters.mutmut_adapter import (
                        operator_from_diff,
                        parse_diff,
                    )

                    record.diff = diff[:4000]
                    record.original, record.mutated = parse_diff(diff)
                    record.operator = operator_from_diff(
                        record.original, record.mutated
                    )
        result.mutants = [records_by_name[name] for name in selected
                          if name in records_by_name]
        # Re-derive counts/score through model validation.
        return MutationResult.model_validate(result.model_dump())
    except subprocess.TimeoutExpired:
        result.error = (
            f"mutmut run exceeded the approved {config.timeout_seconds}s "
            "cap; mutation score not measured"
        )
        result.mutants = []
        return MutationResult.model_validate(result.model_dump())
    except Exception as exc:  # structured error, never a fabricated score
        result.error = f"mutmut worker error: {type(exc).__name__}: {exc}"
        result.mutants = []
        return MutationResult.model_validate(result.model_dump())
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_mutation_input(
    payload: dict[str, Any],
    *,
    source: Path = SOURCE_ROOT,
    outputs: Path = OUTPUTS_ROOT,
) -> MutationResult:
    tool = str(payload.get("tool") or "")
    config = MutationConfig.model_validate(payload.get("config") or {})
    target_paths = [str(p) for p in payload.get("target_paths") or []]
    test_paths = [str(p) for p in payload.get("test_paths") or []]
    if tool == "mutmut":
        return run_mutmut(
            source=source, outputs=outputs, config=config,
            target_paths=target_paths, test_paths=test_paths,
            marker=(str(payload["marker"]) if payload.get("marker") else None),
        )
    if tool == "stryker":
        from asta.worker.stryker_worker import run_stryker

        return run_stryker(
            source=source, outputs=outputs, config=config,
            target_paths=target_paths, test_paths=test_paths,
            test_runner=str(payload.get("test_runner") or "vitest"),
            package_dir=str(payload.get("package_dir") or "."),
        )
    return MutationResult(
        tool="mutmut", tool_version=MUTMUT_VERSION, config=config,
        error=f"Unknown mutation tool {tool!r}; mutation score not measured",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mutation_worker")
    parser.add_argument("--input", required=True)
    args = parser.parse_args(argv)
    input_path = Path(args.input)
    outputs = input_path.parent
    try:
        payload = json.loads(input_path.read_text(encoding="utf-8"))
        result = run_mutation_input(payload, outputs=outputs)
    except Exception as exc:
        tool = "mutmut"
        result = MutationResult(
            tool=tool,  # type: ignore[arg-type]
            tool_version=MUTMUT_VERSION if tool == "mutmut" else STRYKER_VERSION,
            error=f"mutation worker failed: {type(exc).__name__}: {exc}",
        )
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "mutation.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    print(
        f"mutation tool={result.tool} measured={result.measured} "
        f"score={result.score_label()} counts={result.counts}"
    )
    return 0 if not result.error else 1


if __name__ == "__main__":
    raise SystemExit(main())
