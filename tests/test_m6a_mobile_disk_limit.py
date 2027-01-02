"""Android scratch-disk cap: AVD + APK exceed the generic 2 GiB cap.

Manual run m6a-run-6: container killed with ``disk_limit_exceeded``
because the AVD (userdata/system images) and installed APK live under
the /workspace/outputs scratch bind mount the watchdog measures.
The Android adapter alone gets 16 GiB; iOS and other adapters keep
their caps, and ``asta doctor`` warns below the same free-space floor.
"""
from asta.adapters.mobile_adapter import (
    IOS_ADAPTER_MANIFEST,
    MOBILE_ADAPTER_MANIFEST,
)
from asta.doctor import MIN_DISK_FREE_BYTES, run_doctor
from asta.mobile.models import ANDROID_DISK_MB


def test_android_disk_cap_covers_avd_and_apk():
    assert ANDROID_DISK_MB == 16 * 1024
    assert MOBILE_ADAPTER_MANIFEST.limits.disk_mb == ANDROID_DISK_MB
    # iOS host-gate worker writes almost nothing; cap unchanged.
    assert IOS_ADAPTER_MANIFEST.limits.disk_mb == 128


def test_doctor_disk_floor_aligns_with_android_cap(tmp_path):
    assert MIN_DISK_FREE_BYTES == ANDROID_DISK_MB * 1024 * 1024

    def runner(argv, *, timeout=20):
        return 0, "27.0.0\n", ""

    low = run_doctor(workspace=tmp_path, runner=runner,
                     which=lambda t: "/usr/bin/docker",
                     disk_free=MIN_DISK_FREE_BYTES - 1, port_free=True)
    disk = next(c for c in low["checks"] if c["name"] == "disk")
    assert disk["status"] == "warn"
    assert "16 GiB" in disk["detail"]

    enough = run_doctor(workspace=tmp_path, runner=runner,
                        which=lambda t: "/usr/bin/docker",
                        disk_free=MIN_DISK_FREE_BYTES, port_free=True)
    disk = next(c for c in enough["checks"] if c["name"] == "disk")
    assert disk["status"] == "ok"
