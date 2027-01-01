"""Infrastructure sidecars for ASTA - ephemeral test containers with deterministic seeds."""

from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException

from asta.worker.docker_sandbox import resolve_docker_base_url
from asta.worker.sandbox import MountSpec


@dataclass(frozen=True)
class SidecarSpec:
    """Specification for an infrastructure sidecar."""
    name: str
    image: str
    port: int
    env: dict[str, str] = field(default_factory=dict)
    volumes: list[str] = field(default_factory=list)
    health_check: dict[str, Any] = field(default_factory=dict)
    seed: str | None = None  # Deterministic seed for reproducible state
    reset_cmd: str | None = None  # Command to reset to known state
    init_script: str | None = None  # Initialization script
    # M5b http_mock: override image entrypoint/command (allowlisted argv,
    # never a shell string) and read-only host mounts "host:container:ro".
    entrypoint: list[str] | None = None
    command: list[str] | None = None
    aliases: list[str] = field(default_factory=list)


# Predefined sidecar specifications
POSTGRES_SIDECAR = SidecarSpec(
    name="postgres",
    image="postgres:16-alpine",
    port=5432,
    env={
        "POSTGRES_USER": "test",
        "POSTGRES_PASSWORD": "test",
        "POSTGRES_DB": "testdb",
    },
    health_check={
        "test": ["CMD-SHELL", "pg_isready -U test -d testdb"],
        "interval": 5_000_000_000,  # 5 seconds in nanoseconds
        "timeout": 3_000_000_000,
        "retries": 10,
    },
    seed="postgres-test-seed",
    reset_cmd="psql -U test -d testdb -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'",
    init_script="""
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
""",
)

REDIS_SIDECAR = SidecarSpec(
    name="redis",
    image="redis:7-alpine",
    port=6379,
    env={},
    health_check={
        "test": ["CMD", "redis-cli", "ping"],
        "interval": 2_000_000_000,
        "timeout": 1_000_000_000,
        "retries": 10,
    },
    seed="redis-test-seed",
    reset_cmd="FLUSHALL",
)

MYSQL_SIDECAR = SidecarSpec(
    name="mysql",
    image="mysql:8.0",
    port=3306,
    env={
        "MYSQL_ROOT_PASSWORD": "test",
        "MYSQL_DATABASE": "testdb",
        "MYSQL_USER": "test",
        "MYSQL_PASSWORD": "test",
    },
    health_check={
        "test": ["CMD", "mysqladmin", "ping", "-h", "localhost"],
        "interval": 10_000_000_000,
        "timeout": 5_000_000_000,
        "retries": 15,
    },
    seed="mysql-test-seed",
    reset_cmd="mysql -u test -ptest testdb -e 'DROP DATABASE testdb; CREATE DATABASE testdb;'",
)

KAFKA_SIDECAR = SidecarSpec(
    name="kafka",
    image="confluentinc/cp-kafka:7.5.0",
    port=9092,
    env={
        "KAFKA_BROKER_ID": "1",
        "KAFKA_ZOOKEEPER_CONNECT": "zookeeper:2181",
        "KAFKA_ADVERTISED_LISTENERS": "PLAINTEXT://kafka:9092",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
    },
    health_check={
        "test": ["CMD-SHELL", "kafka-broker-api-versions --bootstrap-server localhost:9092"],
        "interval": 10_000_000_000,
        "timeout": 10_000_000_000,
        "retries": 10,
    },
    seed="kafka-test-seed",
)

ZOOKEEPER_SIDECAR = SidecarSpec(
    name="zookeeper",
    image="confluentinc/cp-zookeeper:7.5.0",
    port=2181,
    env={
        "ZOOKEEPER_CLIENT_PORT": "2181",
        "ZOOKEEPER_TICK_TIME": "2000",
    },
    health_check={
        "test": ["CMD", "nc", "-z", "localhost", "2181"],
        "interval": 5_000_000_000,
        "timeout": 3_000_000_000,
        "retries": 10,
    },
)


# Registry of available sidecars
SIDECAR_REGISTRY = {
    "postgres": POSTGRES_SIDECAR,
    "redis": REDIS_SIDECAR,
    "mysql": MYSQL_SIDECAR,
    "kafka": KAFKA_SIDECAR,
    "zookeeper": ZOOKEEPER_SIDECAR,
}


