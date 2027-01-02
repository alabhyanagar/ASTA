#!/usr/bin/env python3
"""
ASTA Docker Sandbox — Production Execution Backend

Full isolation via Linux containers on WSL2/Docker Desktop:
- Read-only root filesystem (read_only=True)
- Read-only target source mount (/workspace/source:ro)
- Separate disposable writable output workspace (/workspace/outputs:rw)
- Bounded /tmp tmpfs (size-capped, nosuid, nodev)
- Network disabled by default (--network none)
- Explicit minimal environment allowlist (never forwards host environment)
- Non-root user (1000:1000), cap_drop=["ALL"], security_opt=["no-new-privileges:true"]
- CPU, memory, swap, PID, disk-output, output-stream, and wall-clock limits
- Cancellation and idempotent cleanup with verification evidence on all exit paths
"""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import platform
import shlex
import shutil
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound

from asta.audit import SecretRedactor
from asta.mutation.models import STRYKER_VERSION
from asta.worker.sandbox import (
    BaseSandbox,
    ExecutionRequest,
    ExecutionResult,
    MountSpec,
    NetworkPolicy,
    ProgressCallback,
    ResourceLimits,
    SandboxBackend,
)

logger = logging.getLogger(__name__)

DEFAULT_ALLOWLIST_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
    }
)

DISALLOWED_MOUNT_TOKENS = (
    "docker.sock",
    "docker_engine",
    "dockerdesktoplinuxengine",
    "/var/run/docker",
    ".ssh",
    ".aws",
    ".docker",
    ".gnupg",
    ".kube",
)


def resolve_docker_base_url(explicit_socket: str | None = None) -> str:
    """Resolve Docker daemon endpoint appropriate for Windows Docker Desktop or Linux/WSL2."""
    if explicit_socket:
        return explicit_socket
    env_host = os.environ.get("DOCKER_HOST")
    if env_host:
        return env_host
    if sys.platform == "win32":
        for candidate, pipe_name in (
            ("npipe:////./pipe/dockerDesktopLinuxEngine", r"\\.\pipe\dockerDesktopLinuxEngine"),
            ("npipe:////./pipe/docker_engine", r"\\.\pipe\docker_engine"),
        ):
            if os.path.exists(pipe_name):
                return candidate
        return "npipe:////./pipe/dockerDesktopLinuxEngine"
    return "unix:///var/run/docker.sock"


