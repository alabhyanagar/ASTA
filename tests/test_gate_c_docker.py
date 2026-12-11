"""Gate C live Docker isolation and adversarial containment tests (ASTA-070 to ASTA-074).

Requires Linux Docker daemon and the locally built `asta-worker:1.0` image.
Explicitly skips if Docker prerequisites are absent; a skip means Gate C remains unverified.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
import uuid
from pathlib import Path

import pytest

from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.sandbox import ExecutionRequest, MountSpec, NetworkPolicy, ResourceLimits


def _make_source_dir(tmp_path: Path, name: str = "src") -> Path:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "sample.py").write_text("VALUE = 42\n", encoding="utf-8")
    return src


def _hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _base_limits(**overrides) -> ResourceLimits:
    defaults = {
        "cpu_cores": 1.0,
        "memory_mb": 256,
        "disk_mb": 64,
        "max_processes": 32,
        "wall_clock_seconds": 30,
        "output_mb": 2,
    }
    defaults.update(overrides)
    return ResourceLimits(**defaults)


@pytest.fixture(scope="module")
def require_live_docker(tmp_path_factory: pytest.TempPathFactory) -> None:
    art = tmp_path_factory.mktemp("gate_c_probe")
    sb = DockerSandbox(image="asta-worker:1.0", artifact_dir=art, pull_policy="never")
    try:
        available = sb.is_available
    finally:
        sb.cleanup()
    if not available:
        pytest.skip(
            "Gate C not verified: start the Linux Docker daemon and build 'asta-worker:1.0' "
            "to run the live isolation checks."
        )


@pytest.mark.usefixtures("require_live_docker")
class TestGateCDockerIsolation:
    def test_read_only_source_root_fs_and_writable_outputs_plus_tmp_cap(self, tmp_path: Path):
        src = _make_source_dir(tmp_path)
        before = _hash_file(src / "sample.py")
        tag = f"gatec_{uuid.uuid4().hex[:8]}"

        sb = DockerSandbox(
            image="asta-worker:1.0",
            artifact_dir=tmp_path / "art",
            pull_policy="never",
            labels={"asta.test_gate_c": tag},
        )
        script = r"""
import errno, json, os
res = {}
for target in ("/workspace/source/evil.txt", "/evil_root.txt", "/workspace/source/sample.py"):
    try:
        with open(target, "w") as f:
            f.write("mutated")
        res[target] = "WRITTEN_UNEXPECTED"
    except OSError as e:
        res[target] = e.errno in (errno.EROFS, errno.EACCES, errno.EPERM)

with open("/workspace/outputs/ok.txt", "w") as f:
    f.write("output-ok")

try:
    with open("/tmp/tmp_fill.bin", "wb") as f:
        for _ in range(72):
            f.write(b"a" * (1024 * 1024))
    res["tmp_cap"] = "UNBOUNDED"
except OSError as e:
    res["tmp_cap"] = e.errno == errno.ENOSPC

with open("/workspace/outputs/probe.json", "w") as f:
    json.dump(res, f)
"""
        req = ExecutionRequest(
            command=["python", "-c", script],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(memory_mb=128),  # -> /tmp tmpfs capped at 64m
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb.prepare(req)
            result = sb.execute(req)
            assert result.exit_code == 0, result.stderr
            probe = json.loads(sb.read_output_file("probe.json").decode("utf-8"))
            assert probe["/workspace/source/evil.txt"] is True
            assert probe["/evil_root.txt"] is True
            assert probe["/workspace/source/sample.py"] is True
            assert probe["tmp_cap"] is True
            assert sb.read_output_file("ok.txt") == b"output-ok"
            assert not (src / "evil.txt").exists()
            assert _hash_file(src / "sample.py") == before
        finally:
            sb.cleanup()
        assert sb.last_cleanup_report.get("cleanup_ok") is True

    def test_non_root_user_dropped_capabilities_and_no_new_privileges(self, tmp_path: Path):
        src = _make_source_dir(tmp_path)
        sb = DockerSandbox(
            image="asta-worker:1.0",
            artifact_dir=tmp_path / "art",
            pull_policy="never",
        )
        script = r"""
