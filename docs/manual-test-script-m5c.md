# M5c manual test script — protocol + async testing (Windows/PowerShell)

Continues from the verified M5b state: scratch copy at
`D:\Alabhya\ASTA-manual-test\polycalc-copy`. The original
`D:\Alabhya\ASTA\polycalc` is never touched — every fixture/spec file
below is created **only in the copy**.

**One command at a time.** Run each block, check the expected result,
then move on. All comma lists are quoted (PowerShell splits unquoted
commas). Everything is deterministic/offline (`--no-ai` where the flag
exists). Docker Desktop must be running. Protocol/async workers are
fixed ASTA code in Docker; the app runs as a sidecar on an internal
network; ASTA talks only to its own Redis sidecar. If a plan/run name
below already exists, add a suffix (e.g. `m5c-plan-2`) consistently.

**Honest status:** gRPC is **not live-verified** (fake-tested only) and
Kafka is fake-tested + optional manual — both are optional sections at
the end. This script live-verifies GraphQL, WebSocket, SOAP and
Redis async.

## 0. Get the M5c branch, rebuild worker image + web bundle

```powershell
cd D:\Alabhya\ASTA
```

```powershell
git fetch origin feat/m5c-protocols-async
```

```powershell
git checkout feat/m5c-protocols-async
```

```powershell
git pull
```

```powershell
git log --oneline -1
```

Expected: the M5c head commit (step 9 docs or later), version 2.4.0.

```powershell
uv sync --extra dev --extra api
```

Rebuild the worker image — it now carries pinned `websockets`,
`redis`, `kafka-python` and `grpcio`; a stale image fails with a
diagnosable "rebuild it" error, never a silent pass:

```powershell
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
```

Pre-pull the Redis sidecar image — ASTA never pulls images at run
time, and the async checks need its own Redis sidecar:

```powershell
docker pull redis:7-alpine
```

Rebuild the web bundle (stale `dist` is a known trap — the Protocol &
Async panel will not appear otherwise):

```powershell
cd D:\Alabhya\ASTA\apps\web
```

```powershell
npm install
```

```powershell
npm run build
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
function asta { D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli @args }
```

Stay in `D:\Alabhya\ASTA-manual-test` for every `asta` command — ASTA
state (`.asta\`, `reports\`) lives in the current directory.

```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```

Expected: empty (clean copy) or only the known M5b fixture state. If
unexpected files appear, stop and look before continuing. A leftover
M5b `backend/tests/integration/test_mock_health.py` is fine: plans
without `--requires-mocks` automatically exclude mock-dependent tests
(they read `ASTA_MOCK_<SERVICE>_URL`, injected only in mock mode) —
the plan command shows them under `--ignore=`. Removing the file is
also fine.

## 1. Add the M5c fixture to the PolyCalc copy only

One new file extends the existing FastAPI app with `/graphql`,
`/ws/echo`, `/ws/private`, `/soap`, `/soap/wsdl`, `/jobs` and
`/jobs/poison` (Redis-backed). Paste this whole block once — it is a
single PowerShell command:

```powershell
@'
import os
import threading
import time

from fastapi import Request, WebSocket
from fastapi.responses import PlainTextResponse, Response

from backend.app import app


def _redis():
    import redis

    return redis.Redis.from_url(
        os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        socket_timeout=5, decode_responses=True)


@app.post("/graphql")
async def graphql(request: Request):
    body = await request.json()
    query = str(body.get("query") or "")
    if "__schema" in query:
        return {"data": {"__schema": {
            "queryType": {"name": "Query"}, "mutationType": None,
            "types": [{"kind": "OBJECT", "name": "Query", "fields": [
                {"name": "hello",
                 "type": {"kind": "SCALAR", "name": "String",
                          "ofType": None}}]}]}}}
    if "hello" in query:
        return {"data": {"hello": "world"}}
    return {"data": None,
            "errors": [{"message": "unknown field"}]}


@app.websocket("/ws/echo")
async def ws_echo(websocket: WebSocket):
    await websocket.accept()
    message = await websocket.receive_text()
    await websocket.send_text("pong:" + message)
    await websocket.close(code=1000)


@app.websocket("/ws/private")
async def ws_private(websocket: WebSocket):
    if not websocket.headers.get("authorization"):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await websocket.send_text("secret")
    await websocket.close(code=1000)


WSDL = """<?xml version="1.0"?>
<definitions xmlns="http://schemas.xmlsoap.org/wsdl/"
             xmlns:tns="urn:calc" targetNamespace="urn:calc">
  <portType name="CalcPort">
    <operation name="Add"/>
  </portType>
</definitions>
"""


@app.get("/soap/wsdl")
async def soap_wsdl():
    return PlainTextResponse(WSDL, media_type="text/xml")


@app.post("/soap")
async def soap(request: Request):
    text = (await request.body()).decode("utf-8", "replace")
    import re

    a = float(re.search(r"<a>([\d.]+)</a>", text).group(1))
    b = float(re.search(r"<b>([\d.]+)</b>", text).group(1))
    result = a + b
    shown = str(int(result)) if result == int(result) else str(result)
    body = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f"<soap:Body><AddResponse><result>{shown}</result></AddResponse>"
        "</soap:Body></soap:Envelope>")
    return Response(body, media_type="text/xml")