# M5b: built-in HTTP stub sidecar.  Uses the ASTA worker image (which
# already carries /opt/asta) so no new heavy image is required; rebuild
# asta-worker:1.0 after upgrading ASTA.  Sandbox-network only.
HTTP_MOCK_IMAGE = "asta-worker:1.0"
# Optional WireMock runtime (opt-in, pre-pull required, labelled in
# reports; ASTA does not verify it live).
WIREMOCK_IMAGE = "wiremock/wiremock:3.9.1"


def http_mock_spec(service: str, stubs_host_path: str) -> SidecarSpec:
    from asta.mocks.models import dns_name_for_service

    return SidecarSpec(
        name=f"http_mock:{service}",
        image=HTTP_MOCK_IMAGE,
        port=8080,
        env={"ASTA_MOCK_STUBS_FILE": "/opt/asta-mocks/stubs.json",
             "ASTA_MOCK_PORT": "8080", "PYTHONPATH": "/opt/asta"},
        volumes=[f"{stubs_host_path}:/opt/asta-mocks/stubs.json:ro"],
        health_check={
            "test": ["CMD", "python", "-c",
                     "import urllib.request; "
                     "urllib.request.urlopen("
                     "'http://127.0.0.1:8080/__asta/health', timeout=2)"],
            "interval": 2_000_000_000, "timeout": 3_000_000_000,
            "retries": 15, "start_period": 2_000_000_000,
        },
        seed=f"http-mock-{service}",
        entrypoint=["python", "-m", "asta.mocks.server"],
        aliases=[dns_name_for_service(service)],
    )


def wiremock_spec(service: str, mappings_host_dir: str) -> SidecarSpec:
    from asta.mocks.models import dns_name_for_service

    return SidecarSpec(
        name=f"wiremock:{service}",
        image=WIREMOCK_IMAGE,
        port=8080,
        volumes=[f"{mappings_host_dir}:/home/wiremock/mappings:ro"],
        health_check={
            "test": ["CMD-SHELL",
                     "wget -qO- http://127.0.0.1:8080/__admin/health || exit 1"],
            "interval": 2_000_000_000, "timeout": 3_000_000_000,
            "retries": 15, "start_period": 5_000_000_000,
        },
        seed=f"wiremock-{service}",
        aliases=[dns_name_for_service(service)],
    )


