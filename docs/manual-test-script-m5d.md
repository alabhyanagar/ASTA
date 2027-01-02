# M5d manual test script — DB/AuthZ/load/DAST/IaC (Windows/PowerShell)

Continues from verified M5c state: scratch copy
`D:\Alabhya\ASTA-manual-test\polycalc-copy`. Original
`D:\Alabhya\ASTA\polycalc` is never touched; fixtures/specs only in copy.
**One command at a time.** Quoted comma lists. Deterministic/offline
(`--no-ai`). Docker Desktop running. Sandbox-sidecar targets only;
load/DAST-active are high-risk gated. ZAP active is **not live-verified**
(optional section 7); this script live-verifies DB, AuthZ, load,
DAST passive and IaC.

**BOM-safe:** PowerShell 5.1 `Set-Content -Encoding utf8` writes a UTF-8
BOM — ASTA spec/config readers decode `utf-8-sig`, so the files below work
as written; do not strip BOMs by hand.

## 0. Branch, pre-pull images, rebuild worker + web, clean leftovers

```powershell
cd D:\Alabhya\ASTA
```
```powershell
git fetch origin feat/m5d-db-authz-load-dast-iac
```
```powershell
git checkout feat/m5d-db-authz-load-dast-iac
```
```powershell
git pull
```
```powershell
git log --oneline -1
```
Expected: M5d head, version 2.5.0.
```powershell
uv sync --extra dev --extra api
```
```powershell
docker pull postgres:16-alpine
```
```powershell
docker system df
```
Check reclaimable space before building (disk-full history).
```powershell
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
```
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
```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```
Expected: M5c fixture/specs may show (`backend/m5c_fixture.py`, `specs/`).
Remove leftover mock test if present (planner also auto-excludes it):
```powershell
Remove-Item -ErrorAction SilentlyContinue D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\tests\integration\test_mock_health.py
```

## 1. Fixture in copy only (intentional IDOR + secure headers + migration)

If you already ran section 6 (fix applied) before a successful section 5
run, rewrite `m5d_fixture.py` and `Dockerfile.m5d` from this section first
(intentional IDOR + insecure `python:latest`) — otherwise the first run
finds nothing and proves nothing.

```powershell
@'
import os
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

app = FastAPI()

@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'"
    return response

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/records/1")
def record(x_persona: str = Header(default="anon")):
    if x_persona == "anon":
        raise HTTPException(status_code=401, detail="login required")
    # INTENTIONAL IDOR for this test: user_b can read user_a's record.
    return {"id": 1, "owner": "user_a", "secret": "record-data"}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\m5d_fixture.py
```
```powershell
@'
import os, sys
import psycopg

conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
with conn.cursor() as cur:
    if sys.argv[1] == "up":
        cur.execute("CREATE TABLE IF NOT EXISTS users "
                    "(id int PRIMARY KEY, email text UNIQUE NOT NULL)")
        cur.execute("INSERT INTO users VALUES (1, 'a@example.com') "
                    "ON CONFLICT (id) DO NOTHING")
    else:
        cur.execute("DROP TABLE IF EXISTS users")
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\m5d_migrate.py
```
```powershell
@'
FROM python:latest
RUN echo insecure-fixture
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\Dockerfile.m5d
```

## 2. Spec files in copy (your confirmed oracle)

```powershell
New-Item -ItemType Directory -Force D:\Alabhya\ASTA-manual-test\polycalc-copy\specs
```
```powershell
@'
{"checks": [{"id": "db-cycle", "name": "Migration cycle", "kind": "db",
  "engine": "postgres",
  "up_command": ["python", "backend/m5d_migrate.py", "up"],
  "down_command": ["python", "backend/m5d_migrate.py", "down"],
  "expect_tables": ["users"],
  "constraint_probes": [{"kind": "unique", "name": "dup-email",
    "sql": "INSERT INTO users VALUES (2, 'a@example.com')"}],
  "seed_personas": [{"persona": "admin",
    "sql": "INSERT INTO users VALUES (3, 'admin@example.com') ON CONFLICT (id) DO NOTHING",
    "table": "users", "expect_rows": 2}]}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\db.json
```
```powershell
@'
{"checks": [{"id": "authz-matrix", "name": "Record access matrix", "kind": "authz",
  "personas": [{"name": "anon"},
               {"name": "user_a", "headers": {"X-Persona": "user_a"}},
               {"name": "user_b", "headers": {"X-Persona": "user_b"}}],
  "resources": [{"target": "/records/1", "method": "GET",
                 "expect": {"anon": "deny", "user_a": "allow", "user_b": "deny"}}]}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\authz.json
```
```powershell
@'
{"checks": [{"id": "load-health", "name": "Bounded load /health", "kind": "load",
  "target": "/health", "users": 5, "rps": 20, "duration_seconds": 5,
  "thresholds": {"p95_ms": 2000, "error_rate_pct": 0}}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\load.json
```
```powershell
@'
{"checks": [{"id": "dast-passive", "name": "Passive DAST", "kind": "dast",
  "target": "/health", "paths": ["/health"]}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\dast.json
```
```powershell
@'
{"checks": [{"id": "iac-fixture", "name": "IaC fixture", "kind": "iac",
  "paths": ["Dockerfile.m5d"], "max_findings": 0}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\iac.json
```

