"""Async verification: trigger -> deterministic poll -> assert (M5c step 5).

ASTA talks only to its own Redis/Kafka sidecars (internal network) and the
approved app target. Timeout is a failed assertion with polling evidence;
infrastructure errors surface the first error diagnosably (M5b lesson).
Cron/scheduled work is verified the same way: outcome within a window.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from asta.protocols.models import (
    ALLOWED_BROKER_HOSTS,
    AsyncCheckSpec,
    assertion_result,
    evaluate_value_assertions,
    finalize_check_result,
)


def _payload_text(payload: Any) -> str:
    if payload is None:
        return ""
    return payload if isinstance(payload, str) else json.dumps(payload)


def _parse_maybe_json(text: Any) -> Any:
    if isinstance(text, (dict, list)):
        return text
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    if isinstance(text, str):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


def _matches(observed: Any, outcome: Any) -> tuple[bool, list[dict[str, Any]]]:
    assertions: list[dict[str, Any]] = []
    parsed = _parse_maybe_json(observed)
    if outcome.equals is not None:
        ok = parsed == outcome.equals or str(observed) == str(outcome.equals)
        assertions.append(assertion_result(
            "outcome_equals", ok, expected=outcome.equals, actual=observed))
        return ok, assertions
    if outcome.contains is not None:
        text = observed if isinstance(observed, str) else json.dumps(observed, default=str)
        ok = outcome.contains in text
        assertions.append(assertion_result(
            "outcome_contains", ok, expected=outcome.contains, actual=observed))
        return ok, assertions
    if outcome.assertions:
        results = evaluate_value_assertions(parsed, outcome.assertions, prefix="outcome.")
        return all(r["passed"] for r in results), results
    # Existence-only outcome.
    ok = observed is not None and observed != "" and observed != []
    assertions.append(assertion_result(
        "outcome_exists", ok, expected="present", actual=observed))
    return ok, assertions


def _redis_client(ctx: Any, clients: dict[str, Any]) -> Any:
    if clients.get("redis") is not None:
        return clients["redis"]
    url = ctx.env.get("REDIS_URL") or "redis://redis:6379/0"
    host = urlsplit(url).hostname or ""
    if host.lower() not in ALLOWED_BROKER_HOSTS:
        raise ValueError(
            f"external Redis host {host!r} rejected; async checks use the "
            "ASTA redis sidecar only"
        )
    try:
        import redis
    except ImportError as exc:
        raise RuntimeError(
            "redis client is not installed in the worker image; rebuild it: "
            "docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."
        ) from exc
    return redis.Redis.from_url(
        url, decode_responses=True, socket_connect_timeout=5, socket_timeout=5
    )


def _kafka_bootstrap(ctx: Any) -> str:
    bootstrap = ctx.env.get("KAFKA_BOOTSTRAP_SERVERS") or "kafka:9092"
    for part in bootstrap.split(","):
        host = part.strip().rsplit(":", 1)[0]
        if host.lower() not in ALLOWED_BROKER_HOSTS:
            raise ValueError(
                f"external Kafka broker {host!r} rejected; async checks use "
                "the ASTA kafka sidecar only"
            )
    return bootstrap


def _kafka_producer(ctx: Any, clients: dict[str, Any]) -> Any:
    if clients.get("kafka_producer") is not None:
        return clients["kafka_producer"]
    try:
        from kafka import KafkaProducer
    except ImportError as exc:
        raise RuntimeError(
            "kafka-python is not installed in the worker image; rebuild it: "
            "docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."
        ) from exc
    return KafkaProducer(
        bootstrap_servers=_kafka_bootstrap(ctx),
        value_serializer=lambda v: v if isinstance(v, bytes) else str(v).encode(),
        request_timeout_ms=10000,
    )


def _kafka_consumer(ctx: Any, clients: dict[str, Any], topic: str) -> Any:
    factory = clients.get("kafka_consumer_factory")
    group = f"asta-{uuid.uuid4().hex[:12]}"
    if factory is not None:
        return factory(topic, group)
    try:
        from kafka import KafkaConsumer
    except ImportError as exc:
        raise RuntimeError(
            "kafka-python is not installed in the worker image; rebuild it: "
            "docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."
        ) from exc
    return KafkaConsumer(
        topic,
        bootstrap_servers=_kafka_bootstrap(ctx),
        group_id=group,
        auto_offset_reset="latest",
        enable_auto_commit=False,
        consumer_timeout_ms=1000,
    )


def _trigger(ctx: Any, check: AsyncCheckSpec, clients: dict[str, Any]) -> dict[str, Any]:
    trigger = check.trigger
    evidence: dict[str, Any] = {"trigger_kind": trigger.kind}
    if trigger.kind == "none":
        evidence["trigger"] = "none (scheduled/cron outcome window)"
        return evidence
    if trigger.kind == "http":
        from asta.worker.protocol_worker import resolve_target_url

        url = resolve_target_url(ctx.base_url, trigger.target or "/")
        ctx.check_target_allowed(url)
        body = None
        headers = dict(ctx.auth_headers())
        if trigger.body is not None:
            body = _payload_text(trigger.body).encode()
            headers["Content-Type"] = "application/json"
        response = ctx.request(
            url, trigger.method, headers, body,
            timeout=min(check.timeout_seconds, 30.0),
        )
        evidence["trigger_status"] = response.status_code
        evidence["trigger_response"] = response.content.decode(
            "utf-8", errors="replace")[:512]
        expected = trigger.expect_status
        if expected is not None and response.status_code != expected:
            raise ValueError(
                f"trigger HTTP {response.status_code} != expected {expected}: "
                f"{evidence['trigger_response']}"
            )
        if expected is None and not (200 <= response.status_code < 300):
            raise ValueError(
                f"trigger HTTP {response.status_code}: {evidence['trigger_response']}"
            )
        return evidence
    if trigger.kind in {"redis_stream", "redis_list"}:
        client = _redis_client(ctx, clients)
        payload = _payload_text(trigger.payload)
        if trigger.kind == "redis_stream":
            entry_id = client.xadd(trigger.stream, {"payload": payload})
            evidence["trigger_entry_id"] = str(entry_id)
        else:
            evidence["trigger_list_length"] = client.rpush(trigger.list_key, payload)
        return evidence
    if trigger.kind == "kafka":
        producer = _kafka_producer(ctx, clients)
        future = producer.send(trigger.topic, _payload_text(trigger.payload))
        if hasattr(future, "get"):
            future.get(timeout=min(check.timeout_seconds, 30.0))
        producer.flush(timeout=min(check.timeout_seconds, 30.0))
        evidence["trigger_topic"] = trigger.topic
        return evidence
    raise ValueError(f"unsupported trigger kind: {trigger.kind}")


def _observe(
    ctx: Any, check: AsyncCheckSpec, clients: dict[str, Any],
    kafka_consumer: Any,
) -> tuple[Any, dict[str, Any]]:
    outcome = check.outcome
    if outcome.kind == "redis_key":
        client = _redis_client(ctx, clients)
        return client.get(outcome.key), {}
    if outcome.kind in {"redis_stream", "dlq_redis_stream"}:
        client = _redis_client(ctx, clients)
        entries = client.xrange(outcome.stream, "-", "+", count=50) or []
        values = []
        for entry in entries:
            fields = entry[1] if isinstance(entry, (list, tuple)) and len(entry) > 1 else entry
            if isinstance(fields, dict):
                values.append(fields.get("payload", fields))
            else:
                values.append(fields)
        return values, {"stream_entries": len(values)}
    if outcome.kind in {"kafka_topic", "dlq_kafka_topic"}:
        if kafka_consumer is None:
            raise ValueError("kafka consumer was not created before trigger")
        records = kafka_consumer.poll(timeout_ms=200)
        values: list[Any] = []
        if isinstance(records, dict):
            for batch in records.values():
                for record in batch:
                    values.append(getattr(record, "value", record))
        elif records:
            values.extend(getattr(r, "value", r) for r in records)
        return [
            v.decode("utf-8", errors="replace") if isinstance(v, bytes) else v
            for v in values
        ], {"kafka_messages": len(values)}
    if outcome.kind == "http":
        from asta.worker.protocol_worker import resolve_target_url

        url = resolve_target_url(ctx.base_url, outcome.target or "/")
        ctx.check_target_allowed(url)
        response = ctx.request(
            url, "GET", ctx.auth_headers(), None,
            timeout=min(check.timeout_seconds, 10.0),
        )
        text = response.content.decode("utf-8", errors="replace")
        return _parse_maybe_json(text), {"status_code": response.status_code,
                                         "response_excerpt": text[:512]}
    raise ValueError(f"unsupported outcome kind: {outcome.kind}")


def _outcome_matched(observed: Any, check: AsyncCheckSpec,
                     meta: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    outcome = check.outcome
    if outcome.kind in {"redis_stream", "dlq_redis_stream",
                        "kafka_topic", "dlq_kafka_topic"}:
        values = observed if isinstance(observed, list) else []
        for value in values:
            ok, assertions = _matches(value, outcome)
            if ok:
                return True, assertions
        # Report assertions against the last observed value for diagnosis.
        if values:
            _ok, assertions = _matches(values[-1], outcome)
            return False, assertions
        return False, [assertion_result(
            "outcome_exists", False,
            expected=f"message in {outcome.stream or outcome.topic}",
            actual="(none observed)",
        )]
    if outcome.kind == "http" and outcome.expect_status is not None:
        if meta.get("status_code") != outcome.expect_status:
            return False, [assertion_result(
                "outcome_http_status", False,
                expected=outcome.expect_status, actual=meta.get("status_code"),
            )]
    return _matches(observed, outcome)


def run_async_check(ctx: Any, check: AsyncCheckSpec, *, clients: Any = None) -> dict:
    clients = dict(clients or {})
    sleep_fn = clients.get("sleep") or time.sleep
    started = time.monotonic()
    deadline = started + check.timeout_seconds
    evidence: dict[str, Any] = {"outcome_kind": check.outcome.kind}
    polling: dict[str, Any] = {
        "attempts": 0, "elapsed_seconds": 0.0,
        "timeout_seconds": check.timeout_seconds,
        "poll_interval_ms": check.poll_interval_ms,
        "last_observed": None, "last_error": None,
    }
    kafka_consumer = None
    try:
        # Kafka consumer (latest offset, unique group) must exist BEFORE
        # the trigger so the outcome message cannot be missed.
        if check.outcome.kind in {"kafka_topic", "dlq_kafka_topic"}:
            kafka_consumer = _kafka_consumer(ctx, clients, check.outcome.topic or "")
            # Prime assignment so 'latest' is established pre-trigger.
            try:
                kafka_consumer.poll(timeout_ms=100)
            except Exception:
                pass
        evidence.update(_trigger(ctx, check, clients))
        assertions: list[dict[str, Any]] = []
        while True:
            polling["attempts"] += 1
            try:
                observed, meta = _observe(ctx, check, clients, kafka_consumer)
            except Exception as exc:
                if check.outcome.kind == "http":
                    # App may still be starting/working: keep polling,
                    # keep the error as evidence.
                    polling["last_error"] = f"{type(exc).__name__}: {exc}"
                    observed, meta = None, {}
                else:
                    raise
            else:
                polling["last_observed"] = (
                    observed if not isinstance(observed, (dict, list))
                    else json.dumps(observed, default=str)[:1024]
                )
                if meta:
                    evidence.update(meta)
                matched, assertions = _outcome_matched(observed, check, meta)
                if matched:
                    polling["elapsed_seconds"] = round(time.monotonic() - started, 3)
                    if check.outcome.is_dlq:
                        assertions = [
                            {**a, "name": f"dlq:{a['name']}"} for a in assertions
                        ]
                    return finalize_check_result(
                        check, kind="async", assertions=assertions,
                        evidence=evidence,
                        duration_seconds=time.monotonic() - started,
                        extra={"polling": polling},
                    )
            polling["elapsed_seconds"] = round(time.monotonic() - started, 3)
            if time.monotonic() >= deadline:
                break
            sleep_fn(min(check.poll_interval_ms / 1000.0,
                         max(0.0, deadline - time.monotonic())))
        # Timeout: failed assertion with polling evidence, never inconclusive.
        timeout_assertion = assertion_result(
            "outcome_within_timeout", False,
            expected=f"outcome within {check.timeout_seconds}s",
            actual=(
                f"not observed after {polling['attempts']} attempts / "
                f"{polling['elapsed_seconds']}s; last observed: "
                f"{polling['last_observed']!r}"
                + (f"; last error: {polling['last_error']}"
                   if polling["last_error"] else "")
            ),
            message=(
                f"async outcome not observed within {check.timeout_seconds}s "
                f"({polling['attempts']} polling attempts)"
            ),
        )
        return finalize_check_result(
            check, kind="async", assertions=[timeout_assertion],
            evidence=evidence, duration_seconds=time.monotonic() - started,
            extra={"polling": polling},
        )
    except Exception as exc:
        polling["elapsed_seconds"] = round(time.monotonic() - started, 3)
        return finalize_check_result(
            check, kind="async", assertions=[], evidence=evidence,
            duration_seconds=time.monotonic() - started,
            first_error=f"{type(exc).__name__}: {exc}",
            extra={"polling": polling},
        )
    finally:
        if kafka_consumer is not None:
            try:
                kafka_consumer.close()
            except Exception:
                pass
