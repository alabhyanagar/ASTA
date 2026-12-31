# G1 manual test script — codebase understanding + use cases (Windows PowerShell)

Branch: `feat/g1-understand`. AI steps are labelled; everything else is
deterministic/offline. Quote comma lists in PowerShell (`--types "unit,ui"`).

## Setup

```powershell
cd D:\Alabhya\ASTA
git checkout feat/g1-understand
git pull
git log --oneline -1
uv sync --extra dev --extra api
cd D:\Alabhya\ASTA-manual-test
function asta { D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli @args }
asta --version
```

## 1. Deterministic understand on PolyCalc (no AI)

```powershell
asta understand D:\Alabhya\ASTA\polycalc --confirm-ownership --no-ai
asta usecases D:\Alabhya\ASTA\polycalc
asta usecases D:\Alabhya\ASTA\polycalc --show UC-001
```

Expected: index stats (files/symbols/routes/tests), use cases with
`[proposed/high|medium/code]` labels, evidence citations like
`backend/app.py:NN-MM`. Spot-check one citation in your IDE — it should land
on the handler/function named. `git -C D:\Alabhya\ASTA status` shows no
changes inside `polycalc/`.

## 2. Review: approve / reject / edit

```powershell
asta usecases D:\Alabhya\ASTA\polycalc --approve UC-001
asta usecases D:\Alabhya\ASTA\polycalc --reject UC-002
asta usecases D:\Alabhya\ASTA\polycalc --edit UC-003 --title "Renamed by tester"
asta usecases D:\Alabhya\ASTA\polycalc --approve-all
asta usecases D:\Alabhya\ASTA\polycalc --status approved
```

Expected: statuses persist across commands; edited title sticks after
re-running `asta understand ... --no-ai`.

## 3. AI enrichment (AI — Gemini, latest model)

```powershell
$env:ASTA_AI_API_KEY = "<your Gemini key>"
asta ai status
asta understand D:\Alabhya\ASTA\polycalc --yes
```

Expected: `mode=ai_enriched`, human use-case titles, every case still has
evidence citations. Trap case: unset the key
(`Remove-Item Env:ASTA_AI_API_KEY`) and re-run — deterministic candidates
with a clear notice, no traceback.

## 4. Black-box (deterministic, PolyCalc running)

Start PolyCalc backend (:8000) and frontend
(`npm run dev -- --host 127.0.0.1`, :3000), crawl once, then:

```powershell
asta inspect http://127.0.0.1:3000 --crawl
asta understand http://127.0.0.1:3000 --no-ai
asta usecases http://127.0.0.1:3000
```

Expected: page/form use cases with URL evidence, confidence capped at medium.

## 5. Web UI + shell

```powershell
asta serve --port 8001
```

Open http://127.0.0.1:8001, log in, open **Use Cases**: pick the project,
Run understand, open Detail (citations visible), Approve/Reject one case.
In `asta ui`, try `/understand --no-ai` and `/usecases` (wrong flag trap:
`/usecases --bogus` should error exactly once).

Pass criteria: use cases match PolyCalc reality, citations correct,
approve/reject/edit persist, stale flag appears if evidence code changes,
source tree untouched.
