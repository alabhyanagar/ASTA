import zipfile
from pathlib import Path

from asta.doctor import run_doctor, wheel_build_smoke


def _runner_ok(argv, *, timeout=20):
    if argv[:2] == ["docker", "info"]:
        return 0, "27.0.0\n", ""
    if argv[:3] == ["docker", "image", "inspect"]:
        return (0, "[]", "") if argv[3] == "asta-worker:1.0" else (1, "", "no such image")
    return 0, "", ""


def test_doctor_ok_with_warnings_and_fix_commands(tmp_path):
    result = run_doctor(workspace=tmp_path, runner=_runner_ok,
                        which=lambda t: "/usr/bin/docker",
                        disk_free=50 * 1024**3, port_free=True)
    assert result["ok"] is True
    android = next(c for c in result["checks"]
                   if c["name"] == "image:asta-worker-android:1.0")
    assert android["status"] == "warn"
    assert "Dockerfile.android" in android["fix"]
    assert any(c["name"] == "ios_host_gate" for c in result["checks"])


def test_doctor_fails_without_docker(tmp_path):
    result = run_doctor(workspace=tmp_path, runner=_runner_ok,
                        which=lambda t: None,
                        disk_free=1024**3, port_free=False)
    assert result["ok"] is False
    docker = next(c for c in result["checks"] if c["name"] == "docker_cli")
    assert "Docker Desktop" in docker["fix"]
    port = next(c for c in result["checks"] if c["name"].startswith("port:"))
    assert "asta serve --port" in port["fix"]


def test_wheel_smoke_warns_outside_repo(tmp_path):
    check = wheel_build_smoke(tmp_path)
    assert check["status"] == "warn"
    assert "asta doctor --wheel" in check["fix"]


def _write_wheel(out_dir):
    wheel = Path(out_dir) / "asta-2.6.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as zf:
        for name in ("asta/cli.py", "asta/mobile/models.py", "asta/doctor.py",
                     "asta-2.6.0.dist-info/entry_points.txt"):
            zf.writestr(name, "")


def _repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    return tmp_path


def test_wheel_smoke_prefers_uv_build_without_pip(tmp_path):
    calls = []

    def runner(argv, *, timeout=20):
        calls.append(argv)
        if argv[1:3] == ["build", "--wheel"]:
            _write_wheel(argv[argv.index("--out-dir") + 1])
            return 0, "Successfully built", ""
        return 1, "", "No module named pip"

    check = wheel_build_smoke(_repo(tmp_path), runner=runner,
                              which=lambda t: "/usr/bin/uv" if t == "uv" else None)
    assert check["status"] == "ok"
    assert "via uv build" in check["detail"]
    assert len(calls) == 1  # pip never attempted


def test_wheel_smoke_falls_back_build_then_pip(tmp_path):
    calls = []

    def runner(argv, *, timeout=20):
        calls.append(argv)
        if argv[1:3] == ["-m", "build"]:
            return 1, "", "No module named build"
        if argv[1:3] == ["-m", "pip"]:
            _write_wheel(argv[argv.index("-w") + 1])
            return 0, "", ""
        return 1, "", "unexpected"

    check = wheel_build_smoke(_repo(tmp_path), runner=runner,
                              which=lambda t: None)
    assert check["status"] == "ok"
    assert "via python -m pip wheel" in check["detail"]
    assert [c[2] for c in calls] == ["build", "pip"]


def test_wheel_smoke_all_builders_fail_fix_names_uv(tmp_path):
    def runner(argv, *, timeout=20):
        return 1, "", "No module named pip"

    check = wheel_build_smoke(_repo(tmp_path), runner=runner,
                              which=lambda t: None)
    assert check["status"] == "fail"
    assert "uv build --wheel" in check["fix"]
    assert "pip install -e" not in check["fix"]


def test_doctor_cli_registered():
    from click.testing import CliRunner

    from asta.cli import cli

    result = CliRunner().invoke(cli, ["doctor", "--help"])
    assert result.exit_code == 0
    assert "--wheel" in result.output