@app.post("/jobs")
async def jobs(request: Request):
    body = await request.json()
    total = body.get("a", 0) + body.get("b", 0)

    def work():
        time.sleep(1)
        _redis().set("job:result", str(total))

    threading.Thread(target=work, daemon=True).start()
    return {"accepted": True}


@app.post("/jobs/poison")
async def jobs_poison():
    _redis().xadd("dlq:jobs", {"payload": "poison-message"})
    return {"accepted": True}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\m5c_fixture.py
```

Expected: no output. The original `polycalc` has no such file.

## 2. Write the approved spec files (in the copy)

```powershell
New-Item -ItemType Directory -Force D:\Alabhya\ASTA-manual-test\polycalc-copy\specs
```

```powershell
@'
{"checks": [
  {"id": "gql-hello", "name": "GraphQL hello", "protocol": "graphql",
   "target": "/graphql", "query": "{ hello }",
   "assertions": [{"path": "data.hello", "equals": "world"}]},
  {"id": "gql-schema", "name": "GraphQL schema", "protocol": "graphql",
   "target": "/graphql", "introspection": true},
  {"id": "ws-echo", "name": "WebSocket echo", "protocol": "websocket",
   "target": "/ws/echo", "messages": ["ping"],
   "expect_message_contains": ["pong:ping"],
   "expect_close_code": 1000},
  {"id": "ws-auth", "name": "WebSocket auth rejection",
   "protocol": "websocket", "target": "/ws/private",
   "expect_auth_rejection": true},
  {"id": "soap-add", "name": "SOAP add", "protocol": "soap",
   "target": "/soap", "wsdl_target": "/soap/wsdl",
   "expect_operations": ["Add"],
   "envelope": "<soap:Envelope xmlns:soap=\"http://schemas.xmlsoap.org/soap/envelope/\"><soap:Body><Add><a>2</a><b>3</b></Add></soap:Body></soap:Envelope>",
   "xml_assertions": [{"path": "Envelope.Body.AddResponse.result",
                       "equals": "5"}]}
]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\protocol.json
```

```powershell
@'
{"checks": [
  {"id": "job-done", "name": "Job completes",
   "trigger": {"kind": "http", "target": "/jobs", "method": "POST",
               "body": {"a": 2, "b": 3}},
   "outcome": {"kind": "redis_key", "key": "job:result",
               "equals": "5"},
   "timeout_seconds": 30, "poll_interval_ms": 500},
  {"id": "poison-dlq", "name": "Poison message lands in DLQ",
   "trigger": {"kind": "http", "target": "/jobs/poison",
               "method": "POST"},
   "outcome": {"kind": "dlq_redis_stream", "stream": "dlq:jobs",
               "contains": "poison"},
   "timeout_seconds": 30, "poll_interval_ms": 500}
]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\async.json
```

Expected: no output from either. These expected values are yours
(user-confirmed by writing the spec) — that is what makes them
authoritative.

## 3. Discovery evidence + proposed cases

```powershell
asta understand D:\Alabhya\ASTA-manual-test\polycalc-copy --no-ai
```

Expected: protocol/async evidence lines (GraphQL route, WebSocket
routes, Redis usage) with file:line citations, and a suggested
`asta cases ... --techniques protocol` command. Target code was
indexed, never executed.

```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --techniques "protocol,async"
```

Expected: proposed protocol/async cases with **inferred** expected
results flagged. They cannot pass or fail until you confirm the
expected values — the spec files in step 2 are the confirmed oracle
for execution.

## 4. Plan with app sidecar + Redis sidecar, approve, run

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --sidecar --start-cmd "uvicorn backend.m5c_fixture:app --host 0.0.0.0 --port 8000" --health-url /health --sidecar-port 8000 --service-sidecar redis --protocol-check specs/protocol.json --async-check specs/async.json --no-ai --name m5c-plan
```

Expected: included checks contain `graphql_api`, `websocket_api`,
`soap_api` and `async_worker` (gRPC excluded — no gRPC spec checks).
Spec hashes/targets/caps are bound into the plan hash.

Trap check — external target in sidecar mode must be rejected:

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types api --sidecar --start-cmd "uvicorn backend.m5c_fixture:app --host 0.0.0.0 --port 8000" --target-url https://example.com --protocol-check specs/protocol.json --no-ai --name m5c-trap-plan
```

Expected: plan creation fails with an external/production-target
rejection. If it succeeds, stop — that is a bug to report.

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5c-plan --confirm-all
```

Expected: approval recorded against that plan revision/hash. Editing
a spec file afterwards means a new plan + new approval.

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5c-plan --name m5c-run
```

Expected: summary lines like
`Protocols: graphql 2/2, websocket 2/2, soap 1/1` and
`Async: 2/2 outcomes verified (max wait …s)`, checks passed, source
unchanged, cleanup verified. The async job takes ~1 s, so polling
attempts > 1 is normal.

## 5. Report + Web UI panel

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id m5c-run --no-ai
```

Expected: the same Protocols/Async summary lines, and generated
reports containing a **Protocol & Async** section (assertions, polling
attempts/elapsed, DLQ evidence).

Then start the API/UI the usual way, hard-refresh the browser
(Ctrl+F5 — stale bundle trap), open the run, and check the
**Protocol & Async** panel shows the same checks. In the Plans page,
the protocol/async spec-file fields should be visible.

## 6. Break one expectation → defect → fix → retest

Edit the copy's spec (wrong expected value on purpose):

```powershell
(Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\protocol.json -Raw) -replace '"world"', '"mars"' | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\protocol.json
```

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --sidecar --start-cmd "uvicorn backend.m5c_fixture:app --host 0.0.0.0 --port 8000" --health-url /health --sidecar-port 8000 --service-sidecar redis --protocol-check specs/protocol.json --async-check specs/async.json --no-ai --name m5c-broken-plan
```

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5c-broken-plan --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5c-broken-plan --name m5c-broken-run
```

Expected: `Protocols: graphql 1/2, …` and the GraphQL check failed
with expected `mars` vs actual `world` — a real failure, not
inconclusive (you confirmed the expectation).

Note: defects are case-linked. To see a `DEF-###`, the spec check
needs a `case_id` matching an approved case from step 3 — add
`"case_id": "TC-XXX"` (your protocol case id) to the `gql-hello`
check, re-plan/re-approve/re-run, then:

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --list
```

Expected: one open defect for that case (deduped on re-sync, never
auto-closed).

Fix the expectation back, re-plan, re-approve, then retest:

```powershell
(Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\protocol.json -Raw) -replace '"mars"', '"world"' | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\protocol.json
```

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --sidecar --start-cmd "uvicorn backend.m5c_fixture:app --host 0.0.0.0 --port 8000" --health-url /health --sidecar-port 8000 --service-sidecar redis --protocol-check specs/protocol.json --async-check specs/async.json --no-ai --name m5c-fixed-plan
```

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5c-fixed-plan --confirm-all
```

```powershell
asta retest D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id m5c-broken-run
```

Expected: only the failed protocol case re-runs, now passes, and the
defect moves to `retest_passed` (closing it stays your action:
`asta defects ... --close DEF-###`).

## 7. Timeout evidence trap

Change `job-done`'s expected value to `"99"` in `specs\async.json`
(same `-replace` pattern), re-plan/approve/run with fresh names.
Expected: the async check **fails** after the approved timeout with
polling evidence (attempts, elapsed, last observed `"5"`) — never a
silent pass or endless retry. Restore `"5"` afterwards.

## 8. Optional: Kafka (fake-tested) and gRPC (not live-verified)

Kafka: add `--service-sidecar kafka` and an async check with a
`kafka` trigger / `kafka_topic` or `dlq_kafka_topic` outcome against
your own fixture. This path is fake-tested in CI; treat any failure
as a finding to report, with the first error line.

gRPC: **not live-verified.** If you have a gRPC server with reflection
enabled, a listing check (`"protocol": "grpc"`,
`"expect_services": [...]`) plus a unary check
(`grpc_service`/`grpc_method`/`request`/`expect_grpc_status`) can be
added to `specs\protocol.json`. Reflection disabled must report
**unsupported with reason**, never a pass. Report the exact outcome
either way.

## 9. Cleanup checks

```powershell
docker ps -a --filter "label=asta.managed=true"
```

Expected: no leftover ASTA containers.

```powershell
docker network ls --filter "label=asta.managed=true"
```

Expected: no leftover ASTA networks.

```powershell
git -C D:\Alabhya\ASTA status --short -- polycalc
```

Expected: empty — the original `polycalc/` is untouched. The copy's
fixture/spec files (`backend\m5c_fixture.py`, `specs\`) are
fixture-only changes in the copy.
