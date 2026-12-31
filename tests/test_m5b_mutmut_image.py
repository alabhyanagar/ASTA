"""mutmut baked into worker image; no per-run install; clear env errors."""

from pathlib import Path

from asta.mutation.models import MUTMUT_VERSION, MutationConfig
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.mutation_worker import run_mutmut

ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_pins_mutmut():
    assert f"mutmut=={MUTMUT_VERSION}" in (ROOT / "asta/worker/Dockerfile").read_text()


def test_install_command_has_no_mutmut():
    sb = DockerSandbox.__new__(DockerSandbox)
    cmd = sb._build_install_command(
        ["true"],
        ["requirements.txt"],
        adapter_id="mutmut_adapter",
        package_dir=".",
        has_env_cache=True,
    )
    assert not any("mutmut" in str(x) for x in cmd)


def test_generation_disk_error_surfaced(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("x=1\n")
    res = run_mutmut(
        source=src,
        outputs=tmp_path / "out",
        config=MutationConfig(),
        target_paths=["app.py"],
        test_paths=[],
        generate=lambda work: (1, "OSError: [Errno 28] No space left on device"),
    )
    assert "Docker disk full" in res.error and "no mutants" not in res.error
