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


def test_doctor_cli_registered():
    from click.testing import CliRunner

    from asta.cli import cli

    result = CliRunner().invoke(cli, ["doctor", "--help"])
    assert result.exit_code == 0
    assert "--wheel" in result.output