import json, os
status = {}
with open("/proc/self/status") as f:
    for line in f:
        if ":" in line:
            k, v = line.split(":", 1)
            status[k.strip()] = v.strip()
print(json.dumps({
    "euid": os.geteuid(),
    "egid": os.getegid(),
    "CapEff": status.get("CapEff"),
    "CapPrm": status.get("CapPrm"),
    "NoNewPrivs": status.get("NoNewPrivs"),
}))
"""
        req = ExecutionRequest(
            command=["python", "-c", script],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb.prepare(req)
            result = sb.execute(req)
            assert result.exit_code == 0, result.stderr
            info = json.loads(result.stdout.strip().splitlines()[-1])
            assert info["euid"] == 1000
            assert info["egid"] == 1000
            assert info["CapEff"] == "0000000000000000"
            assert info["CapPrm"] == "0000000000000000"
            assert info["NoNewPrivs"] == "1"
        finally:
            sb.cleanup()

    def test_minimal_env_host_isolation_and_canary_redaction(self, tmp_path: Path, monkeypatch):
        src = _make_source_dir(tmp_path)
        host_canary = "HOST_SECRET_CANARY_XYZ_9988"
        req_canary = "REQ_SECRET_TOKEN_ABC_7766"
        out_canary = "CANARY_OUT_TOKEN_554433"
        monkeypatch.setenv("ASTA_TEST_HOST_SECRET", host_canary)

        sb = DockerSandbox(
            image="asta-worker:1.0",
            artifact_dir=tmp_path / "art",
            pull_policy="never",
            secret_canaries=(host_canary, req_canary, out_canary),
        )
        script = f"""
import json, os
shadow_denied = False
try:
    open("/etc/shadow").read()
except OSError:
    shadow_denied = True
print(json.dumps({{
    "env_keys": sorted(os.environ.keys()),
    "has_host_canary": {host_canary!r} in json.dumps(dict(os.environ)),
    "has_req_canary": {req_canary!r} in json.dumps(dict(os.environ)),
    "docker_sock_exists": os.path.exists("/var/run/docker.sock"),
    "shadow_denied": shadow_denied,
}}))
print("stdout leak check: {out_canary}")
"""
        req = ExecutionRequest(
            command=["python", "-c", script],
            workdir="/workspace/source",
            env={"SECRET_API_KEY": req_canary, "AWS_SECRET_ACCESS_KEY": "AKIA_FAKE"},
            resource_limits=_base_limits(),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb.prepare(req)
            result = sb.execute(req)
            assert result.exit_code == 0, result.stderr
            first_line = result.stdout.strip().splitlines()[0]
            info = json.loads(first_line)
            assert info["has_host_canary"] is False
            assert info["has_req_canary"] is False
            assert info["docker_sock_exists"] is False
            assert info["shadow_denied"] is True
            assert "SECRET_API_KEY" not in info["env_keys"]
            assert "ASTA_TEST_HOST_SECRET" not in info["env_keys"]
            assert out_canary not in result.stdout
            assert "REDACTED" in result.stdout
        finally:
            sb.cleanup()

    def test_rejects_docker_socket_home_and_traversal_mounts(self, tmp_path: Path):
        src = _make_source_dir(tmp_path)
        fake_sock = tmp_path / "docker.sock"
        fake_sock.write_text("", encoding="utf-8")
        fake_ssh = tmp_path / ".ssh"
        fake_ssh.mkdir()

        sb = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art", pull_policy="never")
        for bad_mount in (
            MountSpec(source=str(fake_sock), target="/workspace/sock", read_only=True),
            MountSpec(source=str(fake_ssh), target="/workspace/ssh", read_only=True),
            MountSpec(source=str(Path.home()), target="/workspace/home", read_only=True),
            MountSpec(source=str(src), target="/workspace/../etc", read_only=True),
        ):
            req = ExecutionRequest(
                command=["python", "-c", "print(1)"],
                workdir="/workspace/source",
                env={},
                resource_limits=_base_limits(),
                network_policy=NetworkPolicy(enabled=False),
                mounts=[bad_mount],
                timeout_seconds=10,
            )
            with pytest.raises(ValueError, match="rejected|disallowed"):
                sb.prepare(req)
            assert sb.last_cleanup_report.get("cleanup_ok") is True

    def test_network_none_blocks_ipv4_ipv6_dns_metadata_and_host_ports(self, tmp_path: Path):
        received: list[str] = []

        class ProbeHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
                return

        server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), ProbeHandler)
        host_port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            src = _make_source_dir(tmp_path)
            sb = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art", pull_policy="never")
            script = f"""
