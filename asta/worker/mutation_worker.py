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
import ast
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
        if not clean or clean == ".":
            continue
        candidate = work / Path(*clean.split("/"))
        if not candidate.exists():
            continue
        # mutmut's copy_also_copy_files does not create parent dirs
        # for file entries; copy the containing directory instead.
        entry = clean.rsplit("/", 1)[0] if candidate.is_file() and "/" in clean else clean
        if entry not in out:
            out.append(entry)
    for child in sorted(work.iterdir(), key=lambda p: p.name):
        if child.name in source_tops or child.name in {
            "mutants", ".git", ".asta", "node_modules", ".venv",
        }:
            continue
        if child.name not in out:
            out.append(child.name)
    return out


def undecorate_top_level_functions(source: str) -> tuple[str, int]:
    """Rewrite top-level decorators as explicit registration calls.

    mutmut generates NO mutants for decorated functions (its trampoline
    cannot wrap them), so a FastAPI/Flask route-handler file — every
    function decorated — yields zero mutants.  In the sandbox COPY
    only, ``@app.post(...)`` above ``async def calculate`` becomes
    ``calculate = (app.post(...))(calculate)`` after the function,
    which is semantically the same registration and lets mutmut mutate
    the (now undecorated) body.  Returns (new_source, functions_changed);
    unparseable source is returned unchanged.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source, 0
    targets = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.decorator_list
        and node.end_lineno is not None
    ]
    if not targets:
        return source, 0
    lines = source.splitlines()
    for node in sorted(targets, key=lambda n: -n.lineno):
        registrations = []
        for decorator in reversed(node.decorator_list):
            segment = ast.get_source_segment(source, decorator)
            if segment is None:
                return source, 0
            registrations.append(f"{node.name} = ({segment})({node.name})")
        removed = 0
        for decorator in sorted(
            node.decorator_list, key=lambda d: -d.lineno
        ):
            end = decorator.end_lineno or decorator.lineno
            del lines[decorator.lineno - 1:end]
            removed += end - decorator.lineno + 1
        insert_at = (node.end_lineno or node.lineno) - removed
        lines[insert_at:insert_at] = registrations
    return "\n".join(lines) + "\n", len(targets)


def prepare_mutation_targets(work: Path, target_paths: list[str]) -> int:
    """Apply undecorate_top_level_functions to target files in the copy."""
    changed = 0
    for target in target_paths:
        path = work / Path(*target.split("/"))
        if not path.is_file() or path.suffix != ".py":
            continue
        original = path.read_text(encoding="utf-8", errors="replace")
        rewritten, count = undecorate_top_level_functions(original)
        if count:
            path.write_text(rewritten, encoding="utf-8")
            changed += count
    return changed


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
        # No marker filter: test selection is the exact approved
        # files, and a marker expression only risks deselecting
        # everything in mutmut's stats phase (user Docker run:
        # marker mis-extracted as "pytest" from `python -m pytest`,
        # 30 deselected, exit code 5, all 80 mutants unchecked;
        # unmarked generated tests would be dropped the same way).
        # `-o addopts=` likewise neutralizes a project addopts
        # marker filter in the copy.  `marker` is accepted for
        # payload compatibility and intentionally unused.
        + "pytest_add_cli_args=\n    -p\n    no:cacheprovider\n"
        + "    -o\n    addopts=\n"
        + "timeout_multiplier=1.0\n"
        + f"timeout_constant={constant}\n"
        + "use_git_change_detection=false\n"
        + "track_dependencies=false\n"
        # Sandbox hardening (user Docker run: 80/80 mutants errored
        # while the same run measured 75% in a plain venv): the fork
        # server must not pre-import test modules — collection imports
        # module-level clients (e.g. FastAPI TestClient/anyio portals)
        # whose thread/lock state does not survive fork into mutant
        # children under container constraints.  Each child imports
        # fresh instead.  setproctitle (prctl) is likewise disabled
        # under cap_drop/no-new-privileges, and debug logging to a
        # file makes all-error runs diagnosable from the result.
        + "forkserver_warmup=none\n"
        + "use_setproctitle=false\n"
        + "debug=true\n"
        + "log_to_file=true\n"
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
    tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:].strip()
    if proc.returncode != 0:
        sys.stderr.write(tail)
    return (proc.returncode, tail)


def mutmut_root_for(
    target_paths: list[str], test_paths: list[str]
) -> str:
    """Common directory prefix to run mutmut from, or "" for project root.

    mutmut derives mutant keys from the file path (``backend/app.py``
    -> ``backend.app.x_calculate``) while tests in such layouts import
    the module top-level (``from app import app``, with ``backend/`` on
    sys.path), so trampoline hits never match and every mutant errors.
    When targets and tests share a directory prefix, running mutmut
    from that prefix makes path-derived names match import names.
    """
    if not target_paths or not test_paths:
        return ""
    split = [p.split("/") for p in target_paths]
    prefix: list[str] = []
    for parts in zip(*split, strict=False):
        if len(set(parts)) == 1 and len(prefix) < min(
            len(p) for p in split
        ) - 1:
            prefix.append(parts[0])
        else:
            break
    if not prefix:
        return ""
    joined = "/".join(prefix)
    if all(
        t == joined or t.startswith(joined + "/")
        for t in [p.split("::", 1)[0] for p in test_paths]
    ):
        return joined
    return ""


def _rebase(paths: list[str], prefix: str) -> list[str]:
    if not prefix:
        return list(paths)
    out = []
    for path in paths:
        clean, sep, node = path.partition("::")
        rebased = clean[len(prefix) + 1:] if clean.startswith(
            prefix + "/"
        ) else clean
        out.append(rebased + (sep + node if sep else ""))
    return out


def collect_meta(
    work: Path, *, file_prefix: str = ""
) -> dict[str, dict[str, Any]]:
    """file -> .meta payload for every generated mutant file."""
    mutants_dir = work / "mutants"
    out: dict[str, dict[str, Any]] = {}
    if not mutants_dir.is_dir():
        return out
    for meta_path in sorted(mutants_dir.rglob("*.py.meta")):
        rel = meta_path.relative_to(mutants_dir).as_posix()
        source_file = rel[: -len(".meta")]
        if file_prefix:
            source_file = f"{file_prefix}/{source_file}"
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
        undecorated = prepare_mutation_targets(work, target_paths)
        if undecorated:
            result.notes.append(
                f"{undecorated} top-level decorated function(s) rewritten "
                "as explicit registration calls in the sandbox copy "
                "(mutmut generates no mutants for decorated functions, "
                "e.g. FastAPI route handlers); source untouched."
            )
        prefix = mutmut_root_for(target_paths, test_paths)
        mutmut_root = work / Path(*prefix.split("/")) if prefix else work
        if prefix and not mutmut_root.is_dir():
            prefix, mutmut_root = "", work
        if prefix:
            result.notes.append(
                f"mutmut run from {prefix}/ so path-derived mutant "
                "names match the tests' top-level module imports."
            )
        write_mutmut_config(
            mutmut_root,
            target_paths=_rebase(target_paths, prefix),
            test_paths=_rebase(test_paths, prefix),
            per_mutant_timeout_seconds=config.per_mutant_timeout_seconds,
            marker=marker,
        )
        generate_fn = generate or _generate_mutants
        gen = generate_fn(mutmut_root)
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
        meta_by_file = collect_meta(mutmut_root, file_prefix=prefix)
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
                "mutmut generated no mutants for the approved scope "
                f"({', '.join(target_paths)}); mutation score not "
                "measured. mutmut only mutates function bodies and "
                "skips decorated functions/methods — check the scope "
                "contains undecorated functions with mutable code. "
                f"mutmut generation output: {gen_tail[-500:] or '(empty)'}"
            )
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.error = "mutation timeout before run phase; score not measured"
            return result
        # One child at a time: bounded pids/memory/bind-mount
        # contention in the hardened sandbox; the approved total
        # wall-clock cap still bounds the run exactly.
        proc = runner(
            _mutmut_argv("run", "--max-children", "1", *selected),
            cwd=mutmut_root, timeout=remaining, env=env,
        )
        run_tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:].strip()
        if proc.returncode not in (0, 1):
            tail = ((proc.stdout or "") + (proc.stderr or ""))[-1000:]
            result.error = (
                f"mutmut run failed (exit_code={proc.returncode}): {tail.strip()}"
            )
            return result
        meta_by_file = collect_meta(mutmut_root, file_prefix=prefix)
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
                    cwd=mutmut_root, timeout=min(30.0, remaining), env=env,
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
        scored = [m for m in result.mutants
                  if m.status in {"killed", "survived"}]
        errors = [m for m in result.mutants if m.status == "error"]
        if not scored and errors:
            # Diagnosability: an all-error run must say why — first
            # error sample, exit-code distribution, and mutmut's own
            # output/debug-log tails (e.g. clean-test failure leaves
            # every mutant unchecked with exit code None).
            exit_codes: dict[str, int] = {}
            for meta in meta_by_file.values():
                for name, code in (meta.get("exit_code_by_key") or {}).items():
                    if name in selected:
                        exit_codes[str(code)] = exit_codes.get(str(code), 0) + 1
            sample = errors[0]
            debug_tail = ""
            for log_name in ("mutmut-debug.log", ".forkserver-crash.log"):
                log_path = mutmut_root / "mutants" / log_name
                try:
                    if log_path.is_file():
                        debug_tail = log_path.read_text(
                            encoding="utf-8", errors="replace"
                        )[-1000:].strip()
                except OSError:
                    pass
                if debug_tail:
                    break
            result.error = (
                f"mutmut produced no killed/survived mutants "
                f"({len(errors)} error of {len(selected)} selected; "
                f"exit codes {exit_codes}); mutation score not "
                f"measured. First error: {sample.id} "
                f"({sample.reason or 'no reason recorded'}). "
                f"mutmut run output tail: {run_tail[-800:] or '(empty)'}"
                + (f" mutmut debug log tail: {debug_tail[-800:]}"
                   if debug_tail else "")
            )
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
