"""M5b fix: mutmut zero mutants on decorated route-handler files.

Root cause (user Windows run, PolyCalc backend/app.py): mutmut
generates no mutants for decorated functions, and both FastAPI
handlers are decorated.  Second layer: path-derived mutant keys
(backend.app.x) never match tests importing top-level ``app``.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

from asta.mutation.models import MutationConfig
from asta.worker.mutation_worker import (
    also_copy_for,
    mutmut_root_for,
    run_mutmut,
    undecorate_top_level_functions,
)

HANDLER = '''\
class Router:
    def post(self, path, **kw):
        def register(fn):
            fn.route = path
            return fn
        return register


app = Router()


@app.post("/calc", response_model=dict)
async def calculate(a, b):
    return {"result": a + b}


def plain(a, b):
    return a - b
'''


def test_undecorate_rewrites_registration_and_preserves_semantics() -> None:
    rewritten, count = undecorate_top_level_functions(HANDLER)
    assert count == 1
    assert '@app.post' not in rewritten
    assert 'calculate = (app.post("/calc", response_model=dict))(calculate)' in rewritten
    namespace: dict = {}
    exec(rewritten, namespace)  # noqa: S102 - fixture code under test
    assert namespace["calculate"].route == "/calc"


def test_undecorate_noop_and_syntax_error() -> None:
    assert undecorate_top_level_functions("def f():\n    return 1\n")[1] == 0
    assert undecorate_top_level_functions("def broken(:\n")[1] == 0


def test_mutmut_root_for_shared_prefix_only() -> None:
    assert mutmut_root_for(
        ["backend/app.py"], ["backend/tests/unit/test_calc.py"]
    ) == "backend"
    assert mutmut_root_for(["src/calc.py"], ["tests/test_calc.py"]) == ""
    assert mutmut_root_for(["calc.py"], ["test_calc.py"]) == ""
    assert mutmut_root_for(
        ["backend/app.py", "backend/util.py"], ["backend/tests/t.py"]
    ) == "backend"


def test_also_copy_uses_parent_dirs_for_test_files(tmp_path: Path) -> None:
    (tmp_path / "tests" / "generated").mkdir(parents=True)
    (tmp_path / "tests" / "generated" / "test_x.py").write_text("x=1\n")
    (tmp_path / "app.py").write_text("x=1\n")
    entries = also_copy_for(tmp_path, ["app.py"], ["tests/generated/test_x.py"])
    assert "tests/generated" in entries
    assert "tests/generated/test_x.py" not in entries


def test_zero_mutants_error_is_diagnosable(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("x = 1\n")

    def fake_generate(work: Path) -> tuple[int, str]:
        return 0, "backend/app.py\nno mutants here"

    result = run_mutmut(
        source=source,
        outputs=tmp_path / "outputs",
        config=MutationConfig(target_paths=["app.py"]),
        target_paths=["app.py"],
        test_paths=["test_app.py"],
        generate=fake_generate,
        runner=lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""),
    )
    assert result.measured is False
    assert "no mutants" in result.error
    assert "decorated" in result.error
    assert "no mutants here" in result.error  # mutmut output surfaced


@pytest.mark.skipif(
    importlib.util.find_spec("mutmut") is None,
    reason="mutmut not installed (worker image only)",
)
def test_real_mutmut_decorated_handler_backend_layout(tmp_path: Path) -> None:
    source = tmp_path / "proj"
    (source / "backend" / "tests" / "unit").mkdir(parents=True)
    (source / "backend" / "app.py").write_text(HANDLER)
    (source / "backend" / "tests" / "unit" / "test_calc.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
        "import asyncio\n"
        "import pytest\n"
        "from app import calculate, plain\n"
        "pytestmark = [pytest.mark.unit]\n"
        "def test_calc():\n"
        "    assert asyncio.run(calculate(2, 3)) == {'result': 5}\n"
        "    assert plain(5, 2) == 3\n"
    )
    (source / "pyproject.toml").write_text(
        '[project]\nname="fixture"\nversion="0.1.0"\n'
        "[tool.pytest.ini_options]\n"
        'markers=["unit: unit"]\n'
    )
    result = run_mutmut(
        source=source,
        outputs=tmp_path / "outputs",
        config=MutationConfig(
            target_paths=["backend/app.py"],
            max_mutants=50,
            timeout_seconds=300,
            per_mutant_timeout_seconds=60,
        ),
        target_paths=["backend/app.py"],
        test_paths=["backend/tests/unit/test_calc.py"],
        marker="unit",
    )
    assert result.error == ""
    assert result.total_generated > 0
    assert result.measured is True
    assert result.mutation_score is not None
    assert all(m.file == "backend/app.py" for m in result.mutants)
    # Source untouched: decorator still in the original.
    assert "@app.post" in (source / "backend" / "app.py").read_text()