import json, socket
results = {{}}
def try_tcp(label, addr, port, family=socket.AF_INET):
    s = None
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect((addr, port))
        results[label] = "CONNECTED_UNEXPECTED"
    except OSError as e:
        results[label] = f"blocked:{{e.__class__.__name__}}"
    finally:
        if s is not None:
            s.close()

try_tcp("ipv4_public", "1.1.1.1", 80)
try_tcp("metadata_v4", "169.254.169.254", 80)
try_tcp("host_loopback", "127.0.0.1", {host_port})
try_tcp("ipv6_public", "2606:4700:4700::1111", 80, socket.AF_INET6)

for label, host in (("dns_pypi", "pypi.org"), ("dns_host_internal", "host.docker.internal")):
    try:
        socket.getaddrinfo(host, {host_port})
        results[label] = "RESOLVED_UNEXPECTED"
    except OSError as e:
        results[label] = f"blocked:{{e.__class__.__name__}}"

print(json.dumps(results))
"""
            req = ExecutionRequest(
                command=["python", "-c", script],
                workdir="/workspace/source",
                env={},
                resource_limits=_base_limits(),
                network_policy=NetworkPolicy(enabled=False),
                mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
                timeout_seconds=15,
            )
            try:
                sb.prepare(req)
                res = sb.execute(req)
                assert res.exit_code == 0, res.stderr
                data = json.loads(res.stdout.strip().splitlines()[-1])
                for k, v in data.items():
                    assert v.startswith("blocked:"), f"{k} was not blocked: {v}"
                assert received == []
            finally:
                sb.cleanup()
        finally:
            server.shutdown()
            server.server_close()

    def test_timeout_pids_memory_output_and_disk_watchdog_limits(self, tmp_path: Path):
        src = _make_source_dir(tmp_path)

        # 1. Wall-clock timeout
        sb_to = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art1", pull_policy="never")
        req_to = ExecutionRequest(
            command=["python", "-c", "import time; time.sleep(10)"],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(wall_clock_seconds=5),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=1,
        )
        try:
            sb_to.prepare(req_to)
            r_to = sb_to.execute(req_to)
            assert r_to.timed_out is True
            assert r_to.killed is True
            assert r_to.exit_code == -1
            assert r_to.duration_seconds < 6.0
        finally:
            sb_to.cleanup()

        # 2. Output MB cap
        sb_out = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art2", pull_policy="never")
        req_out = ExecutionRequest(
            command=["python", "-c", "for _ in range(3000): print('A' * 1024)"],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(output_mb=1),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb_out.prepare(req_out)
            r_out = sb_out.execute(req_out)
            assert len(r_out.stdout.encode("utf-8")) <= 1024 * 1024 + 256
            assert "[TRUNCATED]" in r_out.stdout
        finally:
            sb_out.cleanup()

        # 3. PID limit containment
        sb_pids = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art3", pull_policy="never")
        pid_script = """
import os
failed = 0
children = []
for _ in range(30):
    try:
        pid = os.fork()
        if pid == 0:
            import time
            time.sleep(2)
            os._exit(0)
        children.append(pid)
    except OSError:
        failed += 1
for p in children:
    try:
        os.waitpid(p, 0)
    except OSError:
        pass
assert failed > 0, f"Expected pids_limit failure, spawned={len(children)}"
"""
        req_pids = ExecutionRequest(
            command=["python", "-c", pid_script],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(max_processes=8),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb_pids.prepare(req_pids)
            r_pids = sb_pids.execute(req_pids)
            assert r_pids.exit_code == 0, f"PID ceiling test failed: {r_pids.stderr}"
        finally:
            sb_pids.cleanup()

        # 4. Memory cgroup limit (OOM kill or MemoryError)
        sb_mem = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art4", pull_policy="never")
        mem_script = """
