"""Phase-1 lockfile and vulnerability DB cache preparation helpers for WorkerRunner.

This module must never import or invoke any AI/LLM module.
"""

from __future__ import annotations

import glob
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asta.models import Project
from asta.mutation.models import MUTMUT_VERSION, STRYKER_VERSION
from asta.planner import PlanCheck
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.sandbox import ExecutionRequest, MountSpec, NetworkPolicy, ResourceLimits

logger = logging.getLogger(__name__)

IGNORED_HASH_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".asta"}
)

# mutmut is baked into the worker image (Dockerfile pin) and must NOT
# be pip-installed per run. Env-prep only prepares project deps;
# mutmut_adapter reuses the pytest env cache when available.
# The host ASTA install never requires mutmut.
MUTMUT_PIN = f"mutmut=={MUTMUT_VERSION}"
STRYKER_PINS = (
    f"@stryker-mutator/core@{STRYKER_VERSION}",
    f"@stryker-mutator/jest-runner@{STRYKER_VERSION}",
    f"@stryker-mutator/vitest-runner@{STRYKER_VERSION}",
)

LOCKFILE_PATTERNS: dict[str, list[str]] = {
    "mutmut_adapter": ["requirements.txt", "requirements-dev.txt", "pyproject.toml", "Pipfile", "poetry.lock"],
    "pytest_adapter": ["requirements.txt", "requirements-dev.txt", "pyproject.toml", "Pipfile", "poetry.lock"],
    "junit_adapter": ["pom.xml", "build.gradle", "build.gradle.kts"],
    "jest_adapter": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"],
    "stryker_adapter": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"],
    "go_test_adapter": ["go.mod", "go.sum"],
    "dotnet_test_adapter": ["*.csproj", "*.sln"],
    "playwright_adapter": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"],
    "security_adapter": [
        "requirements.txt", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
        "go.sum", "poetry.lock", "Pipfile.lock", "Cargo.lock", "pyproject.toml",
    ],
}


def iso_week_cache_suffix(moment: Any) -> str:
    """Weekly cache rotation key using the ISO year (not calendar year)."""
    iso_year, iso_week, _ = moment.isocalendar()
    return f"w{iso_year}-{iso_week}"


