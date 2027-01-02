"""Android sandbox pids/CPU caps: qemu TCG threads exceed generic caps.

Manual run m6a-run-9: emulator died during boot with
``qemu_thread_create: Resource temporarily unavailable``. Docker's
``pids_limit`` counts threads, and the Android adapter inherited the
generic ``max_processes=50`` / ``cpu_cores=2.0`` manifest limits, far
below what qemu (TCG) + adb + the Maestro JVM spawn. Android alone
gets 1024 pids / 4 cores (memory already 4096 MB); iOS and other
adapters keep their caps. Host-side only: planner binds manifest
limits into the execution spec, runner/watchdog enforce on host.
"""
import pytest
from pydantic import ValidationError

from asta.adapters.manifest import AdapterLimits
from asta.adapters.mobile_adapter import (
    IOS_ADAPTER_MANIFEST,
    MOBILE_ADAPTER_MANIFEST,
)
from asta.mobile.models import (
    ANDROID_CPU_CORES,
    ANDROID_MAX_PROCESSES,
    ANDROID_MEMORY_MB,
)
from asta.planner_specs import _limits_from_manifest
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.sandbox import (
    ExecutionRequest,
    NetworkPolicy,
    ResourceLimits,
)


def test_android_limits_cover_qemu_tcg_threads():
    limits = MOBILE_ADAPTER_MANIFEST.limits
    assert ANDROID_MAX_PROCESSES >= 1024
    assert limits.max_processes == ANDROID_MAX_PROCESSES
    assert ANDROID_CPU_CORES >= 4.0
    assert limits.cpu_cores == ANDROID_CPU_CORES
    assert limits.memory_mb == ANDROID_MEMORY_MB == 4096
    # iOS host-gate worker spawns almost nothing; caps unchanged.
    ios = IOS_ADAPTER_MANIFEST.limits
    assert ios.max_processes == 50
    assert ios.cpu_cores == 2.0
    assert ios.memory_mb == 512


def test_manifest_ceiling_allows_android_but_stays_bounded():
    assert AdapterLimits(max_processes=1024).max_processes == 1024
    with pytest.raises(ValidationError):
        AdapterLimits(max_processes=1025)
    # Generic default unchanged for every other adapter.
    assert AdapterLimits().max_processes == 50
    assert AdapterLimits().cpu_cores == 2.0


def test_planner_binds_android_limits_into_execution_spec():
    bound = _limits_from_manifest(MOBILE_ADAPTER_MANIFEST)
    assert bound["max_processes"] == ANDROID_MAX_PROCESSES
    assert bound["cpu_cores"] == ANDROID_CPU_CORES
    assert bound["memory_mb"] == 4096


class _FakeAPI:
    def create_host_config(self, **kwargs):
        return dict(kwargs)


class _FakeClient:
    def __init__(self):
        self.api = _FakeAPI()


def test_docker_host_config_maps_android_limits():
    bound = _limits_from_manifest(MOBILE_ADAPTER_MANIFEST)
    request = ExecutionRequest(
        command=["python", "-m", "asta.worker.mobile_worker"],
        workdir="/workspace/source", env={},
        resource_limits=ResourceLimits(
            cpu_cores=bound["cpu_cores"],
            memory_mb=bound["memory_mb"],
            disk_mb=bound["disk_mb"],
            max_processes=bound["max_processes"],
        ),
        network_policy=NetworkPolicy(), mounts=[],
        timeout_seconds=660, devices=("/dev/kvm",))
    sb = DockerSandbox.__new__(DockerSandbox)
    sb._docker_client = _FakeClient()
    sb._docker_mounts = {}
    sb._network_name = None
    host_config = sb._build_host_config(request)
    assert host_config["pids_limit"] == 1024
    # cpu_quota/cpu_period = 4 cores.
    assert host_config["cpu_quota"] == 400000
    assert host_config["cpu_period"] == 100000
    assert host_config["mem_limit"] == "4096m"
    assert host_config["memswap_limit"] == "4096m"
