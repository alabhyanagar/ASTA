# M5b manual test script — mutation testing + service-mock sidecars (Windows/PowerShell)

Continues from the verified G4 state: scratch copy at
`D:\Alabhya\ASTA-manual-test\polycalc-copy`, generated tests applied,
defects `retest_passed`. The original `D:\Alabhya\ASTA\polycalc` is
never touched.

**One command at a time.** Run each block, check the expected result,
then move on. All comma lists are quoted (PowerShell splits unquoted
commas into separate arguments). Everything is deterministic/offline
(`--no-ai` where the flag exists). Docker Desktop must be running.
Mutation runs on a sandbox copy — your source tree must stay unchanged.
Mocks run only inside the isolated sandbox network with egress
disabled; there is no production/external target in mock mode.
If a plan/run name below already exists, add a suffix (e.g.
`m5b-mutation-plan-2`) and use it consistently.

## 0. Get the M5b branch, rebuild worker images, set up the terminal

```powershell
cd D:\Alabhya\ASTA
```

```powershell
git checkout feat/m5b-mutation-mocks
```

```powershell
git pull
```

```powershell
git log --oneline -1
```

Expected: the M5b head commit (step 8 docs or later).

```powershell
uv sync --extra dev --extra api
```

Rebuild the worker images first — the mutation tools (mutmut/Stryker)
and the built-in mock stub server live in the worker images, and ASTA
never pulls images at run time. mutmut is baked into
`asta-worker:1.0` — it is not pip-installed per run; if Docker
reports `No space left on device`, free space (`docker builder
prune`, `docker image prune -a`) and rerun:

```powershell
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
```

```powershell
docker build -t asta-worker-node:1.1 -f asta/worker/Dockerfile.node .
```

Expected: both builds finish. (Only `asta-worker:1.0` is needed for
the Python mutation + mock steps below; the node image is for
StrykerJS on JS/TS projects.)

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

Expected: empty (clean copy). If not, stop and look before continuing.

## 1. Mutation plan on `backend/app.py` (opt-in technique, caps bound)

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types unit --techniques mutation --mutation-paths backend/app.py --mutation-max-mutants 200 --mutation-timeout-seconds 600 --mutation-per-mutant-timeout-seconds 60 --no-ai --name m5b-mutation-plan
```

Expected: a plan whose included checks contain the mutation check
(`mutmut_mutation`) alongside the unit check, with the scope/caps you
just set. Mutation is opt-in — a plain `--types unit` plan does not
measure it and keeps reporting `mutation_score=not measured`.

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mutation-plan --confirm-all
```

Expected: approval recorded against that plan revision/hash. Changing
paths or caps afterwards means a new plan + new approval.

## 2. Run mutation, check the score and survivors

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mutation-plan --name m5b-mutation-run
```

Expected: the run finishes in Docker and the summary line shows a real
`mutation_score=<percent>% (killed=…, survived=…)` — not
`not measured`. This can take a few minutes (caps: 200 mutants,
600 s total, 60 s per mutant). Surviving mutants are expected where
assertions are weak/inferred (for example an `add` → subtract style
mutant the generated tests do not catch). Timeouts/no-coverage are
reported separately and never folded into the score.

```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```

Expected: still empty — mutants only ever touched the sandbox copy.


Note: `backend/app.py` handlers are decorated and mutmut skips decorated functions, so ASTA rewrites them as explicit registration calls in the sandbox copy only (noted in the result) and runs mutmut from `backend/`; expect dozens of mutants and a measured score, not "no mutants".

## 3. Report: mutation section + survivor suggested case

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id m5b-mutation-run --format "html,markdown" --no-ai
```

