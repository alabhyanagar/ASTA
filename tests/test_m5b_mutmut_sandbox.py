"""M5b fix: mutmut all-error in Docker (80/80 error, score unmeasured).

Same code measured 75% in a plain venv.  Sandbox hardening: fork
server must not pre-import test modules (module-level TestClient /
anyio portal state across fork), setproctitle off under cap_drop,
one child at a time, and all-error results must surface the first
error sample + mutmut output instead of bare counts.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from asta.mutation.models import MutationConfig
from asta.worker.mutation_worker import run_mutmut, write_mutmut_config


def test_mutmut_config_sandbox_hardening(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def f(a, b):\n    return a + b\n")
    (tmp_path / "test_app.py").write_text("def test_f():\n    assert True\n")
    cfg = write_mutmut_config(
        tmp_path,
        target_paths=["app.py"],
        test_paths=["test_app.py"],
        per_mutant_timeout_seconds=60,
        marker="unit",
    )
    text = cfg.read_text()
    assert "forkserver_warmup=none" in text
    assert "use_setproctitle=false" in text
    assert "log_to_file=true" in text


def test_all_error_result_surfaces_sample_and_output(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("def f(a, b):\n    return a + b\n")
    (source / "test_app.py").write_text("def test_f():\n    assert True\n")
    argv_seen: list[list[str]] = []

    def fake_generate(work: Path) -> tuple[int, str]:
        meta_dir = work / "mutants"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "app.py.meta").write_text(json.dumps({
            "exit_code_by_key": {
                "app.x_f__mutmut_1": None,
                "app.x_f__mutmut_2": None,
            },
            "source_span_by_key": {},
            "durations_by_key": {},
        }))
        (meta_dir / "mutmut-debug.log").write_text(
            "clean test exploded: ImportError: no module named app\n"
        )
        return 0, "generated"

    def fake_runner(argv, **kwargs):
        argv_seen.append(list(argv))
        if "show" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(
            argv, 1, "Running clean tests\nFailed to run clean test\n", ""
        )

    result = run_mutmut(
        source=source,
        outputs=tmp_path / "outputs",
        config=MutationConfig(target_paths=["app.py"]),
        target_paths=["app.py"],
        test_paths=["test_app.py"],
        generate=fake_generate,
        runner=fake_runner,
    )
    assert result.measured is False
    assert result.counts["error"] == 2
    assert "no killed/survived" in result.error
    assert "app.x_f__mutmut_1" in result.error  # first error sample
    assert "not checked" in result.error
    assert "Failed to run clean test" in result.error  # run output tail
    assert "ImportError" in result.error  # debug log tail
    run_argv = next(a for a in argv_seen if "run" in a)
    assert run_argv[run_argv.index("--max-children") + 1] == "1"
