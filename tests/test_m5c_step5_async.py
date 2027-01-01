"""M5c step 5: async trigger/poll/assert with fake Redis/Kafka clients."""

from __future__ import annotations

import json
from pathlib import Path

from asta.adapters.httpx_adapter import CheckedResponse
from asta.protocols.async_execution import run_async_check
from asta.protocols.models import AsyncCheckSpec
from asta.worker.protocol_worker import WorkerContext


def _ctx(request_fn=None, env=None):
    spec = {
        "adapter_id": "async_adapter",
        "target_url": "http://sidecar:8000/",
        "network_policy": {"enabled": True,
                           "allowed_targets": ["http://sidecar:8000"],
                           "allow_private_targets": True},
        "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
    }
    return WorkerContext(spec, None, request_fn=request_fn, env=env or {})


class FakeRedis:
    def __init__(self):
        self.kv = {}
        self.streams = {}
        self.lists = {}
        self.get_calls = 0
        self.ready_after = 0

    def get(self, key):
        self.get_calls += 1
        if self.get_calls <= self.ready_after:
            return None
        return self.kv.get(key)

    def xadd(self, stream, fields):
        self.streams.setdefault(stream, []).append(
            (f"{len(self.streams[stream])}-0", fields))
        return self.streams[stream][-1][0]

    def xrange(self, stream, start, end, count=None):
        return list(self.streams.get(stream, []))[:count]

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)
        # Simulate the app worker: outcome key appears after enqueue.
        self.kv["job:1"] = json.dumps({"status": "done"})
        return len(self.lists[key])


def _async(**kw):
    base = {
        "id": "a1", "name": "job done", "timeout_seconds": 2,
        "poll_interval_ms": 100,
        "trigger": {"kind": "http", "target": "/jobs", "method": "POST",
                    "body": {"job": 1}, "expect_status": 202},
        "outcome": {"kind": "redis_key", "key": "job:1",
                    "assertions": [{"path": "status", "equals": "done"}]},
    }
    return AsyncCheckSpec.model_validate({**base, **kw})


def test_http_trigger_redis_outcome_polling() -> None:
    fake = FakeRedis()
    fake.kv["job:1"] = json.dumps({"status": "done"})
    fake.ready_after = 2  # outcome appears on 3rd poll

    def request(url, method, headers, body, timeout):
        assert url == "http://sidecar:8000/jobs"
        return CheckedResponse(202, {}, b'{"queued": true}', 0.01)

    result = run_async_check(_ctx(request), _async(),
                             clients={"redis": fake, "sleep": lambda s: None})
    assert result["status"] == "passed", result
    assert result["polling"]["attempts"] == 3
    assert result["evidence"]["trigger_status"] == 202


def test_redis_trigger_and_dlq_assertion() -> None:
    fake = FakeRedis()
    check = _async(
        trigger={"kind": "redis_list", "list_key": "jobs", "payload": {"job": 1}},
    )
    result = run_async_check(_ctx(), check,
                             clients={"redis": fake, "sleep": lambda s: None})
    assert result["status"] == "passed", result

    fake.streams["jobs:dlq"] = [
        ("0-0", {"payload": json.dumps({"error": "poison", "job": 9})})]
    dlq = _async(
        trigger={"kind": "redis_stream", "stream": "jobs:in",
                 "payload": {"job": 9, "poison": True}},
        outcome={"kind": "dlq_redis_stream", "stream": "jobs:dlq",
                 "assertions": [{"path": "error", "equals": "poison"}]},
    )
    result = run_async_check(_ctx(), dlq,
                             clients={"redis": fake, "sleep": lambda s: None})
    assert result["status"] == "passed", result
    assert result["assertions"][0]["name"].startswith("dlq:")


def test_timeout_failed_with_polling_evidence() -> None:
    fake = FakeRedis()
    check = _async(timeout_seconds=0.3)
    result = run_async_check(
        _ctx(lambda *a: CheckedResponse(202, {}, b"{}", 0.01)), check,
        clients={"redis": fake})
    assert result["status"] == "failed"
    assert result["polling"]["attempts"] >= 2
    assert "not observed" in result["assertions"][0]["actual"]


def test_infra_error_diagnosable_first_error() -> None:
    class DownRedis(FakeRedis):
        def get(self, key):
            raise ConnectionError("redis sidecar unreachable")

    result = run_async_check(
        _ctx(lambda *a: CheckedResponse(202, {}, b"{}", 0.01)), _async(),
        clients={"redis": DownRedis(), "sleep": lambda s: None})
    assert result["status"] == "error"
    assert "redis sidecar unreachable" in result["first_error"]


class FakeProducer:
    def __init__(self, bus):
        self.bus = bus

    def send(self, topic, value):
        self.bus.setdefault(topic, []).append(value)
        # Simulate app: reply on outcome topic.
        self.bus.setdefault("jobs:out", []).append(
            json.dumps({"status": "done"}))

        class Future:
            def get(self, timeout=None):
                return None

        return Future()

    def flush(self, timeout=None):
        pass


class FakeConsumer:
    def __init__(self, bus, topic):
        self.bus = bus
        self.topic = topic
        self.seen = 0
        self.closed = False

    def poll(self, timeout_ms=0):
        values = self.bus.get(self.topic, [])[self.seen:]
        self.seen += len(values)

        class Record:
            def __init__(self, value):
                self.value = value

        return {"tp": [Record(v) for v in values]} if values else {}

    def close(self):
        self.closed = True


def test_kafka_trigger_outcome() -> None:
    bus: dict = {}
    check = _async(
        trigger={"kind": "kafka", "topic": "jobs:in", "payload": {"job": 1}},
        outcome={"kind": "kafka_topic", "topic": "jobs:out",
                 "assertions": [{"path": "status", "equals": "done"}]},
    )
    result = run_async_check(_ctx(), check, clients={
        "kafka_producer": FakeProducer(bus),
        "kafka_consumer_factory": lambda topic, group: FakeConsumer(bus, topic),
        "sleep": lambda s: None,
    })
    assert result["status"] == "passed", result


def test_external_broker_rejected_and_pins() -> None:
    check = _async()
    result = run_async_check(
        _ctx(lambda *a: CheckedResponse(202, {}, b"{}", 0.01),
             env={"REDIS_URL": "redis://broker.example.com:6379/0"}),
        check, clients={"sleep": lambda s: None})
    assert result["status"] == "error"
    assert "external Redis" in result["first_error"]
    dockerfile = Path("asta/worker/Dockerfile").read_text()
    assert "redis==5.2.1" in dockerfile
    assert "kafka-python==2.0.2" in dockerfile