Expected: `Generated reports:` lists `report.html` and
`report_consolidated.md` under `reports\<run_id>\`. Open
`report.html`: a **Mutation** section with the score, a per-file
table, and the survivor list with diffs. Each survivor is a
test-strength finding, not a product defect — no defect is
auto-created from a survivor.

```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --list
```

Expected: in addition to the G2/G3 cases, one **proposed** suggested
case per surviving mutant (evidence = the mutant diff), with its
expected result flagged inferred. Note one suggested case id
(`TC-…`) for the next step. If there are no survivors, the score is
100% on this scope and there is nothing to suggest — note that and
skip to section 4.

```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --show TC-XXX
```

Replace `TC-XXX` with the suggested case id. Expected: the case names
the mutant (file/line/operator, original → mutated) and flags the
expected result as inferred — it is a proposal for you to confirm,
never an AI-decided oracle.

Optional follow-through (only if you want the full loop): confirm the
expected result with
`asta cases … --edit TC-XXX --expected "<your expected>" --confirm-expected`,
approve it, generate/apply code, then repeat sections 1–2 and check
the mutation score improves.

## 4. Mocks: generate stubs from routes, review, approve

```powershell
asta mocks generate D:\Alabhya\ASTA-manual-test\polycalc-copy
```

Expected: proposed stubs for the PolyCalc routes (for example
`GET /health`, `POST /calc`), each flagged `[inferred body]` — the
bodies are schema-shaped guesses from the G1 route index, not recorded
traffic. Nothing is approved yet.

```powershell
asta mocks list D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
asta mocks show D:\Alabhya\ASTA-manual-test\polycalc-copy MOCK-001
```

Expected: the stub JSON (method, path pattern, response status/body,
inferred flag, evidence). If a body looks wrong, edit it, for example:

```powershell
asta mocks edit D:\Alabhya\ASTA-manual-test\polycalc-copy MOCK-001 --body-json '{\"ok\": true}'
```

Keep the backslashes: PowerShell strips bare double quotes when passing
arguments to a native executable, so `'{"ok": true}'` arrives as invalid
JSON (`{ok: true}`); the escaped form arrives as `{"ok": true}`.

Expected: the stub becomes `edited` and must be re-approved — approval
never silently covers changed stub content. Secret-shaped values in a
body are redacted before storage and flagged.

```powershell
asta mocks approve D:\Alabhya\ASTA-manual-test\polycalc-copy --all
```

Expected: all proposed/edited stubs approved for service `default`.

## 5. Integration run against the mock sidecar + journal verification

Add one integration test **in the copy only** that calls the mock via
the injected env var:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
@'
import json
import os
import urllib.request

import pytest


@pytest.mark.integration
def test_mock_health():
    url = os.environ["ASTA_MOCK_DEFAULT_URL"] + "/health"
    with urllib.request.urlopen(url, timeout=5) as response:
        assert response.status == 200
        assert json.load(response)["ok"] is True
'@ | Set-Content backend\tests\integration\test_mock_health.py
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types integration --requires-mocks default --mock-expect "GET /health" --no-ai --name m5b-mock-plan
```

Expected: an integration plan bound to the approved `default` stubs
(hash-bound) with the expected call declared. Try the safety trap
once — this must be rejected:

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types integration --requires-mocks default --target-url https://api.example.com/ --no-ai
```

Expected: exit code 2, "Mock mode rejects external/production
target …" — mocks are sandbox-only.

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mock-plan --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mock-plan --name m5b-mock-run
```

Expected: the integration check runs in Docker against
`http://mock-default:8080` on the internal network (no external
network), passes, and the summary shows
`Mocks (built-in ASTA stub server (sandbox-only)): journal=… call(s), unstubbed=0, verified=True`.

## 6. Unstubbed-call trap (must fail, never silently pass)

Add a trap test in the copy that calls an endpoint with no stub. The
test itself passes (it expects the 404) — the **journal verification**
must fail the run:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
@'
import os
import urllib.error
import urllib.request

import pytest


@pytest.mark.integration
def test_unstubbed_trap():
    url = os.environ["ASTA_MOCK_DEFAULT_URL"] + "/not-stubbed"
    try:
        urllib.request.urlopen(url, timeout=5)
        raise AssertionError("expected 404 from mock")
    except urllib.error.HTTPError as exc:
        assert exc.code == 404
'@ | Set-Content backend\tests\integration\test_mock_trap.py
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types integration --requires-mocks default --mock-expect "GET /health" --no-ai --name m5b-mock-trap-plan
```

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mock-trap-plan --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m5b-mock-trap-plan --name m5b-mock-trap-run
```

Expected: verdict **Failures found** even though pytest passed, with
`Mock finding: Unstubbed mock call: GET /not-stubbed on service
'default' …` and `verified=False`. An unstubbed call is a finding,
never a silent pass.

Clean up the trap and the mock test from the copy:

```powershell
Remove-Item D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\tests\integration\test_mock_trap.py
```

```powershell
Remove-Item D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\tests\integration\test_mock_health.py
```

```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```

Expected: empty again (both files were untracked additions in the
copy only; the original `polycalc/` was never touched).

```powershell
docker ps --filter "name=asta" --format "{{.Names}}"
```

Expected: no leftover ASTA containers — mock sidecars are cleaned up
in `finally` after every run, pass or fail.

## 7. Optional: Web UI / shell / MCP surfaces

- Web UI: run detail shows a **Mutation** panel (score, per-file,
  survivors with suggested case ids) and a **Mocks** panel (journal,
  unstubbed findings); the **Mocks** page lists/reviews/approves
  stubs; the plan form has mutation + requires-mocks options.
- Shell: `/mutation` shows the latest score/survivors (read-only);
  `/mocks list` reviews stubs for the active project.
- MCP: `asta_mutation_results` and `asta_list_mocks` are read-only —
  neither runs mutation nor approves stubs.

## What to report back

For each section: pass/fail and the exact output that differs from
"Expected" (especially the mutation score line, one survivor, the
mock journal line, and the unstubbed trap verdict). Merge happens
only after your manual verification passes.