## 3. Discovery + cases

```powershell
asta understand D:\Alabhya\ASTA-manual-test\polycalc-copy --no-ai
```
Expected: db/authz/iac evidence lines with citations.
```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration,security" --techniques "authz,iac"
```
Expected: proposed cases, expected **inferred** flagged.

## 4. Traps (must be rejected)

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --target-url https://example.com --load-check specs/load.json --no-ai --name m5d-trap-plan
```
Expected: rejection — sandbox-only / external target. If it succeeds, stop: bug.
Over-cap load: edit a copy of load spec with `"users": 500` — plan must reject.

## 5. Plan, approve, run (expect IDOR + IaC findings, DB/load/DAST pass)

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --risk-approval high --sidecar --start-cmd "uvicorn backend.m5d_fixture:app --host 0.0.0.0 --port 8000" --health-url /health --sidecar-port 8000 --service-sidecar postgres --db-check specs/db.json --authz-check specs/authz.json --load-check specs/load.json --dast-check specs/dast.json --iac-check specs/iac.json --no-ai --name m5d-plan
```
Expected: included `db_migration`, `authz_matrix`, `load_performance`
(HIGH RISK named), `dast_passive`, `iac_config`; `dast_zap` excluded opt-in.
`--risk-approval high` is the explicit authorization for the high-risk
bounded load check (without it load stays awaiting authorization and
is not approved/run). `--types` stays `api,integration` so SAST/SCA/OSV
scanners are not pulled in; the spec flags select the M5d checks.
```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5d-plan --confirm-all
```
```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5d-plan --name m5d-run
```
Expected summary like:
`AuthZ: 2/3 cells as expected (1 IDOR findings)`,
`DB: 1/1 migration cycles verified`,
`Load: p95=...ms err=0.0% @ 5 users/5.0s (sandbox)`,
`DAST: dast 1/1`, `IaC: 2 findings (0 waived)`.
Overall verdict failed (IDOR + IaC) — that is the fixture working.
```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id m5d-run --no-ai
```
Expected: same lines + DB/AuthZ/Load/DAST/IaC report section.
Web UI: start API/UI usual way, Ctrl+F5, run detail shows
**DB / AuthZ / Load / DAST / IaC** panel; Plans form shows spec fields.

## 6. Fix IDOR + IaC in copy, retest

Edit `backend\m5d_fixture.py`: after anon check add owner check —
replace the IDOR comment line with:
```powershell
(Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\m5d_fixture.py -Raw) -replace '# INTENTIONAL IDOR.*', 'if x_persona != "user_a": raise HTTPException(status_code=403, detail="forbidden")' | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\m5d_fixture.py
```
```powershell
@'
FROM python:3.12-slim
USER 1000
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\Dockerfile.m5d
```
```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "api,integration" --risk-approval high --sidecar --start-cmd "uvicorn backend.m5d_fixture:app --host 0.0.0.0 --port 8000" --health-url /health --sidecar-port 8000 --service-sidecar postgres --db-check specs/db.json --authz-check specs/authz.json --load-check specs/load.json --dast-check specs/dast.json --iac-check specs/iac.json --no-ai --name m5d-plan-2
```
```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5d-plan-2 --confirm-all
```
```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5d-plan-2 --name m5d-run-2
```
Expected: `AuthZ: 3/3 cells as expected (0 IDOR findings)`,
`IaC: 0 findings`, all M5d checks passed, source unchanged, cleanup verified.

## 7. Optional ZAP (not live-verified, deferrable)

```powershell
docker pull ghcr.io/zaproxy/zaproxy:2.16.1
```
ZAP spec check needs `"kind": "zap", "active_security_approved": true`.
Without ZAP sidecar enabled the result is **unsupported with reason**,
never a fake pass. Record outcome honestly.

## 8. Cleanup checks

```powershell
docker ps -a --filter "name=asta" --format "{{.Names}} {{.Status}}"
```
```powershell
docker network ls --filter "name=asta"
```
Expected: no leftover ASTA containers/networks.
