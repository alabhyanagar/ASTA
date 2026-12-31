"""M5b fix: mutmut stats phase deselected every test (exit code 5).

User Docker run: stats pytest reported "30 deselected", mutmut
"failed to collect stats. runner returned 5", all 80 mutants not
checked.  Root cause: the planner extracted the marker from
``python -m pytest ... -m unit`` by taking the FIRST ``-m``, yielding
marker ``"pytest"``.  Fixes: extract the marker after the ``pytest``
token, and drop the marker filter from the mutmut config entirely
(test selection is the exact approved files; a marker only risks
deselecting unmarked generated tests), overriding project addopts.
"""

from __future__ import annotations

from pathlib import Path

from asta.planner_specs import pytest_marker_from_argv
from asta.worker.mutation_worker import write_mutmut_config


def test_marker_extraction_skips_interpreter_module_flag() -> None:
    argv = [
        "python", "-m", "pytest", "-q", "--tb=short",
        "-m", "unit", "backend/tests/unit/test_calc.py",
    ]
    assert pytest_marker_from_argv(argv) == "unit"


def test_marker_extraction_without_marker() -> None:
    assert pytest_marker_from_argv(
        ["python", "-m", "pytest", "-q", "tests/test_app.py"]
    ) is None
    assert pytest_marker_from_argv([]) is None


def test_mutmut_config_has_no_marker_filter(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def f(a, b):\n    return a + b\n")
    (tmp_path / "test_app.py").write_text("def test_f():\n    assert True\n")
    # Even a (bogus) marker in the payload must not reach pytest.
    cfg = write_mutmut_config(
        tmp_path,
        target_paths=["app.py"],
        test_paths=["test_app.py"],
        per_mutant_timeout_seconds=60,
        marker="pytest",
    )
    text = cfg.read_text()
    assert "pytest_add_cli_args_test_selection" in text
    assert "test_app.py" in text
    assert "\n    -m\n" not in text
    assert "addopts=" in text  # project addopts marker filter overridden