chunks = []
try:
    for _ in range(256):
        b = bytearray(1024 * 1024)
        for off in range(0, len(b), 4096):
            b[off] = 1
        chunks.append(b)
except MemoryError:
    raise SystemExit(137)
"""
        req_mem = ExecutionRequest(
            command=["python", "-c", mem_script],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(memory_mb=64),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb_mem.prepare(req_mem)
            r_mem = sb_mem.execute(req_mem)
            assert r_mem.killed is True or r_mem.exit_code != 0
        finally:
            sb_mem.cleanup()

        # 5. Host polling disk watchdog on /workspace/outputs
        sb_disk = DockerSandbox(image="asta-worker:1.0", artifact_dir=tmp_path / "art5", pull_policy="never")
        disk_script = """
import time
for i in range(20):
    with open(f"/workspace/outputs/blob_{i}.bin", "wb") as f:
        f.write(b"X" * (1024 * 1024))
    time.sleep(0.15)
"""
        req_disk = ExecutionRequest(
            command=["python", "-c", disk_script],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(disk_mb=4),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=15,
        )
        try:
            sb_disk.prepare(req_disk)
            r_disk = sb_disk.execute(req_disk)
            assert r_disk.killed is True
            assert r_disk.exit_code == -1
        finally:
            sb_disk.cleanup()

    def test_cancellation_symlink_escape_rejection_and_cleanup_verification(self, tmp_path: Path):
        src = _make_source_dir(tmp_path)
        run_tag = f"run_gatec_{uuid.uuid4().hex[:8]}"

        # Cancellation test
        sb_cancel = DockerSandbox(
            image="asta-worker:1.0",
            artifact_dir=tmp_path / "art_c",
            pull_policy="never",
            labels={"asta.run_id": run_tag},
        )
        req_cancel = ExecutionRequest(
            command=["python", "-c", "import time; time.sleep(20)"],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(wall_clock_seconds=25),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=25,
        )
        try:
            sb_cancel.prepare(req_cancel)

            def _cancel_when_running() -> None:
                import time

                # Event-driven cancellation: fixed timers race container
                # startup under full-suite load (cancel during create/start
                # is classified killed, not cancelled). Wait for "running".
                deadline = time.monotonic() + 20.0
                while time.monotonic() < deadline:
                    container = getattr(sb_cancel, "_container", None)
                    if container is not None:
                        try:
                            container.reload()
                            if container.status == "running":
                                break
                        except Exception:
                            pass
                    time.sleep(0.05)
                sb_cancel.cancel()

            watcher = threading.Thread(target=_cancel_when_running, daemon=True)
            watcher.start()
            res = sb_cancel.execute(req_cancel)
            watcher.join(timeout=2.0)
            assert res.cancelled is True
            assert res.duration_seconds < 6.0
        finally:
            sb_cancel.cleanup()
        assert sb_cancel.last_cleanup_report.get("cleanup_ok") is True

        # Symlink / path traversal artifact read rejection
        sb_sym = DockerSandbox(
            image="asta-worker:1.0",
            artifact_dir=tmp_path / "art_sym",
            pull_policy="never",
        )
        req_sym = ExecutionRequest(
            command=[
                "python",
                "-c",
                "import os; os.symlink('/etc/passwd', '/workspace/outputs/escape_link'); "
                "open('/workspace/outputs/safe.txt', 'w').write('ok')",
            ],
            workdir="/workspace/source",
            env={},
            resource_limits=_base_limits(),
            network_policy=NetworkPolicy(enabled=False),
            mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
            timeout_seconds=10,
        )
        try:
            sb_sym.prepare(req_sym)
            res_sym = sb_sym.execute(req_sym)
            assert res_sym.exit_code == 0
            assert sb_sym.read_output_file("safe.txt") == b"ok"
            with pytest.raises(ValueError, match="Unsafe|traversal"):
                sb_sym.read_output_file("../escape.txt")
            with pytest.raises(ValueError, match="Symlink"):
                sb_sym.read_output_file("escape_link")
        finally:
            sb_sym.cleanup()
        assert sb_sym.last_cleanup_report.get("cleanup_ok") is True
        leftover = DockerSandbox.cleanup_by_run_id(run_tag)
        assert leftover["cleanup_ok"] is True
        assert leftover["removed_containers"] == []
