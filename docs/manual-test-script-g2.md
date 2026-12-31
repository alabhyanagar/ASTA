# G2 manual test script — structured test cases (Windows/PowerShell)

Prerequisite: G1 done for PolyCalc (use cases approved). If not:
`asta understand D:\Alabhya\ASTA\polycalc --confirm-ownership --no-ai`, then
`asta usecases D:\Alabhya\ASTA\polycalc --approve-all`.

```powershell
cd D:\Alabhya\ASTA
git checkout feat/g2-cases
git pull
git log --oneline -1
uv sync --extra dev --extra api
cd D:\Alabhya\ASTA-manual-test
function asta { D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli @args }
```

## 1. Proposed selection (deterministic, no AI)

```powershell
asta cases D:\Alabhya\ASTA\polycalc --no-ai
```

Expected: selection proposed with reasons (api/system + equivalence/boundary
from numeric CalcRequest fields); cases listed `TC-001…` with
type/level/technique/execution; inferred expectations flagged
`[expected: inferred]`.

## 2. Your selection (quote comma lists in PowerShell)

```powershell
asta cases D:\Alabhya\ASTA\polycalc --types "unit,api" --techniques "boundary,equivalence" --no-ai
asta cases D:\Alabhya\ASTA\polycalc --types "exploratory,acceptance" --techniques "checklist" --no-ai
```

Expected: only selected types/techniques; manual cases marked `manual`.

Trap case — invalid combination must be rejected with the rule named:

```powershell
asta cases D:\Alabhya\ASTA\polycalc --types "accessibility" --techniques "boundary" --no-ai
```

Expected: clear error, no traceback, exit code 2.

## 3. Review workflow

```powershell
asta cases D:\Alabhya\ASTA\polycalc --no-ai
asta cases D:\Alabhya\ASTA\polycalc --show TC-001
asta cases D:\Alabhya\ASTA\polycalc --reject TC-001
asta cases D:\Alabhya\ASTA\polycalc --approve-all
asta cases D:\Alabhya\ASTA\polycalc --list --status approved
asta cases D:\Alabhya\ASTA\polycalc --export csv
asta cases D:\Alabhya\ASTA\polycalc --export md
```

Expected: detail shows steps/input/expected/evidence; rejected case stays
rejected after approve-all; exports print tester-friendly tables.

## 4. AI enrichment (optional, needs Gemini key in this terminal)

```powershell
$env:ASTA_AI_API_KEY = "<your Gemini key>"
asta cases D:\Alabhya\ASTA\polycalc --yes
```

Expected: `mode=ai_enriched`, or a clear deterministic-fallback notice.
AI-added cases reference approved use cases; inferred expectations flagged.

## 5. Plan from cases

```powershell
asta plan D:\Alabhya\ASTA\polycalc --from-cases --name case-plan --no-ai
```

Expected: `--- Test Cases (approved) ---` section leads, each case mapped to
checks or marked manual/pending; rejected case absent; checks follow as
execution detail. Plain `asta plan --types unit` still works (back-compat).

## 6. Web UI (rebuild first — stale bundle trap)

```powershell
cd D:\Alabhya\ASTA\apps\web
npm install
npm run build
cd D:\Alabhya\ASTA-manual-test
asta serve --port 8001
```

Open http://127.0.0.1:8001 → **Test Cases** in sidebar. Expected: same cases
as CLI, filters work, manual checklist section, detail shows steps/expected/
evidence. Hard-refresh (Ctrl+Shift+R) if the sidebar lacks Test Cases.

## Pass criteria

Cases match PolyCalc behaviour; expected results traceable or flagged
inferred; invalid selection rejected clearly; rejected case absent from plan;
manual cases shown as checklist, never automated; UI matches CLI;
`git status` in `D:\Alabhya\ASTA\polycalc` clean (source untouched).

## 7. Manual-testing fix checks

```powershell
asta cases D:\Alabhya\ASTA\polycalc --no-ai
asta cases D:\Alabhya\ASTA\polycalc --types "unit,api" --techniques "boundary,equivalence" --no-ai
asta cases D:\Alabhya\ASTA\polycalc --list
asta cases D:\Alabhya\ASTA\polycalc --approve-all
asta plan D:\Alabhya\ASTA\polycalc --from-cases --no-ai
```

Expected: every `TC-###` id appears exactly once across unit+api; no
"missing required field"/"wrong field type" cases for `GET /health`;
`--list`/`--approve-all` print no AI/enrichment notice and do not regenerate;
unit cases map to included unit checks (pytest/jest/go — PolyCalc has
Python, JS and Go components), api cases are pending with the reason named
(no included api check; schemathesis/httpx signals missing).
