#!/usr/bin/env python3
"""
ASTA Subprocess Sandbox — Fallback Execution Backend

Reduced isolation for environments without Docker.
Implements: process-group kill, working dir jail, env scrubbing,
best-effort resource limits (RLIMIT on Unix, polling on Windows).
"""

from __future__ import annotations

import atexit
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

try:
    import resource

    RESOURCE_AVAILABLE = True
except ImportError:
    RESOURCE_AVAILABLE = False

try:
    import psutil

    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

from asta.worker.sandbox import (
    BaseSandbox,
    ExecutionRequest,
    ExecutionResult,
    MountSpec,
    ProgressCallback,
    ResourceLimits,
    SandboxBackend,
)

logger = logging.getLogger(__name__)


class SubprocessSandbox(BaseSandbox):
    """Subprocess-based sandbox with reduced isolation.

    Provides best-effort isolation:
    - Process group kill (SIGKILL / taskkill /T /F)
    - Working directory jail via bind mounts or copy fallback
    - Environment scrubbing
    - Resource limits via RLIMIT (Unix) or psutil polling (Windows)
    """

    def __init__(
        self,
        default_limits: ResourceLimits | None = None,
        artifact_dir: Path | None = None,
    ):
        super().__init__()
        self._default_limits = default_limits or ResourceLimits()
        self._artifact_dir = artifact_dir or Path.home() / ".asta" / "artifacts"
        self._artifact_dir.mkdir(parents=True, exist_ok=True)

        # Runtime state
        self._process: subprocess.Popen | None = None
        self._process_group_id: int | None = None
        self._temp_dirs: list[Path] = []
        self._prepared_request: ExecutionRequest | None = None
        self._jailed_workdir: Path | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stdout_chunks: list[str] = []
        self._stderr_chunks: list[str] = []
        self._stdout_size = 0
        self._stderr_size = 0
        self._output_lock = threading.Lock()
        self._deadline: float | None = None
        self._timed_out = False
        self._killed = False
        self._last_monitor = 0.0

        # Register cleanup on interpreter exit
        atexit.register(self.cleanup)

    @property
    def backend(self) -> SandboxBackend:
        return SandboxBackend.SUBPROCESS

    @property
    def is_available(self) -> bool:
        """Subprocess sandbox is always available."""
        return True

    def get_sandbox_info(self) -> dict[str, Any]:
        info = {
            "backend": self.backend.value,
            "sandbox_id": self.sandbox_id,
            "prepared": self._prepared,
            "psutil_available": PSUTIL_AVAILABLE,
            "platform": sys.platform,
            # Honest isolation contract: this backend is reduced isolation.
            # It does NOT provide filesystem, network, or privilege
            # isolation; only DockerSandbox does. Callers must not claim
            # otherwise.
            "isolation_level": "reduced",
            "filesystem_isolation": False,
            "network_isolation": False,
            "privilege_isolation": False,
            "temp_dirs": [str(p) for p in self._temp_dirs],
            "jailed_workdir": str(self._jailed_workdir) if self._jailed_workdir else None,
        }
        if self._process:
            info["pid"] = self._process.pid
            info["process_group"] = self._process_group_id
        return info

    def prepare(self, request: ExecutionRequest) -> None:
        """Validate request and create working directory jail."""
        # Run common validation
        self._validate_request(request)

        # Validate mounts exist
        for mount in request.mounts:
            source = Path(mount.source).resolve()
            if not source.exists():
                raise ValueError(f"Mount source does not exist: {source}")

        # Create working directory jail
        self._jailed_workdir = self._create_workdir_jail(request.workdir, request.mounts)

        # Store prepared request for execute()
        self._prepared_request = request
        self._prepared = True

        logger.info(
            f"Subprocess sandbox {self.sandbox_id} prepared: jailed_workdir={self._jailed_workdir}"
        )

    def execute(
        self, request: ExecutionRequest, progress: ProgressCallback | None = None
    ) -> ExecutionResult:
        """Execute the prepared command in a jailed subprocess."""
        if not self._prepared or self._prepared_request != request:
            raise RuntimeError("Sandbox not prepared for this request. Call prepare() first.")

        if progress:
            progress("starting", "Preparing jailed environment", 0.05)

        # Scrub environment
        scrubbed_env = self._scrub_environment(request.env)

        # Resource limits are applied in the CHILD via preexec_fn (see
        # _start_process). Never call setrlimit in this host process: hard
        # RLIMIT_AS/NPROC/CPU limits are irreversible and would permanently
        # cripple ASTA itself after the first subprocess run.

        # Set deadline
        self._deadline = time.monotonic() + request.timeout_seconds
        self._timed_out = False
        self._killed = False
        self._stdout_chunks.clear()
        self._stderr_chunks.clear()
        self._stdout_size = 0
        self._stderr_size = 0

        output_limit = request.resource_limits.output_mb * 1024 * 1024

        # Start process in new process group
        start_time = time.monotonic()

        if progress:
            progress("starting", "Starting process group", 0.1)

        try:
            self._process = self._start_process(request, scrubbed_env)
            self._process_group_id = self._get_process_group_id(self._process.pid)
        except Exception as e:
            raise RuntimeError(f"Failed to start process: {e}") from e

        if progress:
            progress("running", f"Process {self._process.pid} running", 0.15)

        # Start reader threads for stdout/stderr
        self._stdout_thread = threading.Thread(
            target=self._read_stream, args=(self._process.stdout, True, output_limit), daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stream, args=(self._process.stderr, False, output_limit), daemon=True
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        # Wait with timeout enforcement
        return self._wait_and_collect(request, start_time, progress)

    def cleanup(self) -> None:
        """Release all resources. Idempotent and exception-safe."""
        # 1. Kill process group unconditionally: grandchildren can outlive
        # the main process in the same group.
        if self._process_group_id is not None:
            self._kill_process_group(self._process_group_id)
        if self._process and self._process.poll() is None:
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

        # 2. Wait for reader threads
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread and thread.is_alive():
                thread.join(timeout=1)

        # 3. Cleanup temp directories (including jailed workdir)
        for temp_dir in self._temp_dirs:
            try:
                self._cleanup_mounts(temp_dir)
                import shutil

                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass
        self._temp_dirs.clear()
        self._jailed_workdir = None

        self._prepared = False
        self._prepared_request = None
        self._process = None
        self._process_group_id = None
        try:
            atexit.unregister(self.cleanup)
        except Exception:
            pass
        logger.debug(f"Subprocess sandbox {self.sandbox_id} cleaned up")

    # =========================================================================
    # Private Implementation Methods
    # =========================================================================

    def _create_workdir_jail(self, workdir: str, mounts: list[MountSpec]) -> Path:
        """Create isolated working directory with bind-mounted sources."""
        # Create jail root in temp
        jail_root = Path(tempfile.mkdtemp(prefix=f"asta-jail-{self.sandbox_id}-"))
        self._temp_dirs.append(jail_root)

        # Create workdir inside jail
        # workdir is like "/workspace" - make it relative
        rel_workdir = workdir.lstrip("/")
        if ".." in Path(rel_workdir).parts:
            raise ValueError(f"Workdir traversal disallowed: {workdir}")
        jailed_workdir = jail_root / rel_workdir
        jailed_workdir.mkdir(parents=True, exist_ok=True)

        # Bind-mount or copy sources
        for mount in mounts:
            source = Path(mount.source).resolve()
            if any(part in {".ssh", ".aws", ".gnupg"} for part in source.parts) or source == Path.home().resolve():
                raise ValueError(f"Sensitive mount source disallowed: {source}")
            if ".." in Path(mount.target).parts:
                raise ValueError(f"Mount target traversal disallowed: {mount.target}")
            # Mount target is absolute path inside sandbox (e.g., "/workspace/rw_mount")
            # We need to map it relative to the workdir, not the jail root
            # So "/workspace/rw_mount" with workdir="/workspace" -> "rw_mount"
            target_rel = mount.target.lstrip("/")
            if target_rel.startswith(rel_workdir + "/"):
                target_rel = target_rel[len(rel_workdir) + 1 :]
            elif target_rel == rel_workdir:
                target_rel = "."
            target = (jailed_workdir / target_rel).resolve()
            if not target.is_relative_to(jail_root.resolve()):
                raise ValueError(f"Mount target escapes jail: {mount.target}")
            target.parent.mkdir(parents=True, exist_ok=True)

            if sys.platform == "linux" and mount.read_only:
                # Linux: try bind mount read-only
                try:
                    # Requires root/CAP_SYS_ADMIN - usually not available
                    # Fall back to copy for now
                    raise OSError("Bind mount requires privileges")
                except (OSError, PermissionError):
                    # Fallback: copy
                    self._copy_tree(source, target)
            else:
                # Copy for Windows, non-read-only, or fallback
                self._copy_tree(source, target)

        return jailed_workdir

    def _copy_tree(self, src: Path, dst: Path) -> None:
        """Copy directory tree, handling existing destinations."""
        import shutil

        if dst.exists():
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        if src.is_dir():

            def _ignore_unsafe(dirpath: str, names: list[str]) -> list[str]:
                # Never copy symlinks (they would point outside the jail or
                # leak target content) or special files (fifo/socket/device).
                ignored = []
                for name in names:
                    entry = Path(dirpath) / name
                    try:
                        if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
                            ignored.append(name)
                    except OSError:
                        ignored.append(name)
                return ignored

            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_ignore_unsafe)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    def _cleanup_mounts(self, jail_root: Path) -> None:
        """Unmount any bind mounts (Linux)."""
        if sys.platform == "linux":
            try:
                # Find and unmount any bind mounts under jail_root
                import subprocess

                result = subprocess.run(
                    ["findmnt", "-n", "-o", "TARGET", str(jail_root)],
                    capture_output=True,
                    text=True,
                )
                for line in result.stdout.strip().split("\n"):
                    if line.startswith(str(jail_root)):
                        subprocess.run(["umount", line], capture_output=True)
            except Exception:
                pass

    @staticmethod
    def _count_uid_processes() -> int:
        """Count processes for the current real UID (Linux /proc scan)."""
        try:
            uid = os.getuid()  # type: ignore[attr-defined]
        except AttributeError:
            return 0
        count = 0
        try:
            entries = os.listdir("/proc")
        except OSError:
            return 0
        for entry in entries:
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/status", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        if line.startswith("Uid:"):
                            if int(line.split()[1]) == uid:
                                count += 1
                            break
            except (OSError, ValueError, IndexError):
                continue
        return count

    @staticmethod
    def _child_resource_limits(limits: ResourceLimits, nproc_soft: int = 0) -> None:
        """Apply resource limits in the forked child (preexec_fn only).

        Soft limits only: lowering a hard limit is irreversible for the
        child tree and unnecessary. RLIMIT_NPROC counts processes per real
        UID, not per process tree, so the caller passes nproc_soft =
        (current UID process count + max_processes): the child tree may add
        at most max_processes processes, and a fork bomb hits the kernel
        limit immediately instead of relying on polling. Host-side
        monitoring in _monitor_resources is the second line of defence.
        """
        if not RESOURCE_AVAILABLE or sys.platform == "win32":
            return
        try:
            if limits.memory_mb > 0:
                mem_bytes = limits.memory_mb * 1024 * 1024
                _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                resource.setrlimit(
                    resource.RLIMIT_AS,
                    (min(mem_bytes, hard) if hard != resource.RLIM_INFINITY else mem_bytes,
                     hard if hard != resource.RLIM_INFINITY else mem_bytes),
                )
            if limits.wall_clock_seconds > 0:
                _soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
                cpu = limits.wall_clock_seconds
                resource.setrlimit(
                    resource.RLIMIT_CPU,
                    (min(cpu, hard) if hard != resource.RLIM_INFINITY else cpu,
                     hard if hard != resource.RLIM_INFINITY else cpu + 1),
                )
            if limits.disk_mb > 0:
                disk_bytes = limits.disk_mb * 1024 * 1024
                _soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
                resource.setrlimit(
                    resource.RLIMIT_FSIZE,
                    (min(disk_bytes, hard) if hard != resource.RLIM_INFINITY else disk_bytes,
                     hard if hard != resource.RLIM_INFINITY else disk_bytes),
                )
            if nproc_soft > 0:
                _soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
                resource.setrlimit(
                    resource.RLIMIT_NPROC,
                    (
                        min(nproc_soft, hard) if hard != resource.RLIM_INFINITY else nproc_soft,
                        hard if hard != resource.RLIM_INFINITY else nproc_soft,
                    ),
                )
            # No core dumps from sandboxed code.
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (ValueError, OSError):
            pass

    def _start_process(self, request: ExecutionRequest, env: dict[str, str]) -> subprocess.Popen:
        """Start process in new process group."""
        jailed_workdir = str(self._jailed_workdir)

        if sys.platform == "win32":
            # Windows: CREATE_NEW_PROCESS_GROUP
            creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP
            self._process = subprocess.Popen(
                request.command,
                cwd=jailed_workdir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if request.stdin_input else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,
            )
        else:
            # Unix: setpgid + child-only resource limits in preexec_fn
            limits = request.resource_limits
            nproc_soft = (
                self._count_uid_processes() + limits.max_processes
                if limits.max_processes > 0
                else 0
            )

            def preexec():
                os.setpgrp()
                # Reset signal handlers
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                SubprocessSandbox._child_resource_limits(limits, nproc_soft)

            self._process = subprocess.Popen(
                request.command,
                cwd=jailed_workdir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if request.stdin_input else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                preexec_fn=preexec,
            )

        # Send stdin in a thread: a child that never reads must not block
        # past the execution deadline.
        if request.stdin_input and self._process.stdin:
            import threading as _threading

            def _feed() -> None:
                try:
                    self._process.stdin.write(request.stdin_input)
                    self._process.stdin.close()
                except Exception:
                    pass

            _threading.Thread(target=_feed, daemon=True).start()

        return self._process

    def _get_process_group_id(self, pid: int) -> int:
        """Get process group ID for killing."""
        if sys.platform == "win32":
            return pid  # On Windows, we use the PID with taskkill /T
        try:
            return os.getpgid(pid)
        except Exception:
            return pid

    def _read_stream(self, stream, is_stdout: bool, output_limit: int) -> None:
        """Read stream in background thread with size limiting."""
        if not stream:
            return

        chunks = self._stdout_chunks if is_stdout else self._stderr_chunks
        size_var = "_stdout_size" if is_stdout else "_stderr_size"

        try:
            for line in stream:
                with self._output_lock:
                    current_size = getattr(self, size_var)
                    if current_size + len(line) <= output_limit:
                        chunks.append(line)
                        setattr(self, size_var, current_size + len(line))
                    elif current_size < output_limit:
                        remaining = output_limit - current_size
                        chunks.append(line[:remaining] + "\n[TRUNCATED]")
                        setattr(self, size_var, output_limit)
                    # else: keep draining/discarding so the child never
                    # blocks on a full pipe and dies as a false timeout.
        except Exception:
            pass

    def _wait_and_collect(
        self, request: ExecutionRequest, start_time: float, progress: ProgressCallback | None
    ) -> ExecutionResult:
        """Wait for process with timeout and resource monitoring."""
        timeout = request.timeout_seconds
        poll_interval = 0.1

        while True:
            # Check if process exited
            exit_code = self._process.poll()
            if exit_code is not None:
                break

            # Check timeout
            if time.monotonic() >= self._deadline:
                self._timed_out = True
                self._kill_process_group(self._process_group_id)
                self._killed = True
                break

            # Check resource limits via host-side monitoring (all platforms;
            # process-count/RSS cannot be enforced by rlimits alone).
            now = time.monotonic()
            if now - getattr(self, "_last_monitor", 0.0) >= 0.25:
                self._last_monitor = now
                self._monitor_resources(request.resource_limits)
                if self._killed:
                    break

            # Progress callback
            if progress:
                elapsed = time.monotonic() - start_time
                progress("running", f"Running... {elapsed:.1f}s", min(elapsed / timeout, 0.9))

            time.sleep(poll_interval)

        # Kill any surviving grandchildren in the group, then reap.
        self._kill_process_group(self._process_group_id)
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._kill_process_group(self._process_group_id)
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        # Let reader threads drain buffered output, then close pipes (a
        # surviving grandchild could otherwise hold them open forever).
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread and thread.is_alive():
                thread.join(timeout=2)
        for stream in (self._process.stdout, self._process.stderr, self._process.stdin):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread and thread.is_alive():
                thread.join(timeout=1)

        duration = time.monotonic() - start_time

        # Get final exit code
        if self._timed_out:
            exit_code = -1
        else:
            exit_code = self._process.returncode if self._process.returncode is not None else -1

        if progress:
            status = "timed out" if self._timed_out else f"exit code {exit_code}"
            progress("completed", f"Process {status}", 1.0)

        # Collect resource usage
        resource_usage = self._collect_resource_usage()
        resource_usage.setdefault("isolation_level", "reduced")
        resource_usage.setdefault("network_isolation", "not_enforced_subprocess")

        return ExecutionResult(
            exit_code=exit_code,
            stdout="".join(self._stdout_chunks),
            stderr="".join(self._stderr_chunks),
            timed_out=self._timed_out,
            killed=self._killed,
            duration_seconds=duration,
            resource_usage=resource_usage,
            artifacts=[],  # Subprocess sandbox doesn't have separate artifact dir
        )

    def _kill_process_group(self, pgid: int | None) -> bool:
        """Kill entire process group cross-platform."""
        if pgid is None:
            return False

        try:
            if sys.platform == "win32":
                # Windows: taskkill /T /F /PID <pgid>
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pgid)], capture_output=True, timeout=5
                )
            else:
                # Unix: killpg with SIGKILL
                os.killpg(pgid, signal.SIGKILL)
            logger.warning(f"Killed process group {pgid}")
            return True
        except Exception as e:
            logger.error(f"Failed to kill process group {pgid}: {e}")
            return False

    def _process_tree_stats(self) -> tuple[int, float] | None:
        """Return (process_count, total_rss_mb) for the child tree, or None."""
        if not self._process:
            return None
        root_pid = self._process.pid
        if PSUTIL_AVAILABLE:
            try:
                proc = psutil.Process(root_pid)
                children = proc.children(recursive=True)
                rss = proc.memory_info().rss
                for child in children:
                    try:
                        rss += child.memory_info().rss
                    except Exception:
                        pass
                return len(children) + 1, rss / 1024 / 1024
            except Exception:
                return None
        if sys.platform.startswith("linux"):
            # /proc scan: build ppid map, walk descendants of root_pid.
            try:
                ppid_by_pid: dict[int, int] = {}
                rss_by_pid: dict[int, int] = {}
                page_kb = os.sysconf("SC_PAGE_SIZE") // 1024
                for entry in os.listdir("/proc"):
                    if not entry.isdigit():
                        continue
                    try:
                        with open(f"/proc/{entry}/stat", "rb") as fh:
                            stat = fh.read()
                        # comm may contain spaces/parens; fields after last ')'
                        rest = stat[stat.rfind(b")") + 2 :].split()
                        ppid_by_pid[int(entry)] = int(rest[1])
                        rss_by_pid[int(entry)] = int(rest[21]) * page_kb
                    except (OSError, ValueError, IndexError):
                        continue
                if root_pid not in ppid_by_pid:
                    return None
                count = 0
                rss_kb = 0
                stack = [root_pid]
                seen: set[int] = set()
                children_map: dict[int, list[int]] = {}
                for pid, ppid in ppid_by_pid.items():
                    children_map.setdefault(ppid, []).append(pid)
                while stack:
                    pid = stack.pop()
                    if pid in seen:
                        continue
                    seen.add(pid)
                    count += 1
                    rss_kb += rss_by_pid.get(pid, 0)
                    stack.extend(children_map.get(pid, []))
                return count, rss_kb / 1024
            except OSError:
                return None
        return None

    def _monitor_resources(self, limits: ResourceLimits) -> None:
        """Kill the process group if tree process-count/RSS limits are exceeded."""
        if not self._process or self._process.poll() is not None:
            return
        stats = self._process_tree_stats()
        if stats is None:
            return
        count, rss_mb = stats
        if limits.max_processes > 0 and count > limits.max_processes:
            logger.warning(
                f"Process limit exceeded: {count} > {limits.max_processes}; killing group"
            )
            self._kill_process_group(self._process_group_id)
            self._killed = True
            return
        # RSS check only when a tight limit is set; RLIMIT_AS is the primary
        # memory guard and RSS of a fresh interpreter can exceed small limits
        # that are meant as virtual-memory caps in tests.
        if limits.memory_mb > 0 and rss_mb > limits.memory_mb * 4:
            logger.warning(
                f"Memory limit exceeded: {rss_mb:.1f}MB RSS > {limits.memory_mb}MB; killing group"
            )
            self._kill_process_group(self._process_group_id)
            self._killed = True

    def _collect_resource_usage(self) -> dict[str, Any]:
        """Collect resource usage stats."""
        usage = {}

        if PSUTIL_AVAILABLE and self._process:
            try:
                proc = psutil.Process(self._process.pid)
                usage["cpu_percent"] = proc.cpu_percent(interval=0.1)
                usage["memory_mb"] = round(proc.memory_info().rss / 1024 / 1024, 2)
                usage["num_threads"] = proc.num_threads()
                usage["num_fds"] = proc.num_fds() if hasattr(proc, "num_fds") else 0

                # Children
                children = proc.children(recursive=True)
                usage["child_processes"] = len(children)

                # Total memory including children
                total_mem = proc.memory_info().rss
                for child in children:
                    try:
                        total_mem += child.memory_info().rss
                    except Exception:
                        pass
                usage["total_memory_mb"] = round(total_mem / 1024 / 1024, 2)

            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            except Exception as e:
                usage["error"] = str(e)

        return usage


__all__ = ["SubprocessSandbox"]
