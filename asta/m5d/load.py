"""Bounded ASTA-native load worker: caps re-enforced, thresholds verdict."""
from __future__ import annotations

import json
import math
import threading
import time
from typing import Any

from asta.m5d.models import MAX_DURATION, MAX_RPS, MAX_USERS, finalize_result
from asta.worker.m5d_worker import resolve


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def run_load_check(ctx: Any, check: Any, *, credential: str | None = None,
                   clients: dict[str, Any] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    # Caps re-enforced in worker (plan validation is not trusted alone).
    if check.users > MAX_USERS or check.rps > MAX_RPS \
            or check.duration_seconds > MAX_DURATION:
        return finalize_result(
            check, kind="load", assertions=[], duration=0.0,
            error=f"load caps exceeded in worker: users={check.users} "
                  f"rps={check.rps} duration={check.duration_seconds}")
    url = resolve(ctx.base_url, check.target)
    headers: dict[str, str] = {}
    if credential:
        headers["Authorization"] = f"Bearer {credential}"
    payload = json.dumps(check.body).encode() if check.body is not None else None
    if payload:
        headers["Content-Type"] = "application/json"
    latencies: list[float] = []
    errors = 0
    total = 0
    lock = threading.Lock()
    deadline = started + check.duration_seconds
    interval = 1.0 / check.rps

    def one_request() -> None:
        nonlocal errors, total
        t0 = time.monotonic()
        try:
            resp = ctx.request(url, check.method, dict(headers), payload, timeout=10.0)
            ok = 200 <= int(resp.status_code) < 400
        except Exception:
            ok = False
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        with lock:
            total += 1
            latencies.append(elapsed_ms)
            if not ok:
                errors += 1

    # Deterministic pacing: schedule at approved RPS, concurrency capped
    # by users semaphore. Ramp linearly scales rate over ramp_seconds.
    sem = threading.Semaphore(check.users)
    threads: list[threading.Thread] = []
    next_at = started
    while time.monotonic() < deadline:
        now = time.monotonic()
        if now < next_at:
            time.sleep(min(next_at - now, 0.05))
            continue
        ramp_factor = 1.0
        if check.ramp_seconds:
            ramp_factor = min(1.0, max(0.1, (now - started) / check.ramp_seconds))
        next_at = now + interval / ramp_factor

        def worker() -> None:
            with sem:
                one_request()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join(timeout=15)
    duration = time.monotonic() - started
    if total == 0:
        return finalize_result(check, kind="load", assertions=[],
                               duration=duration,
                               error="load worker completed no requests (transport error)")
    metrics = {
        "users": check.users, "target_rps": check.rps,
        "duration_seconds": round(duration, 3), "requests": total,
        "errors": errors, "error_rate_pct": round(100.0 * errors / total, 3),
        "achieved_rps": round(total / max(duration, 0.001), 3),
        "p50_ms": round(percentile(latencies, 50), 3),
        "p95_ms": round(percentile(latencies, 95), 3),
        "p99_ms": round(percentile(latencies, 99), 3),
        "caveat": "sandbox numbers, not production capacity",
    }
    assertions = []
    checks = [
        ("p50_ms", metrics["p50_ms"], "<="), ("p95_ms", metrics["p95_ms"], "<="),
        ("p99_ms", metrics["p99_ms"], "<="),
        ("error_rate_pct", metrics["error_rate_pct"], "<="),
        ("min_rps", metrics["achieved_rps"], ">="),
    ]
    for name, value, op in checks:
        if name not in check.thresholds:
            continue
        limit = float(check.thresholds[name])
        passed = value <= limit if op == "<=" else value >= limit
        assertions.append({"name": name, "passed": passed,
                           "message": f"{name}={value} {op} threshold {limit}"})
    if not assertions:
        assertions.append({"name": "load_completed", "passed": errors == 0,
                           "message": f"{total} requests, {errors} errors, "
                                      f"p95={metrics['p95_ms']}ms (no thresholds declared)"})
    return finalize_result(check, kind="load", assertions=assertions,
                           duration=duration, evidence={"load": metrics})