def prepare_adapter_environments(
    *,
    workspace_path: Path,
    project: Project,
    checks: list[PlanCheck],
    source_path: Path,
    image_resolver: Callable[[str], str],
    sandbox_factory: Callable[..., DockerSandbox],
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, tuple[Path, dict[str, str]]]:
    """Phase 1: Prepare dependencies into persistent project-scoped .asta/env_cache/.

    Returns mapping adapter_id -> (cache_dir, runtime_env_overrides) for read-only
    mounting during Phase 2 execution.
    """
    adapter_lockfiles: dict[str, list[str]] = {}
    adapter_pkg_dirs: dict[str, str] = {}
    for check in checks:
        if check.state != "included" or check.adapter_id in {"httpx_adapter", "schemathesis_adapter", "protocol_adapter", "async_adapter", "m5d_adapter", "mobile_adapter", "mobile_ios_adapter"}:
            continue
        adapter_id = check.adapter_id
        spec = check.execution_spec or {}
        if spec.get("execution_mode") == "black_box_web":
            continue
        pkg_dir = str(spec.get("package_dir") or ".").strip("/") or "."
        adapter_pkg_dirs.setdefault(adapter_id, pkg_dir)
        bucket = adapter_lockfiles.setdefault(adapter_id, [])
        for lf in spec.get("lockfiles", []):
            if lf not in bucket:
                bucket.append(lf)

        patterns = LOCKFILE_PATTERNS.get(adapter_id, [])
        search_root = source_path if pkg_dir == "." else (source_path / pkg_dir)
        skip_parts = set(IGNORED_HASH_DIRS) | {"dist", "build"}
        for pattern in patterns:
            if pattern.startswith("*"):
                for match in glob.glob(str(search_root / "**" / pattern), recursive=True):
                    rel_path = Path(match).relative_to(source_path)
                    if any(part in skip_parts for part in rel_path.parts):
                        continue
                    rel = rel_path.as_posix()
                    if rel not in bucket:
                        bucket.append(rel)
            else:
                candidate = search_root / pattern
                if candidate.exists():
                    rel = candidate.relative_to(source_path).as_posix()
                    if rel not in bucket:
                        bucket.append(rel)
                elif search_root != source_path and (source_path / pattern).exists():
                    if pattern not in bucket:
                        bucket.append(pattern)
                else:
                    for match in sorted(search_root.rglob(pattern)):
                        if not match.is_file():
                            continue
                        rel_path = match.relative_to(source_path)
                        if any(part in skip_parts for part in rel_path.parts):
                            continue
                        rel = rel_path.as_posix()
                        if rel not in bucket:
                            bucket.append(rel)

    prepared_caches: dict[str, tuple[Path, dict[str, str]]] = {}
    # pytest first so mutmut can reuse its cache (same project deps).
    ordered = sorted(adapter_lockfiles.items(), key=lambda kv: kv[0] != "pytest_adapter")
    for adapter_id, lockfiles in ordered:
        if adapter_id == "mutmut_adapter" and "pytest_adapter" in prepared_caches:
            cache_dir = prepared_caches["pytest_adapter"][0]
            prepared_caches[adapter_id] = (cache_dir, {
                "PYTHONPATH": "/workspace/env_cache/py:/opt/asta",
                "PATH": "/usr/local/bin:/workspace/env_cache/py/bin:/usr/bin:/bin",
            })
            continue
        if not lockfiles:
            continue

        adapter_check = next(
            (c for c in checks if c.adapter_id == adapter_id and c.state == "included"),
            None,
        )
        if not adapter_check:
            continue

        if progress_cb:
            progress_cb(f"Preparing {adapter_id} environment ({', '.join(lockfiles)})...")

        spec = adapter_check.execution_spec or {}
        limits_cfg = spec.get("limits", {})
        limits = ResourceLimits(
            cpu_cores=float(limits_cfg.get("cpu_cores", 2.0)),
            memory_mb=int(limits_cfg.get("memory_mb", 2048)),
            disk_mb=int(limits_cfg.get("disk_mb", 512)),
            max_processes=int(limits_cfg.get("max_processes", 50)),
            wall_clock_seconds=int(limits_cfg.get("timeout_seconds", 300)),
            output_mb=int(limits_cfg.get("output_mb", 5)),
        )
        req = ExecutionRequest(
            command=spec.get("command_argv", ["python", "-m", "pytest"]),
            workdir=spec.get("workdir", "/workspace/source"),
            env={},
            resource_limits=limits,
            network_policy=NetworkPolicy(enabled=False, allowed_hosts=[], allow_dns=False),
            mounts=[MountSpec(source=str(source_path), target="/workspace/source", read_only=True)],
            timeout_seconds=int(limits_cfg.get("timeout_seconds", 300)),
        )

        img_name = image_resolver(adapter_id)
        pkg_dir = adapter_pkg_dirs.get(adapter_id, ".")
        sandbox = sandbox_factory(run_id=f"prep-{uuid.uuid4().hex[:8]}", image=img_name)
        try:
            prov = sandbox.get_image_provenance() if hasattr(sandbox, "get_image_provenance") else {}
            img_id = str(prov.get("image_id") or img_name)
            cache_key = DockerSandbox.compute_env_cache_key(source_path, lockfiles, adapter_id, img_id)
            if adapter_id == "security_adapter":
                cache_key = f"{cache_key}-{iso_week_cache_suffix(datetime.now(UTC))}"
            cache_dir = (workspace_path / ".asta" / "env_cache" / project.id / cache_key).resolve()
            try:
                sandbox.prepare_env(
                    req,
                    lockfiles=lockfiles,
                    cache_dir=cache_dir,
                    cache_key=cache_key,
                    adapter_id=adapter_id,
                    package_dir=pkg_dir,
                )
            except TypeError:
                sandbox.prepare_env(req, lockfiles=lockfiles)

            if DockerSandbox.is_env_cache_ready(cache_dir, cache_key):
                env_overrides: dict[str, str] = {}
                if adapter_id == "pytest_adapter":
                    env_overrides["PYTHONPATH"] = "/workspace/env_cache/py:/workspace/source"
                    env_overrides["PATH"] = "/workspace/env_cache/py/bin:/usr/local/bin:/usr/bin:/bin"
                elif adapter_id == "mutmut_adapter":
                    # No /workspace/source: mutated copy must win imports.
                    env_overrides["PYTHONPATH"] = "/workspace/env_cache/py:/opt/asta"
                    env_overrides["PATH"] = "/usr/local/bin:/workspace/env_cache/py/bin:/usr/bin:/bin"
                elif adapter_id in {"jest_adapter", "playwright_adapter", "stryker_adapter"}:
                    env_overrides["NODE_PATH"] = "/workspace/env_cache/node/node_modules"
                    env_overrides["PATH"] = "/workspace/env_cache/node/node_modules/.bin:/usr/local/bin:/usr/bin:/bin"
                elif adapter_id == "go_test_adapter":
                    env_overrides["GOMODCACHE"] = "/workspace/env_cache/go/pkg/mod"
                    env_overrides["GOPATH"] = "/workspace/env_cache/go"
                    env_overrides["GOCACHE"] = "/workspace/outputs/.gocache"
                    env_overrides["GOTMPDIR"] = "/workspace/outputs/.gotmp"
                elif adapter_id == "junit_adapter":
                    env_overrides["MAVEN_OPTS"] = "-Dmaven.repo.local=/workspace/env_cache/m2"
                    env_overrides["GRADLE_USER_HOME"] = "/workspace/env_cache/gradle"
                elif adapter_id == "dotnet_test_adapter":
                    env_overrides["NUGET_PACKAGES"] = "/workspace/env_cache/nuget"
                prepared_caches[adapter_id] = (cache_dir, env_overrides)
        except Exception as exc:
            msg = f"Dependency installation for {adapter_id} failed: {exc}"
            if "No space left" in str(exc):
                msg += " (Docker disk full: free space, e.g. docker builder prune / docker image prune -a, then rerun)"
            logger.warning(msg)
            if progress_cb:
                progress_cb(msg)
        finally:
            sandbox.cleanup()

    return prepared_caches