class SidecarManager:
    """Manages lifecycle of infrastructure sidecars."""

    def __init__(
        self,
        docker_client: docker.DockerClient | None = None,
        network_name: str | None = None,
        docker_socket: str | None = None,
        run_id: str | None = None,
    ):
        self._docker_client = docker_client
        self._docker_socket = docker_socket or resolve_docker_base_url()
        self._network_name = network_name
        self._network = None
        self._run_id = run_id or ""
        self._containers: dict[str, docker.models.containers.Container] = {}
        self._sidecar_specs: dict[str, SidecarSpec] = {}
        self._sidecar_envs: dict[str, dict[str, str]] = {}
        self._lock = threading.RLock()

    def attach_existing_network(self, network_name: str) -> None:
        """Bind this manager to an existing run-scoped Docker bridge network."""
        with self._lock:
            self._network_name = network_name
            self._network = self._client.networks.get(network_name)

    @property
    def _client(self) -> docker.DockerClient:
        if self._docker_client is None:
            self._docker_client = docker.DockerClient(base_url=self._docker_socket)
        return self._docker_client

    def create_network(self, network_name: str | None = None, *, internal: bool = True) -> str:
        """Create an isolated Docker bridge network for sidecars and workers."""
        if network_name is None:
            network_name = f"asta-sidecar-{uuid.uuid4().hex[:8]}"

        self._network_name = network_name
        labels = {"asta.managed": "true", "asta.type": "sidecar-network"}
        if self._run_id:
            labels["asta.run_id"] = self._run_id
        try:
            network = self._client.networks.create(
                name=network_name,
                driver="bridge",
                internal=internal,
                enable_ipv6=False,
                attachable=False,
                labels=labels,
            )
            self._network = network
            return network_name
        except APIError as exc:
            raise RuntimeError(f"Failed to create sidecar network: {exc}") from exc

    def _ensure_image(self, image: str) -> None:
        """Require a pre-pulled sidecar image (pull_policy=never invariant).

        ASTA never pulls arbitrary mutable tags at run time; the operator
        pre-pulls pinned images exactly like worker images.
        """
        try:
            self._client.images.get(image)
        except Exception as exc:
            raise RuntimeError(
                f"Sidecar image {image} is not present locally; pre-pull it "
                f"(docker pull {image}). ASTA does not pull images at run time."
            ) from exc

    def start_sidecar(
        self,
        name: str,
        spec: SidecarSpec | None = None,
        seed: str | None = None,
    ) -> docker.models.containers.Container:
        """Start a sidecar container without overriding its image entrypoint."""
        if spec is None:
            spec = SIDECAR_REGISTRY.get(name)
            if spec is None:
                raise ValueError(f"Unknown sidecar: {name}. Available: {list(SIDECAR_REGISTRY.keys())}")

        with self._lock:
            if name in self._containers:
                raise ValueError(f"Sidecar already running: {name}")
        actual_seed = seed or spec.seed or f"{name}-{uuid.uuid4().hex[:8]}"
        env = dict(spec.env)
        env["ASTA_SIDECAR_SEED"] = actual_seed
        self._sidecar_envs[name] = env

        health_config = spec.health_check or {}
        healthcheck = None
        if health_config:
            healthcheck = {
                "test": health_config.get("test", ["CMD", "true"]),
                "interval": health_config.get("interval", 5_000_000_000),
                "timeout": health_config.get("timeout", 3_000_000_000),
                "retries": health_config.get("retries", 10),
                "start_period": health_config.get("start_period", 10_000_000_000),
            }

        mounts = []
        for vol in spec.volumes:
            if vol.startswith("/") or (len(vol) > 2 and vol[1] == ":"):
                # host:container[:ro] (Windows host paths contain a colon)
                read_only = vol.endswith(":ro")
                core = vol[:-3] if read_only else vol
                if len(core) > 2 and core[1] == ":":
                    host_raw, _, container_path = core[2:].partition(":")
                    host_raw = core[:2] + host_raw
                else:
                    host_raw, _, container_path = core.partition(":")
                parts = [host_raw, container_path]
                host_path = Path(parts[0]).resolve()
                _home = Path.home().resolve()
                if (
                    str(host_path) in {"/", "/etc", "/var", "/var/run", "/home", "/root"}
                    or host_path == _home
                    or _home in host_path.parents and host_path.name in {".ssh", ".aws", ".gnupg"}
                    or any(part in {".ssh", ".aws", ".gnupg"} for part in host_path.parts)
                ):
                    raise ValueError(f"Refusing sensitive sidecar volume source: {host_path}")
                container_path = parts[1] if len(parts) > 1 and parts[1] else parts[0]
                mounts.append(MountSpec(
                    source=str(host_path),
                    target=container_path,
                    read_only=read_only,
                ))
            else:
                mounts.append(MountSpec(
                    source=vol,
                    target=vol,
                    read_only=False,
                    mount_type="volume",
                ))

        self._ensure_image(spec.image)

        if self._network_name is None:
            self.create_network(internal=True)

        labels = {
            "asta.managed": "true",
            "asta.type": "sidecar",
            "asta.sidecar": name,
            "asta.seed": actual_seed,
        }
        if self._run_id:
            labels["asta.run_id"] = self._run_id

        # Register DNS aliases at container-create time via
        # networking_config.  Creating with network_mode=<net> and then
        # calling network.connect(aliases=...) afterwards fails with
        # "already exists in network" (swallowed), so aliases such as
        # mock-default never resolved and journal stayed empty
        # (manual M5b finding).  Only valid DNS labels are used as
        # aliases (e.g. "http_mock:default" is not one).
        aliases: list[str] = []
        for candidate in [name, *(spec.aliases or [])]:
            if re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", candidate or ""):
                if candidate not in aliases:
                    aliases.append(candidate)
        host_config = self._client.api.create_host_config(
            mounts=[
                {"Source": m.source, "Target": m.target, "ReadOnly": m.read_only, "Type": m.mount_type}
                for m in mounts
            ],
            # No host port publishing: workers reach sidecars by network
            # alias on the internal network only. Publishing would expose
            # test-credential databases to the LAN.
            port_bindings=None,
            mem_limit="512m",
            cpu_quota=50000,
            pids_limit=256,
            tmpfs={
                "/tmp": "size=128m,nosuid,nodev",
                "/var/lib/postgresql/data": "size=256m",
                "/var/run/postgresql": "size=16m,mode=1777",
                "/data": "size=128m",
                "/var/lib/mysql": "size=256m",
            },
            ulimits=[
                docker.types.Ulimit(name="nofile", soft=1024, hard=1024),
            ],
            cap_drop=["ALL"],
            cap_add=["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID"],
            security_opt=["no-new-privileges:true"],
        )

        create_kwargs: dict[str, Any] = {
            "image": spec.image,
            "environment": env,
            "host_config": host_config,
            "stdin_open": False,
            "labels": labels,
            "networking_config": {
                "EndpointsConfig": {
                    self._network_name: {"Aliases": aliases},
                }
            },
        }
        if healthcheck is not None:
            create_kwargs["healthcheck"] = healthcheck
        if spec.entrypoint:
            create_kwargs["entrypoint"] = list(spec.entrypoint)
        if spec.command:
            create_kwargs["command"] = list(spec.command)

        try:
            created = self._client.api.create_container(**create_kwargs)
            container = self._client.containers.get(created["Id"])
        except (APIError, DockerException) as exc:
            raise RuntimeError(f"Failed to create sidecar container for {name}: {exc}") from exc

        with self._lock:
            self._containers[name] = container
            self._sidecar_specs[name] = spec

        try:
            container.start()
        except (APIError, DockerException) as exc:
            self.cleanup_sidecar(name)
            raise RuntimeError(f"Failed to start sidecar {name}: {exc}") from exc

        return container

    def wait_for_healthy(self, name: str, timeout: int = 60) -> bool:
        """Wait for sidecar to become healthy."""
        import time
        container = self._containers.get(name)
        if not container:
            return False

        start = time.time()
        while time.time() - start < timeout:
            try:
                container.reload()
                health = container.attrs.get("State", {}).get("Health", {})
                status = health.get("Status", "")
                if status == "healthy":
                    return True
                if status == "unhealthy":
                    return False
            except Exception:
                pass
            time.sleep(1)
        return False

    def reset_sidecar(self, name: str) -> bool:
        """Reset sidecar to known state using seed."""
        container = self._containers.get(name)
        spec = self._sidecar_specs.get(name)
        if not container or not spec or not spec.reset_cmd:
            return False

        try:
            # Execute reset command
            exec_result = container.exec_run(spec.reset_cmd)
            return exec_result.exit_code == 0
        except Exception:
            return False

    def run_init_script(self, name: str) -> bool:
        """Execute spec.init_script against a healthy sidecar database if supported."""
        container = self._containers.get(name)
        spec = self._sidecar_specs.get(name)
        if not container or not spec or not spec.init_script:
            return True
        if name == "postgres":
            exec_result = container.exec_run(["psql", "-U", "test", "-d", "testdb", "-c", spec.init_script])
            return exec_result.exit_code == 0
        if name == "mysql":
            exec_result = container.exec_run(["mysql", "-u", "test", "-ptest", "testdb", "-e", spec.init_script])
            return exec_result.exit_code == 0
        return True

    def build_connection_env(self) -> dict[str, str]:
        """Return safe container-internal connection env vars using sidecar DNS aliases."""
        env: dict[str, str] = {}
        if "postgres" in self._containers:
            url = "postgresql://test:test@postgres:5432/testdb"
            env["DATABASE_URL"] = url
            env["POSTGRES_URL"] = url
        elif "mysql" in self._containers:
            url = "mysql://test:test@mysql:3306/testdb"
            env["DATABASE_URL"] = url
            env["MYSQL_URL"] = url
        if "redis" in self._containers:
            env["REDIS_URL"] = "redis://redis:6379/0"
        if "kafka" in self._containers:
            env["KAFKA_BOOTSTRAP_SERVERS"] = "kafka:9092"
        return env

    def get_connection_info(self, name: str) -> dict[str, Any]:
        """Get connection information for a sidecar."""
        container = self._containers.get(name)
        spec = self._sidecar_specs.get(name)
        if not container or not spec:
            return {}

        container.reload()
        network_settings = container.attrs.get("NetworkSettings", {})
        networks = network_settings.get("Networks", {})
        network = networks.get(self._network_name, {})

        return {
            "name": name,
            "host": network.get("IPAddress", "localhost"),
            "port": spec.port,
            "container_name": container.name,
            "container_id": container.short_id,
            "network": self._network_name,
            "seed": spec.seed,
        }

    def build_mock_env(self) -> dict[str, str]:
        from asta.mocks.models import dns_name_for_service, env_var_for_service

        env: dict[str, str] = {}
        for name in list(self._containers):
            for prefix in ("http_mock:", "wiremock:"):
                if name.startswith(prefix):
                    service = name[len(prefix):]
                    env[env_var_for_service(service)] = (
                        f"http://{dns_name_for_service(service)}:8080"
                    )
        return env

    def fetch_mock_journal(self, service: str, runtime: str = "builtin") -> list[dict]:
        """Fetch one mock journal via container exec (no host port)."""
        import json as _json

        name = f"{'wiremock' if runtime == 'wiremock' else 'http_mock'}:{service}"
        container = self._containers.get(name)
        if container is None:
            raise RuntimeError(f"mock sidecar '{name}' is not running")
        path = "/__admin/requests" if runtime == "wiremock" else "/__asta/journal"
        script = (
            "import urllib.request,sys; "
            f"sys.stdout.write(urllib.request.urlopen("
            f"'http://127.0.0.1:8080{path}', timeout=5).read().decode())"
        )
        if runtime == "wiremock":
            result = container.exec_run(["wget", "-qO-", f"http://127.0.0.1:8080{path}"])
        else:
            result = container.exec_run(["python", "-c", script])
        if result.exit_code != 0:
            raise RuntimeError(
                f"journal fetch failed for '{service}': "
                f"{result.output.decode(errors='replace')[:500]}"
            )
        payload = _json.loads(result.output.decode())
        if runtime == "wiremock":
            from asta.mocks.verification import normalize_wiremock_journal

            return normalize_wiremock_journal(payload, service)
        return list(payload.get("entries") or [])

    def cleanup_sidecar(self, name: str) -> bool:
        """Stop and remove a sidecar container. False if removal failed."""
        with self._lock:
            container = self._containers.get(name)

        if container is None:
            return True
        try:
            container.kill(signal="SIGTERM")
        except Exception:
            pass
        try:
            container.remove(v=True, force=True)
        except Exception:
            return False  # keep tracking so cleanup can be retried/reported
        with self._lock:
            self._containers.pop(name, None)
            self._sidecar_specs.pop(name, None)
        return True

    def cleanup_all(self) -> None:
        """Clean up all sidecars and network."""
        with self._lock:
            names = list(self._containers.keys())
        for name in names:
            self.cleanup_sidecar(name)

        with self._lock:
            if self._network:
                try:
                    self._network.remove()
                except Exception:
                    pass
                self._network = None
                self._network_name = None
            if self._docker_client is not None:
                try:
                    self._docker_client.close()
                except Exception:
                    pass
                self._docker_client = None

    def list_sidecars(self) -> list[dict[str, Any]]:
        """List all running sidecars with their connection info."""
        with self._lock:
            names = list(self._containers.keys())
        return [
            {
                "name": name,
                **self.get_connection_info(name),
            }
            for name in names
        ]

    @classmethod
    def get_available_sidecars(cls) -> list[str]:
        """List available sidecar types."""
        return list(SIDECAR_REGISTRY.keys())

    @classmethod
    def get_sidecar_spec(cls, name: str) -> SidecarSpec | None:
        """Get sidecar specification by name."""
        return SIDECAR_REGISTRY.get(name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.cleanup_all()


# Convenience function for quick sidecar creation
def create_sidecar(
    name: str,
    network_name: str | None = None,
    seed: str | None = None,
    docker_socket: str | None = None,
) -> tuple[SidecarManager, docker.models.containers.Container]:
    """Create and start a sidecar in one call."""
    manager = SidecarManager(docker_socket=docker_socket)
    if network_name:
        manager.create_network(network_name)
    container = manager.start_sidecar(name, seed=seed)
    return manager, container


def create_sidecar_cluster(
    names: list[str],
    network_name: str | None = None,
    docker_socket: str | None = None,
) -> tuple[SidecarManager, dict[str, docker.models.containers.Container]]:
    """Create multiple sidecars in the same network."""
    manager = SidecarManager(docker_socket=docker_socket)
    manager.create_network(network_name)
    containers = {}
    try:
        for name in names:
            containers[name] = manager.start_sidecar(name)
    except BaseException:
        manager.cleanup_all()
        raise
    return manager, containers