class DockerSandbox(BaseSandbox):
    """Docker-based execution sandbox with strict isolation and cleanup verification."""

    DEFAULT_IMAGE = "asta-worker:1.0"
    DEFAULT_NETWORK_NAME_PREFIX = "asta-net"

    def __init__(
        self,
        image: str = DEFAULT_IMAGE,
        docker_client: docker.DockerClient | None = None,
        default_limits: ResourceLimits | None = None,
        default_network: NetworkPolicy | None = None,
        artifact_dir: Path | None = None,
        docker_socket: str | None = None,
        pull_policy: str = "never",
        labels: dict[str, str] | None = None,
        extra_allowed_env_keys: set[str] | frozenset[str] | None = None,
        secret_canaries: tuple[str, ...] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        shared_network_name: str | None = None,
    ):
        super().__init__()
        self._image = image
        self._docker_client = docker_client
        self._docker_socket = resolve_docker_base_url(docker_socket)
        self._default_limits = default_limits or ResourceLimits()
        self._default_network = default_network or NetworkPolicy()
        self._artifact_dir = artifact_dir or Path.home() / ".asta" / "artifacts"
        self._artifact_dir.mkdir(parents=True, exist_ok=True)
        self._pull_policy = pull_policy
        self._labels = dict(labels or {})
        self._allowed_env_keys = set(DEFAULT_ALLOWLIST_ENV_KEYS) | set(extra_allowed_env_keys or ())
        self._secret_canaries = tuple(secret_canaries or ())
        self._cancel_check = cancel_check
        self._shared_network_name = shared_network_name

        # Runtime state
        self._container: docker.models.containers.Container | None = None
        self._network: docker.models.networks.Network | None = None
        self._network_name: str | None = None
        self._docker_mounts: dict[str, dict[str, str]] = {}
        self._scratch_dir: Path | None = None
        self._temp_dirs: list[Path] = []
        self._prepared_request: ExecutionRequest | None = None
        self._cancel_event = threading.Event()
        self._last_cleanup_report: dict[str, Any] = {}

        atexit.register(self.cleanup)

    @staticmethod
    def compute_env_cache_key(
        source_root: Path,
        lockfiles: list[str],
        adapter_id: str,
        image_id: str = "",
    ) -> str:
        """Compute deterministic content-addressed key for project dependency caches."""
        hasher = hashlib.sha256()
        hasher.update(adapter_id.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update((image_id or "").encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(platform.machine().encode("utf-8"))
        for rel in sorted(lockfiles):
            hasher.update(b"\x00")
            hasher.update(rel.encode("utf-8"))
            target = (source_root / rel).resolve()
            if target.is_file():
                hasher.update(hashlib.sha256(target.read_bytes()).digest())
        return hasher.hexdigest()[:16]

    @staticmethod
    def is_env_cache_ready(cache_dir: Path, cache_key: str) -> bool:
        """Check whether a verified host dependency cache exists for cache_key."""
        manifest_path = cache_dir / "cache_manifest.json"
        if not manifest_path.exists() or manifest_path.is_symlink():
            return False
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            return data.get("cache_key") == cache_key and data.get("status") == "ready"
        except (OSError, json.JSONDecodeError):
            return False

    @property
    def _client(self) -> docker.DockerClient:
        """Lazy Docker client creation."""
        if self._docker_client is None:
            self._docker_client = docker.DockerClient(base_url=self._docker_socket)
        return self._docker_client

    @property
    def backend(self) -> SandboxBackend:
        return SandboxBackend.DOCKER

    @property
    def scratch_dir(self) -> Path | None:
        """Expose host path for the disposable /workspace/outputs mount while prepared."""
        return self._scratch_dir

    @property
    def last_cleanup_report(self) -> dict[str, Any]:
        return dict(self._last_cleanup_report)

    @property
    def is_available(self) -> bool:
        """Check if Docker Linux daemon is accessible and worker image exists."""
        try:
            self._client.ping()
            info = self._client.info()
            if str(info.get("OSType", "")).lower() != "linux":
                logger.warning(
                    "Docker daemon OSType=%s; Linux containers required", info.get("OSType")
                )
                return False
            try:
                self._client.images.get(self._image)
                return True
            except ImageNotFound:
                if self._pull_policy == "never":
                    logger.warning("Image %s not found and pull_policy=never", self._image)
                    return False
                logger.info("Pulling image %s...", self._image)
                self._client.images.pull(self._image)
                return True
        except (DockerException, APIError, OSError) as exc:
            logger.debug("Docker not available: %s", exc)
            return False

    def get_image_provenance(self) -> dict[str, Any]:
        """Return image ID and tags for run provenance."""
        try:
            img = self._client.images.get(self._image)
            return {
                "image": self._image,
                "image_id": img.id,
                "repo_tags": list(img.tags),
            }
        except Exception as exc:
            return {"image": self._image, "error": str(exc)}

    def get_sandbox_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "backend": self.backend.value,
            "sandbox_id": self.sandbox_id,
            "image": self._image,
            "docker_socket": self._docker_socket,
            "prepared": self._prepared,
            "container_id": self._container.short_id if self._container else None,
            "network": self._network_name,
            "temp_dirs": [str(p) for p in self._temp_dirs],
            "cleanup_report": dict(self._last_cleanup_report),
            "enforced_controls": {
                "read_only_root": True,
                "cap_drop": ["ALL"],
                "no_new_privileges": True,
                "non_root_uid_gid": "1000:1000",
                "env_allowlist": sorted(self._allowed_env_keys),
                "tmpfs_tmp_cap": True,
                "outputs_disk_limit_mode": "host_polling_watchdog",
            },
        }
        if self._container:
            try:
                info["container_status"] = self._container.status
            except Exception:
                pass
        return info

    def cancel(self) -> None:
        """Request immediate termination of an active container."""
        self._cancel_event.set()
        if self._container is not None:
            self._kill_container(self._container, "cancelled")

    def read_output_file(
        self, relative_path: str, max_bytes: int = 5 * 1024 * 1024
    ) -> bytes | None:
        """Safely read an output file from the scratch directory before cleanup."""
        if self._scratch_dir is None or not self._scratch_dir.exists():
            return None
        clean_rel = relative_path.replace("\\", "/").lstrip("/")
        if not clean_rel or ".." in Path(clean_rel).parts:
            raise ValueError(f"Unsafe output artifact path rejected: {relative_path!r}")
        base = self._scratch_dir.resolve()
        cur = base
        for part in Path(clean_rel).parts:
            cur = cur / part
            try:
                st = cur.lstat()
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise ValueError(
                    f"Symlink/unreadable output artifact rejected: {relative_path!r}"
                ) from exc
            if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400):
                raise ValueError(f"Symlink output artifact rejected: {relative_path!r}")
        try:
            if not cur.exists():
                return None
            resolved = cur.resolve()
        except OSError as exc:
            raise ValueError(
                f"Symlink/unreadable output artifact rejected: {relative_path!r}"
            ) from exc
        if resolved != base and base not in resolved.parents:
            raise ValueError(f"Path traversal output artifact rejected: {relative_path!r}")
        if not resolved.is_file():
            return None
        # Enforce the cap from metadata BEFORE reading: a disk-limit-sized
        # artifact must never be loaded into host RAM just to be rejected.
        try:
            declared_size = resolved.stat().st_size
        except OSError as exc:
            raise ValueError(
                f"Symlink/unreadable output artifact rejected: {relative_path!r}"
            ) from exc
        if declared_size > max_bytes:
            raise ValueError(
                f"Output artifact '{relative_path}' exceeds size limit ({declared_size} > {max_bytes} bytes)"
            )
        data = resolved.read_bytes()
        if len(data) > max_bytes:
            raise ValueError(
                f"Output artifact '{relative_path}' exceeds size limit ({len(data)} > {max_bytes} bytes)"
            )
        return data

    def prepare(self, request: ExecutionRequest) -> None:
        """Validate request and create isolated Docker preparation resources."""
        self._cancel_event.clear()
        self._last_cleanup_report = {}
        try:
            self._validate_request(request)
            self._validate_mounts(request.mounts)

            if not self.is_available:
                raise RuntimeError(
                    f"Docker backend unavailable: Linux engine or worker image '{self._image}' missing"
                )

            self._network_name = self._setup_network(request.network_policy, request.command)
            self._docker_mounts = self._prepare_mounts(request.mounts)
            self._prepared_request = request
            self._prepared = True
            logger.info(
                "Sandbox %s prepared: network=%s mounts=%d",
                self.sandbox_id,
                self._network_name,
                len(self._docker_mounts),
            )
        except Exception:
            self.cleanup()
            raise

    def prepare_env(
        self,
        request: ExecutionRequest,
        lockfiles: list[str] | None = None,
        progress: ProgressCallback | None = None,
        *,
        cache_dir: Path | None = None,
        cache_key: str | None = None,
        adapter_id: str = "pytest_adapter",
        package_dir: str = ".",
    ) -> Path | None:
        """
        Phase 1: Prepare dependencies into a persistent project-scoped cache dir.

        When cache_dir/cache_key already has a valid cache_manifest.json, returns immediately
        without starting a container. On a cache miss, runs dependency installation with
        /workspace/source:ro and /workspace/env_cache:rw so subsequent Phase 2 runs can
        mount /workspace/env_cache strictly :ro.
        """
        self._cancel_event.clear()
        self._last_cleanup_report = {}
        resolved_lockfiles = list(lockfiles or [])

        if cache_dir is not None and cache_key and self.is_env_cache_ready(cache_dir, cache_key):
            if progress:
                progress("preparing", f"Reusing warm dependency cache ({cache_key})...", 0.5)
            return cache_dir

        try:
            self._validate_request(request)
            install_mounts = list(request.mounts)
            if cache_dir is not None:
                cache_dir = Path(cache_dir).resolve()
                cache_dir.mkdir(parents=True, exist_ok=True)
                install_mounts.append(
                    MountSpec(
                        source=str(cache_dir),
                        target="/workspace/env_cache",
                        read_only=False,
                    )
                )
            self._validate_mounts(install_mounts)

            if not self.is_available:
                raise RuntimeError(
                    f"Docker backend unavailable: Linux engine or worker image '{self._image}' missing"
                )

            if progress:
                progress("preparing", "Creating dependency installation environment...", 0.05)

            network_name = f"{self.DEFAULT_NETWORK_NAME_PREFIX}-{self.sandbox_id}-deps"
            try:
                network = self._client.networks.create(
                    name=network_name,
                    driver="bridge",
                    internal=False,
                    enable_ipv6=False,
                    attachable=False,
                    labels={
                        "asta.managed": "true",
                        "asta.sandbox_id": self.sandbox_id,
                        "asta.phase": "deps",
                        **self._labels,
                    },
                )
                self._network = network
                self._network_name = network_name
            except APIError as exc:
                raise RuntimeError(
                    f"Failed to create Docker network for dependency installation: {exc}"
                ) from exc

            self._docker_mounts = self._prepare_mounts(install_mounts)
            install_cmd = self._build_install_command(
                request.command,
                resolved_lockfiles,
                adapter_id=adapter_id,
                package_dir=package_dir,
                has_env_cache=cache_dir is not None,
            )

            if progress:
                progress("preparing", "Installing dependencies...", 0.1)

            host_config = self._build_host_config(request)
            host_config["network_mode"] = network_name

            install_env = self._build_allowlisted_env(
                request.env,
                allow_api_credential=False,
            )
            install_env.update(
                {
                    "PIP_CACHE_DIR": "/workspace/outputs/.pip_cache",
                    "NPM_CONFIG_CACHE": "/workspace/outputs/.npm_cache",
                    "GRADLE_USER_HOME": (
                        "/workspace/env_cache/gradle" if cache_dir else "/workspace/outputs/.gradle"
                    ),
                    "MAVEN_OPTS": (
                        "-Dmaven.repo.local=/workspace/env_cache/m2"
                        if cache_dir
                        else "-Dmaven.repo.local=/workspace/outputs/.m2"
                    ),
                    "GOMODCACHE": (
                        "/workspace/env_cache/go/pkg/mod"
                        if cache_dir
                        else "/workspace/outputs/.gocache/mod"
                    ),
                    "GOCACHE": "/workspace/outputs/.gocache",
                    "NUGET_PACKAGES": (
                        "/workspace/env_cache/nuget" if cache_dir else "/workspace/outputs/.nuget"
                    ),
                }
            )

            labels = {
                "asta.managed": "true",
                "asta.sandbox_id": self.sandbox_id,
                "asta.phase": "deps",
                **self._labels,
            }

            try:
                container = self._create_and_start_container(
                    request=request, host_config=host_config,
                    phase="dependency installation",
                    create_kwargs={
                        "image": self._image,
                        "command": install_cmd,
                        "working_dir": request.workdir,
                        "environment": install_env,
                        "user": "1000:1000",
                        "stdin_open": False,
                        "labels": labels,
                    })
            except RuntimeError:
                self.cleanup()
                raise

            self._container = container

            if progress:
                progress("preparing", f"Dependency container {container.short_id} started", 0.2)

            install_result = self._wait_and_collect(container, request, progress, phase="deps")
            if install_result.exit_code != 0:
                raise RuntimeError(
                    f"Dependency installation failed (exit={install_result.exit_code}): {install_result.stderr}"
                )

            if cache_dir is not None and cache_key:
                manifest_payload = {
                    "cache_key": cache_key,
                    "adapter_id": adapter_id,
                    "worker_image": self._image,
                    "lockfiles": resolved_lockfiles,
                    "status": "ready",
                }
                manifest_path = cache_dir / "cache_manifest.json"
                tmp_manifest = cache_dir / f".cache_manifest.{uuid.uuid4().hex}.tmp"
                tmp_manifest.write_text(
                    json.dumps(manifest_payload, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
                os.replace(tmp_manifest, manifest_path)

            if progress:
                progress("preparing", "Dependencies installed successfully", 0.5)

            cleanup_errs: list[str] = []
            self._cleanup_container(cleanup_errs)
            self._cleanup_network(cleanup_errs)
            self._prepared_request = request
            self._prepared = True
            return cache_dir

        except Exception:
            self.cleanup()
            raise

    def _build_install_command(
        self,
        base_command: list[str],
        lockfiles: list[str],
        *,
        adapter_id: str = "pytest_adapter",
        package_dir: str = ".",
        has_env_cache: bool = False,
    ) -> list[str]:
        """Build container-safe dependency install command targeting /workspace/env_cache."""
        norm_pkg = "." if package_dir in {"", "."} else package_dir.strip("/")
        pkg_root = "/workspace/source" if norm_pkg == "." else f"/workspace/source/{norm_pkg}"

        if adapter_id == "security_adapter":
            # Phase 1 (networked) syncs vulnerability DBs into the project
            # env cache; Phase-2 scans mount it read-only and run offline.
            # Bound the OSV download step in a staging directory so a slow/blocked
            # GCS download cannot exceed the container watchdog, discard pip-audit
            # cache warmup, or leave half-written ZIP files in osv-home.
            quoted_pkg = shlex.quote(pkg_root)
            return [
                "sh",
                "-c",
                "mkdir -p /workspace/env_cache/vuln_db/pip-audit; "
                "cp -r /opt/asta-vuln/pip-audit/. /workspace/env_cache/vuln_db/pip-audit/ 2>/dev/null || true; "
                "rm -rf /workspace/env_cache/osv-home /workspace/env_cache/osv-home.tmp; "
                "mkdir -p /workspace/env_cache/osv-home.tmp; "
                "cp -r /opt/asta-vuln/osv-home/. /workspace/env_cache/osv-home.tmp/ 2>/dev/null || true; "
                "REQ_FILE=/workspace/source/requirements.txt; "
                "if [ ! -f \"$REQ_FILE\" ]; then "
                "for cand in /workspace/source/*/requirements.txt; do "
                "[ -f \"$cand\" ] && REQ_FILE=\"$cand\" && break; "
                "done; fi; "
                "if [ -f \"$REQ_FILE\" ]; then "
                "pip-audit -r \"$REQ_FILE\" --disable-pip --no-deps "
                "--cache-dir /workspace/env_cache/vuln_db/pip-audit "
                "--format json --output /workspace/env_cache/vuln_db/pip_audit_sync.json || true; "
                "else "
                "pip-audit --cache-dir /workspace/env_cache/vuln_db/pip-audit "
                "--format json --output /workspace/env_cache/vuln_db/pip_audit_sync.json || true; "
                "fi; "
                f"HOME=/workspace/env_cache/osv-home.tmp timeout -k 5 30 osv-scanner scan --experimental-offline --experimental-download-offline-databases --recursive {quoted_pkg} >/dev/null 2>&1; "
                "OSV_RC=$?; "
                "if [ \"$OSV_RC\" -eq 0 ] || [ \"$OSV_RC\" -eq 1 ]; then "
                "mv /workspace/env_cache/osv-home.tmp /workspace/env_cache/osv-home && "
                "touch /workspace/env_cache/vuln_db/osv_sync_ok; "
                "else "
                "rm -rf /workspace/env_cache/osv-home.tmp; "
                "mkdir -p /workspace/env_cache/osv-home; "
                "cp -r /opt/asta-vuln/osv-home/. /workspace/env_cache/osv-home/ 2>/dev/null || true; "
                "fi; "
                "test -f /workspace/env_cache/vuln_db/pip_audit_sync.json "
                "|| test -f /workspace/env_cache/vuln_db/osv_sync_ok "
                "|| test -d /workspace/env_cache/osv-home/.cache/osv-scanner",
            ]

        if adapter_id in {"pytest_adapter", "mutmut_adapter"} or any("requirements" in f or "pyproject.toml" in f for f in lockfiles):
            req_candidates = [f for f in lockfiles if "requirements" in Path(f).name]
            target_arg = "--target=/workspace/env_cache/py" if has_env_cache else "--user"
            # mutmut is baked into the worker image (Dockerfile pin);
            # never pip-install it per run (disk/time, semantics drift).
            extra_deps: list[str] = []
            if req_candidates:
                req_path = f"/workspace/source/{req_candidates[0]}"
                return ["python", "-m", "pip", "install", "--no-cache-dir", target_arg, "-r", req_path, *extra_deps]
            py_script = (
                "import pathlib,subprocess,sys,tomllib;"
                f"p=pathlib.Path({pkg_root!r})/'pyproject.toml';"
                "deps=tomllib.loads(p.read_text()).get('project',{}).get('dependencies',[]);"
                f"deps=list(deps)+{extra_deps!r};"
                "deps and subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',"
                f"{target_arg!r},*deps])"
            )
            return ["python", "-c", py_script]

        if adapter_id in {"jest_adapter", "playwright_adapter", "stryker_adapter"} or any(
            name in f for f in lockfiles for name in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json")
        ):
            dest = "/workspace/env_cache/node" if has_env_cache else "/workspace/outputs/node_env"
            pm = "npm"
            if any("pnpm-lock.yaml" in f for f in lockfiles):
                pm = "pnpm install --frozen-lockfile"
            elif any("yarn.lock" in f for f in lockfiles):
                pm = "yarn install --frozen-lockfile"
            else:
                pm = "npm ci --ignore-scripts" if any("package-lock.json" in f for f in lockfiles) else "npm install --ignore-scripts"
            script = (
                f"mkdir -p {shlex.quote(dest)} && cp {shlex.quote(pkg_root)}/package*.json {shlex.quote(dest)}/ 2>/dev/null || true && "
                f"cd {shlex.quote(dest)} && {pm}"
            )
            if adapter_id == "stryker_adapter":
                # Pinned StrykerJS into the sandbox env cache (never host),
                # so phase-2 mutation runs offline at a fixed version.
                pins = " ".join(
                    shlex.quote(pin)
                    for pin in (
                        f"@stryker-mutator/core@{STRYKER_VERSION}",
                        f"@stryker-mutator/jest-runner@{STRYKER_VERSION}",
                        f"@stryker-mutator/vitest-runner@{STRYKER_VERSION}",
                    )
                )
                script += f" && npm install --ignore-scripts --no-save {pins}"
            return ["sh", "-c", script]

        if adapter_id == "go_test_adapter" or any("go.mod" in f for f in lockfiles):
            return ["sh", "-c", f"cd {shlex.quote(pkg_root)} && go mod download"]

        if adapter_id == "junit_adapter" or any("pom.xml" in f or "build.gradle" in f for f in lockfiles):
            if any("pom.xml" in f for f in lockfiles):
                repo_flag = "-Dmaven.repo.local=/workspace/env_cache/m2" if has_env_cache else ""
                return ["mvn", "dependency:go-offline", "-B", *([repo_flag] if repo_flag else [])]
            return ["gradle", "dependencies", "--no-daemon"]

        if adapter_id == "dotnet_test_adapter" or any(".csproj" in f or ".sln" in f for f in lockfiles):
            if has_env_cache:
                return ["dotnet", "restore", "--packages", "/workspace/env_cache/nuget"]
            return ["dotnet", "restore"]

        return base_command

    def execute(
        self,
        request: ExecutionRequest,
        progress: ProgressCallback | None = None,
    ) -> ExecutionResult:
        """Execute the prepared command inside a locked-down Docker container."""
        if not self._prepared or self._prepared_request != request:
            raise RuntimeError("Sandbox not prepared for this request. Call prepare() first.")

        if progress:
            progress("starting", f"Creating container from {self._image}", 0.05)

        host_config = self._build_host_config(request)
        api_worker_argv = [
            "python",
            "-m",
            "asta.worker.api_worker",
            "--input",
            "/workspace/outputs/api_input.json",
        ]
        allow_api_credential = (
            request.command == api_worker_argv and request.network_policy.scoped_api_egress
        )
        container_env = self._build_allowlisted_env(
            request.env, allow_api_credential=allow_api_credential
        )
        labels = {
            "asta.managed": "true",
            "asta.sandbox_id": self.sandbox_id,
            **self._labels,
        }

        try:
            container = self._create_and_start_container(
                request=request, host_config=host_config, phase="execution",
                create_kwargs={
                    "image": self._image,
                    "command": request.command,
                    "working_dir": request.workdir,
                    "environment": container_env,
                    "user": "1000:1000",
                    "stdin_open": bool(request.stdin_input),
                    "labels": labels,
                })
        except RuntimeError:
            self.cleanup()
            raise

        self._container = container

        if progress:
            progress("running", f"Container {container.short_id} started", 0.15)

        return self._wait_and_collect(container, request, progress)

    def cleanup(self) -> None:
        """Release all Docker resources and temp scratch dirs. Idempotent and exception-safe."""
        errors: list[str] = []
        container_removed = self._cleanup_container(errors)
        network_removed = self._cleanup_network(errors)
        temp_dirs_removed = True

        for temp_dir in list(self._temp_dirs):
            try:
                if temp_dir.exists():
                    shutil.rmtree(temp_dir, ignore_errors=False)
            except Exception as exc:
                temp_dirs_removed = False
                errors.append(f"temp_dir({temp_dir}): {exc}")
                shutil.rmtree(temp_dir, ignore_errors=True)
        self._temp_dirs.clear()
        self._scratch_dir = None
        self._docker_mounts = {}
        self._prepared = False
        self._prepared_request = None
        if self._docker_client is not None:
            try:
                self._docker_client.close()
            except Exception:
                pass
            self._docker_client = None

        self._last_cleanup_report = {
            "sandbox_id": self.sandbox_id,
            "container_removed": container_removed,
            "network_removed": network_removed,
            "temp_dirs_removed": temp_dirs_removed,
            "cleanup_ok": container_removed
            and network_removed
            and temp_dirs_removed
            and not errors,
            "errors": errors,
        }
        try:
            atexit.unregister(self.cleanup)
        except Exception:
            pass

    @classmethod
    def cleanup_by_run_id(
        cls,
        run_id: str,
        docker_client: docker.DockerClient | None = None,
        docker_socket: str | None = None,
    ) -> dict[str, Any]:
        """Kill and remove any Docker containers/networks labeled with asta.run_id."""
        owns_client = docker_client is None
        client = docker_client or docker.DockerClient(
            base_url=resolve_docker_base_url(docker_socket)
        )
        removed_containers: list[str] = []
        removed_networks: list[str] = []
        errors: list[str] = []

        try:
            containers = client.containers.list(
                all=True, filters={"label": f"asta.run_id={run_id}"}
            )
            for ct in containers:
                try:
                    ct.kill(signal="SIGKILL")
                except Exception:
                    pass
                try:
                    ct.remove(v=True, force=True)
                    removed_containers.append(ct.short_id)
                except Exception as exc:
                    errors.append(f"container {ct.short_id}: {exc}")

            networks = client.networks.list(filters={"label": f"asta.run_id={run_id}"})
            for net in networks:
                try:
                    net.remove()
                    removed_networks.append(net.name)
                except Exception as exc:
                    errors.append(f"network {net.name}: {exc}")
        except Exception as exc:
            errors.append(f"docker query error: {exc}")
        finally:
            if owns_client:
                try:
                    client.close()
                except Exception:
                    pass

        return {
            "run_id": run_id,
            "removed_containers": removed_containers,
            "removed_networks": removed_networks,
            "cleanup_ok": not errors,
            "errors": errors,
        }

    # =========================================================================
    # Private Implementation Methods
    # =========================================================================

    @staticmethod
    def _validate_mounts(mounts: list[MountSpec]) -> None:
        """Validate mounts exist and reject Docker sockets, host home/secrets, and traversal."""
        home_dir = Path.home().resolve()
        seen_sources: set[str] = set()
        seen_targets: set[str] = set()
        for mount in mounts:
            _src_key = str(Path(mount.source).resolve()).lower()
            _tgt_key = mount.target.lower().replace("\\", "/").rstrip("/")
            if _src_key in seen_sources:
                raise ValueError(f"Duplicate mount source disallowed: {mount.source}")
            if _tgt_key in seen_targets:
                raise ValueError(f"Duplicate mount target disallowed: {mount.target}")
            if _tgt_key in {"", "/", "/workspace", "/workspace/outputs"}:
                raise ValueError(f"Mount target disallowed: {mount.target}")
            seen_sources.add(_src_key)
            seen_targets.add(_tgt_key)
            source_path = Path(mount.source).resolve()
            source_lower = str(source_path).lower().replace("\\", "/")
            target_lower = mount.target.lower().replace("\\", "/")
            raw_lower = mount.source.lower().replace("\\", "/")

            for token in DISALLOWED_MOUNT_TOKENS:
                if token in source_lower or token in target_lower or token in raw_lower:
                    raise ValueError(
                        f"Disallowed sensitive mount rejected: {mount.source} -> {mount.target}"
                    )

            if source_path == home_dir or source_path in home_dir.parents:
                raise ValueError("Mounting host home directory or its parent is disallowed")
            if str(source_path).replace("\\", "/").lower() in {
                "/",
                "/etc",
                "/var",
                "/var/run",
                "/run",
                "/home",
                "/root",
                "/usr",
                "/proc",
                "/sys",
                "/dev",
            }:
                raise ValueError(f"Mounting system directory is disallowed: {source_path}")
            if any(part in {".ssh", ".aws", ".gnupg"} for part in source_path.parts):
                raise ValueError(f"Mounting credential directory is disallowed: {source_path}")

            if ".." in Path(mount.target).parts:
                raise ValueError(f"Mount target path traversal disallowed: {mount.target}")

            target_norm = target_lower.rstrip("/")
            if target_norm == "/workspace/drafts" or target_norm.startswith("/workspace/drafts/"):
                if not mount.read_only:
                    raise ValueError("/workspace/drafts mount must be read-only (read_only=True)")
                if Path(mount.source).is_symlink():
                    raise ValueError(
                        f"Symlink /workspace/drafts mount source is disallowed: {mount.source}"
                    )
                if not source_path.is_dir():
                    raise ValueError(
                        f"/workspace/drafts mount must reference a directory: {source_path}"
                    )

            if not source_path.exists():
                raise ValueError(f"Mount source does not exist: {source_path}")

    def _build_allowlisted_env(
        self, requested_env: dict[str, str], *, allow_api_credential: bool = False
    ) -> dict[str, str]:
        """Construct minimal allowlisted environment; never passes host os.environ."""
        env: dict[str, str] = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/workspace/outputs",
            "USER": "asta",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TMPDIR": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }
        for key, value in requested_env.items():
            if key == "ASTA_API_CREDENTIAL" and allow_api_credential:
                if value:
                    env[key] = str(value)
                continue
            if key in self._allowed_env_keys:
                redacted_val, found = SecretRedactor.redact_text(
                    str(value), extra_canaries=self._secret_canaries
                )
                if not found:
                    env[key] = redacted_val
        return env

    def _setup_network(self, policy: NetworkPolicy, command: list[str]) -> str:
        """Default to Docker 'none' network; attach shared internal bridge or check egress policy."""
        if self._shared_network_name:
            # Shared run-scoped sidecar/proxy network; never owned/removed by individual attempt cleanup.
            return self._shared_network_name

        if not policy.enabled:
            return "none"

        api_worker_argv = [
            "python",
            "-m",
            "asta.worker.api_worker",
            "--input",
            "/workspace/outputs/api_input.json",
        ]
        blackbox_web_argv = [
            "python",
            "-m",
            "asta.worker.black_box_web_worker",
            "--input",
            "/workspace/outputs/blackbox_input.json",
        ]
        blackbox_node_argv = [
            "node",
            "/workspace/outputs/asta_blackbox_audit.mjs",
        ]
        is_playwright_cmd = len(command) >= 3 and command[:3] == ["npx", "playwright", "test"]
        if policy.scoped_api_egress and (
            (command not in (api_worker_argv, blackbox_web_argv, blackbox_node_argv) and not is_playwright_cmd)
            or not policy.allowed_hosts
            or not policy.allow_dns
        ):
            raise ValueError(
                "Scoped egress is permitted only for approved API/Playwright workers with an explicit target allowlist"
            )

        network_name = f"{self.DEFAULT_NETWORK_NAME_PREFIX}-{self.sandbox_id}"
        try:
            network = self._client.networks.create(
                name=network_name,
                driver="bridge",
                internal=(not policy.scoped_api_egress) or is_playwright_cmd,
                enable_ipv6=False,
                attachable=False,
                labels={"asta.managed": "true", "asta.sandbox_id": self.sandbox_id, **self._labels},
            )
            self._network = network
            return network_name
        except APIError as exc:
            raise RuntimeError(f"Failed to create Docker network: {exc}") from exc

    def _prepare_mounts(self, mounts: list[MountSpec]) -> dict[str, dict[str, str]]:
        """Convert MountSpec list to Docker binds plus a disposable /workspace/outputs dir."""
        docker_mounts: dict[str, dict[str, str]] = {}

        for mount in mounts:
            source = Path(mount.source).resolve()
            docker_mounts[str(source)] = {
                "bind": mount.target,
                "mode": "ro" if mount.read_only else "rw",
            }

        scratch_dir = (self._artifact_dir / f"scratch-{self.sandbox_id}").resolve()
        for _attempt in range(5):
            try:
                scratch_dir.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                self._sandbox_id = uuid.uuid4().hex[:12]
                scratch_dir = (self._artifact_dir / f"scratch-{self.sandbox_id}").resolve()
        else:
            raise RuntimeError("Failed to allocate unique Docker sandbox scratch directory after retries.")
        (scratch_dir / "tmp").mkdir(exist_ok=True)
        try:
            os.chmod(scratch_dir, 0o777)
            os.chmod(scratch_dir / "tmp", 0o777)
        except OSError:
            pass
        self._scratch_dir = scratch_dir
        self._temp_dirs.append(scratch_dir)
        docker_mounts[str(scratch_dir)] = {
            "bind": "/workspace/outputs",
            "mode": "rw",
        }

        return docker_mounts

    @staticmethod
    def _is_device_error(exc: Exception) -> bool:
        text = str(exc).lower()
        return any(token in text for token in (
            "/dev/kvm", "error gathering device", "device information",
            "no such device", "invalid device", "device not found",
        ))

    def _create_and_start_container(
        self, *, request: ExecutionRequest, create_kwargs: dict[str, Any],
        host_config: dict[str, Any], phase: str,
    ) -> Any:
        """Create+start, retrying once without /dev/kvm if Docker rejects
        the device (e.g. WSL2 VM without nested virtualization). The
        emulator then falls back to software acceleration (-accel off)
        instead of the whole check erroring at container creation."""
        for attempt in (0, 1):
            container = None
            try:
                created = self._client.api.create_container(
                    host_config=host_config, **create_kwargs)
                container = self._client.containers.get(created["Id"])
                container.start()
                return container
            except (APIError, DockerException) as exc:
                if container is not None:
                    try:
                        container.remove(force=True)
                    except Exception:
                        pass
                if attempt == 0 and request.devices and self._is_device_error(exc):
                    logger.warning(
                        "Docker rejected device %s (%s); retrying without it",
                        request.devices, exc)
                    network_mode = host_config.get("network_mode")
                    host_config = self._build_host_config(
                        request, include_devices=False)
                    if network_mode:
                        host_config["network_mode"] = network_mode
                    continue
                raise RuntimeError(
                    f"Failed to create/start {phase} container: {exc}") from exc
        raise RuntimeError(f"Failed to create/start {phase} container")  # unreachable

    def _build_host_config(
        self, request: ExecutionRequest, *, include_devices: bool = True,
    ) -> dict[str, Any]:
        """Build hardened Docker host config with resource ceilings."""
        limits = request.resource_limits
        cpu_quota = max(10000, int(limits.cpu_cores * 100000))
        cpu_period = 100000
        tmp_cap_mb = min(64, max(16, limits.memory_mb // 2))

        host_cfg_kwargs: dict[str, Any] = {
            "cpu_quota": cpu_quota,
            "cpu_period": cpu_period,
            "mem_limit": f"{limits.memory_mb}m",
            "memswap_limit": f"{limits.memory_mb}m",
            "pids_limit": limits.max_processes,
            "tmpfs": {"/tmp": f"size={tmp_cap_mb}m,mode=1777,nosuid,nodev"},
            "network_mode": self._network_name or "none",
            "binds": self._docker_mounts,
            "read_only": True,
            "cap_drop": ["ALL"],
            "cap_add": [],
            "security_opt": ["no-new-privileges:true"],
            "privileged": False,
        }
        if request.extra_hosts:
            host_cfg_kwargs["extra_hosts"] = dict(request.extra_hosts)
        # Only KVM may be passed through (Android emulator acceleration);
        # anything else is refused, never silently granted.
        devices = [d for d in (request.devices or ()) if d == "/dev/kvm"] \
            if include_devices else []
        if devices:
            host_cfg_kwargs["devices"] = [f"{d}:{d}:rwm" for d in devices]

        return self._client.api.create_host_config(**host_cfg_kwargs)

    def _scratch_disk_bytes(self) -> int:
        """Compute current bytes written to disposable /workspace/outputs bind mount."""
        if self._scratch_dir is None or not self._scratch_dir.exists():
            return 0
        total = 0
        for item in self._scratch_dir.rglob("*"):
            try:
                if item.is_file() and not item.is_symlink():
                    total += item.stat().st_size
            except OSError:
                pass
        return total

    def _stream_container_logs(
        self,
        container: docker.models.containers.Container,
        *,
        is_stdout: bool,
        output_limit: int,
        sink: list[str],
    ) -> None:
        """Read stdout or stderr stream with hard byte cap."""
        collected = 0
        truncated = False
        try:
            stream = container.logs(
                stdout=is_stdout,
                stderr=not is_stdout,
                stream=True,
                follow=True,
                timestamps=False,
            )
            for chunk in stream:
                text = (
                    chunk.decode("utf-8", errors="replace")
                    if isinstance(chunk, (bytes, bytearray))
                    else str(chunk)
                )
                if collected >= output_limit:
                    truncated = True
                    break
                remaining = output_limit - collected
                encoded_len = len(text.encode("utf-8", errors="replace"))
                if encoded_len <= remaining:
                    sink.append(text)
                    collected += encoded_len
                else:
                    sink.append(text[:remaining] + "\n[TRUNCATED]")
                    collected = output_limit
                    truncated = True
                    break
        except Exception as exc:
            logger.debug("Stream reader ended (%s): %s", "stdout" if is_stdout else "stderr", exc)
        if truncated and not (sink and sink[-1].endswith("[TRUNCATED]")):
            sink.append("\n[TRUNCATED]")

    def _wait_and_collect(
        self,
        container: docker.models.containers.Container,
        request: ExecutionRequest,
        progress: ProgressCallback | None,
        phase: str | None = None,
    ) -> ExecutionResult:
        """Monitor container execution, enforcing wall-clock timeout, cancel, and disk caps."""
        start_time = time.monotonic()
        deadline = start_time + request.timeout_seconds
        output_limit = request.resource_limits.output_mb * 1024 * 1024
        disk_limit_bytes = request.resource_limits.disk_mb * 1024 * 1024

        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        stdout_thread = threading.Thread(
            target=self._stream_container_logs,
            kwargs={
                "container": container,
                "is_stdout": True,
                "output_limit": output_limit,
                "sink": stdout_chunks,
            },
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=self._stream_container_logs,
            kwargs={
                "container": container,
                "is_stdout": False,
                "output_limit": output_limit,
                "sink": stderr_chunks,
            },
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        wait_result: dict[str, Any] = {}
        wait_error: list[Exception] = []

        def _waiter() -> None:
            try:
                wait_result.update(container.wait(timeout=request.timeout_seconds + 10))
            except Exception as exc:
                wait_error.append(exc)

        wait_thread = threading.Thread(target=_waiter, daemon=True)
        wait_thread.start()

        timed_out = False
        killed = False
        cancelled = False
        kill_reason = ""

        while wait_thread.is_alive():
            if self._cancel_event.is_set() or (self._cancel_check and self._cancel_check()):
                cancelled = True
                killed = True
                kill_reason = "cancelled"
                self._kill_container(container, kill_reason)
                break

            if time.monotonic() >= deadline:
                timed_out = True
                killed = True
                kill_reason = "timeout"
                self._kill_container(container, kill_reason)
                break

            if self._scratch_disk_bytes() > disk_limit_bytes:
                killed = True
                kill_reason = "disk_limit_exceeded"
                self._kill_container(container, kill_reason)
                break

            if progress:
                elapsed = time.monotonic() - start_time
                progress(
                    "running",
                    f"Running... {elapsed:.1f}s",
                    min(elapsed / max(1, request.timeout_seconds), 0.9),
                )
            wait_thread.join(timeout=0.05)

        wait_thread.join(timeout=2.0)
        stdout_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)

        duration = time.monotonic() - start_time

        try:
            container.reload()
        except Exception:
            pass
        state_info = container.attrs.get("State", {}) if hasattr(container, "attrs") else {}
        oom_killed = bool(state_info.get("OOMKilled", False))

        if timed_out or cancelled or killed:
            exit_code = -1
            if oom_killed:
                kill_reason = kill_reason or "oom_killed"
        elif wait_error:
            exit_code = -1
            killed = True
            kill_reason = f"wait_error: {wait_error[0]}"
        else:
            exit_code = int(wait_result.get("StatusCode", -1))
            if oom_killed or exit_code == 137:
                killed = True
                if oom_killed:
                    kill_reason = "oom_killed"

        if progress:
            status_msg = (
                "cancelled"
                if cancelled
                else ("timed out" if timed_out else f"exit code {exit_code}")
            )
            progress("completed", f"Container {status_msg}", 1.0)

        resource_usage = self._get_resource_usage(container)
        resource_usage["oom_killed"] = oom_killed
        if kill_reason:
            resource_usage["termination_reason"] = kill_reason
        resource_usage["outputs_bytes"] = self._scratch_disk_bytes()

        raw_stdout = "".join(stdout_chunks)
        raw_stderr = "".join(stderr_chunks)
        if request.output_format == "json":
            redacted_stdout, _ = SecretRedactor.redact_json_text(
                raw_stdout, extra_canaries=self._secret_canaries
            )
        else:
            redacted_stdout, _ = SecretRedactor.redact_text(
                raw_stdout, extra_canaries=self._secret_canaries
            )
        redacted_stderr, _ = SecretRedactor.redact_text(
            raw_stderr, extra_canaries=self._secret_canaries
        )

        artifacts = self._collect_artifacts()

        return ExecutionResult(
            exit_code=exit_code,
            stdout=redacted_stdout,
            stderr=redacted_stderr,
            timed_out=timed_out,
            killed=killed,
            duration_seconds=duration,
            resource_usage=resource_usage,
            artifacts=artifacts,
            cancelled=cancelled,
        )

    def _kill_container(self, container: docker.models.containers.Container, reason: str) -> None:
        """Force kill container and mark reason."""
        try:
            container.kill(signal="SIGKILL")
            logger.warning("Container %s killed: %s", container.short_id, reason)
        except Exception as exc:
            logger.debug("Container kill skipped (%s): %s", reason, exc)

    def _cleanup_container(self, errors: list[str]) -> bool:
        """Remove container and its anonymous volumes."""
        if not self._container:
            return True
        removed = True
        try:
            try:
                self._container.kill(signal="SIGKILL")
            except Exception:
                pass
            self._container.remove(v=True, force=True)
        except NotFound:
            pass
        except Exception as exc:
            removed = False
            errors.append(f"container({self._container.short_id}): {exc}")
        finally:
            self._container = None
        return removed

    def _cleanup_network(self, errors: list[str]) -> bool:
        """Remove isolated Docker network if created."""
        if not self._network:
            self._network_name = None
            return True
        removed = True
        try:
            try:
                self._network.remove()
            except NotFound:
                pass
            except APIError:
                time.sleep(0.15)
                try:
                    self._network.remove()
                except NotFound:
                    pass
        except Exception as exc:
            removed = False
            errors.append(f"network({self._network_name}): {exc}")
        finally:
            self._network = None
            self._network_name = None
        return removed

    def _get_resource_usage(self, container: docker.models.containers.Container) -> dict[str, Any]:
        """Collect resource usage stats safely."""
        usage: dict[str, Any] = {}
        try:
            stats = container.stats(stream=False)
            cpu_stats = stats.get("cpu_stats", {})
            precpu_stats = stats.get("precpu_stats", {})
            cpu_delta = cpu_stats.get("cpu_usage", {}).get("total_usage", 0) - precpu_stats.get(
                "cpu_usage", {}
            ).get("total_usage", 0)
            system_delta = cpu_stats.get("system_cpu_usage", 0) - precpu_stats.get(
                "system_cpu_usage", 0
            )
            if system_delta > 0 and cpu_delta >= 0:
                usage["cpu_percent"] = round((cpu_delta / system_delta) * 100.0, 2)

            mem_stats = stats.get("memory_stats", {})
            usage["memory_mb"] = round(mem_stats.get("usage", 0) / 1024 / 1024, 2)
            usage["memory_limit_mb"] = round(mem_stats.get("limit", 0) / 1024 / 1024, 2)
            usage["pids"] = stats.get("pids_stats", {}).get("current", 0)

            networks = stats.get("networks") or {}
            rx_bytes = sum(n.get("rx_bytes", 0) for n in networks.values())
            tx_bytes = sum(n.get("tx_bytes", 0) for n in networks.values())
            usage["network_rx_mb"] = round(rx_bytes / 1024 / 1024, 2)
            usage["network_tx_mb"] = round(tx_bytes / 1024 / 1024, 2)
        except Exception as exc:
            logger.debug("Failed to collect resource usage: %s", exc)
            usage["stats_error"] = str(exc)
        return usage

    def _collect_artifacts(self) -> list[str]:
        """Collect safe relative artifact paths from the scratch directory."""
        artifacts: list[str] = []
        if self._scratch_dir is None or not self._scratch_dir.exists():
            return artifacts
        base = self._scratch_dir.resolve()
        for artifact in sorted(base.rglob("*")):
            try:
                if artifact.is_symlink() or not artifact.is_file():
                    continue
                resolved = artifact.resolve()
                if base not in resolved.parents:
                    continue
                if resolved.name.lower() == "storagestate.json":
                    continue  # ephemeral auth material is never run evidence (ASTA-214)
                rel = resolved.relative_to(base).as_posix()
                artifacts.append(rel)
            except Exception:
                pass
        return artifacts


__all__ = ["DockerSandbox", "resolve_docker_base_url"]
