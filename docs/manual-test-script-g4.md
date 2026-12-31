# G4 manual test script — per-case reporting, defects, retest/regression (Windows/PowerShell)

Continues from the verified G3 state: scratch copy at
`D:\Alabhya\ASTA-manual-test\polycalc-copy` on its
`asta/generated-tests-…` branch, 22 approved cases, last run
21 passed / TC-001 pending. The original `D:\Alabhya\ASTA\polycalc`
is never touched — the deliberate failure goes in the copy only.

**One command at a time.** Run each block, check the expected result,
then move on. All comma lists are quoted (PowerShell splits unquoted
commas into separate arguments). Everything below is deterministic /
offline (`--no-ai` where the flag exists) except the optional AI
narrative step at the end. Docker Desktop must be running for the
`run` / `retest` steps. If a plan/run name below already exists from
an earlier attempt, add a suffix (e.g. `g4-plan-2`) and use it
consistently.

## 0. Get the G4 branch and set up the terminal

```powershell
cd D:\Alabhya\ASTA
```

```powershell
git checkout feat/g4-reporting
```

```powershell
git pull
```

```powershell
git log --oneline -1
```

Expected: the G4 head commit (step 8 docs or later).

```powershell
uv sync --extra dev --extra api
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
function asta { D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli @args }
```

Stay in `D:\Alabhya\ASTA-manual-test` for every `asta` command below —
ASTA state (`.asta\`, `reports\`) lives in the current directory.
Only the `git` commands inside the copy change directory, and each
one returns here.

```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy branch --show-current
```

Expected: `asta/generated-tests-…` (the G3 applied branch). If it
shows `main`, check the generated branch out first — list branches
with `git -C D:\Alabhya\ASTA-manual-test\polycalc-copy branch --list`,
then `git -C D:\Alabhya\ASTA-manual-test\polycalc-copy checkout <that-branch>`.

```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```

Expected: empty (clean copy). If not, stop and look at what changed
before continuing — do not discard anything blindly.

## 1. Fresh plan + run, then the per-case HTML/Markdown report

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --from-cases --name g4-plan --no-ai
```

Expected: plan composed from the 22 approved cases; cases mapped to
their generated `backend/tests/generated/…::test_tc_…` nodes, TC-001
pending/declined with its reason named.

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --name g4-run-1
```

Expected: Docker run ends with the per-case summary
`passed=21, pending=1` (TC-001 pending, reason named) — the same
result as the verified G3 run.

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id g4-run-1 --format "html,markdown" --no-ai
```

Expected: `Generated reports:` lists `report.html` and
`report_consolidated.md` paths under `reports\<run_id>\`. Note the
two paths — the next steps open them.

Open the printed `report.html` path in your browser. Expected — a
**Test Cases** section listing **all 22 cases exactly once**, grouped
by use case, each with title, type/level/technique, steps + inputs,
expected result, actual result, verdict badge, and duration:

- 21 cases `passed`; TC-001 `pending` **with the declined reason**,
  not silently dropped.
- Inferred-expectation cases carry a weak/inferred flag (expected
  result inferred, not user-confirmed); passed rows are compact and
  expandable, non-passed rows are expanded.
- No actual result is invented: passed rows trace to the executed
  node, and no defect ids appear (nothing failed).

Open the printed `report_consolidated.md` in an editor. Expected:
the same Test Cases table + per-case detail blocks, same counts.

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy
```

Expected: `No defects recorded.` (or only defects from an earlier
G4 attempt — a clean G3 continuation has none, because nothing has
failed yet).

## 2. Deliberate failure in the scratch copy only

Break the `add` operation so it crashes (HTTP 500). A wrong-but-200
result would **not** fail the weak/inferred assertions — that is
exactly why they are labelled weak — so the break must be a crash:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
(Get-Content backend\app.py -Raw).Replace('"add": lambda a, b: a + b,', '"add": lambda a, b: a / 0,') | Set-Content backend\app.py -NoNewline
```

```powershell
git diff -- backend/app.py
```

Expected: exactly one line changed — `a + b` → `a / 0` in the copy.
If the diff is empty, the replace did not match; stop and check the
line in `backend\app.py` instead of editing anything else.

```powershell
git add backend/app.py
```

```powershell
git commit -m "deliberate failure: add crashes (G4 manual test)"
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --from-cases --name g4-plan-broken --no-ai
```

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --name g4-run-broken
```

Expected: the run **fails** (non-zero exit is correct here): the
`add` cases fail, the rest still pass, TC-001 stays pending. Note
which case ids failed — the defects below must match them exactly.

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id g4-run-broken --format "html,markdown" --no-ai
```

Open the new `report.html`. Expected: failed rows expanded with
expected vs actual (actual traces to the 500/crash from execution),
failure detail shown, and a **defect id** (`DEF-…`) linked on each
failed/error row. Counts still total 22.

## 3. Defects: list, show, export, confirm severity

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy
```

Expected: one defect per failed/error case from step 2 — no
duplicates, none for passed/pending cases — each `open`, with a
severity labelled **(suggested)**, the linked case id, and the last
seen run. Note the first defect id (examples below use `DEF-001`;
substitute the id you actually see).

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --show DEF-001
```

Expected: a tracker-ready defect report — title, status, severity
suggestion, linked case + use case, steps to reproduce (from the
case, with inputs), expected vs actual, failure detail, environment
(run id, plan, check/adapter, ASTA version), evidence refs, history.

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --export md --output-dir D:\Alabhya\ASTA-manual-test\g4-defects
```

Expected: `Exported N defect(s) to …\g4-defects:` with one
`DEF-###.md` per defect plus `index.md`.

```powershell
Get-ChildItem D:\Alabhya\ASTA-manual-test\g4-defects
```

```powershell
Get-Content D:\Alabhya\ASTA-manual-test\g4-defects\index.md
```

Expected: the index table lists the same defects as the CLI list.

Trap — running the list again must not duplicate defects
(idempotent sync):

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy
```

Expected: same defect ids and count as before.

Confirm a severity yourself (user action; the suggestion is kept):

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --severity DEF-001 high
```

Expected: `DEF-001 severity confirmed: high (suggestion was …)`.
Re-listing shows `(user-confirmed)` for that defect.

## 4. Fix the break, then retest only the failed cases

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
(Get-Content backend\app.py -Raw).Replace('"add": lambda a, b: a / 0,', '"add": lambda a, b: a + b,') | Set-Content backend\app.py -NoNewline
```

```powershell
git diff -- backend/app.py
```

Expected: the one line restored to `a + b`.

```powershell
git add backend/app.py
```

```powershell
git commit -m "fix deliberate failure: restore add (G4 manual test)"
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

```powershell
asta retest D:\Alabhya\ASTA-manual-test\polycalc-copy --name g4-retest-1
```

Expected: **only** the failed/error cases from `g4-run-broken`
rerun (manual/pending cases are listed with reasons, never run);
a before/after table (`Case | Before | After | Defect`) shows each
case now `passed`; exit code 0. Application-code changes never
block retest — only stale generated test code would, with a
re-plan notice instead of executing stale nodes.

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --status retest_passed
```

Expected: the step-3 defects are now `retest_passed` — **not**
`closed`. A passing retest never auto-closes a defect; closing is
your explicit action (step 6, in the UI).

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --show DEF-001
```

Expected: history shows both runs — the failing run and the retest
run — in order.

## 5. Regression selection with `--changed-since`

Touch a backend file in the copy (a comment is enough) and commit,
so there is a real change to select against:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
```

```powershell
Add-Content backend\app.py "`n# G4 regression-selection touch (manual test)"
```

```powershell
git add backend/app.py
```

```powershell
git commit -m "touch backend/app.py (G4 regression manual test)"
```

```powershell
cd D:\Alabhya\ASTA-manual-test
```

Trap — regression without an explicit base ref must refuse (ASTA
never guesses the base):

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --from-cases --regression --name g4-regression-trap --no-ai
```

Expected: clear refusal naming `--changed-since`, exit code 2, no
plan created from a guessed base.

```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --from-cases --regression --changed-since HEAD~1 --name g4-regression --no-ai
```

Expected: a `Regression selection: changed since HEAD~1; selected
N, not selected M` line, and per-case detail — selected cases carry
reasons such as `changed: backend/app.py` (plus `previously failed:`
/ `open defect:` reasons when the latest run or defect state
applies), and every unselected approved case is listed as not
selected **with its reason**, never dropped. If the changed-file
mapping is uncertain, ASTA instead selects the full approved set
and states the fallback reason — that is also a pass, as long as
the reason is printed.

```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --confirm-all
```

```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --name g4-regression-run
```

Expected: selected cases execute and pass (the touch was a
comment); unselected cases appear in the per-case summary as
`not_selected` with reasons — not as passes, not missing.

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id g4-regression-run --format "html,markdown" --no-ai
```

Open the HTML. Expected: the Test Cases section still lists every
approved case, `not_selected` rows included with their selection
reasons.

## 6. Web UI: run detail case table + Defects page

Rebuild the web bundle first — a stale bundle is the classic trap
(the sidebar would lack **Defects**):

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
asta serve --port 8001
```

Open http://127.0.0.1:8001 and sign in with the bootstrap token
(the server prints the token file path). Hard-refresh
(Ctrl+Shift+R) if the sidebar lacks **Defects**. Then check, in
order:

1. **Runs** → open the `g4-run-broken` run. Expected: a **Test
   Cases** table matching the CLI report — verdict badges, weak
   (inferred) flags, TC-001 pending with reason, defect ids linking
   to the Defects page; **Detail** expands expected vs actual,
   steps, failure detail, and evidence for a failed case.
2. **Defects** in the sidebar. Expected: the same defects as
   `asta defects` (ids, status `retest_passed`, severity
   suggested vs user-confirmed labels). **Detail** shows steps to
   reproduce, expected vs actual, environment, and history.
3. **Export .md** on one defect and **Export all (.md)** download
   Markdown matching the CLI export content.
4. Confirm a severity from the detail card (pick a level →
   **Confirm severity**): the list updates to `(user-confirmed)`.
5. **Close defect** on `DEF-001`: status becomes `closed` in the
   UI. This is the only way a defect closes — verify in a second
   terminal (redefine the `asta` function there first, same as
   step 0, and `cd D:\Alabhya\ASTA-manual-test`) that the CLI
   agrees:

```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --status closed
```

Expected: `DEF-001` listed as closed. Stop the server with Ctrl+C
when done.

## 7. Optional: AI case narrative (needs Gemini key in this terminal only)

```powershell
$env:ASTA_AI_API_KEY = "<your Gemini key>"
```

```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id g4-run-broken --format html --ai
```

Expected: an AI narrative may appear on the per-case section,
labelled advisory/inferred; its numbers must match the
deterministic counts or it is dropped with a notice. Verdicts,
defects, and severity never come from AI. Never paste the key into
chat or files. (`--replay` always forces AI off.)

## Pass criteria

- HTML + Markdown reports list all 22 cases exactly once with
  steps/inputs, expected vs actual, verdict, duration, evidence;
  weak/inferred and user-confirmed flagged; TC-001 pending with
  reason; `not_selected` rows shown with reasons after regression.
- The deliberate crash produces exactly one open defect per
  failed/error case (deduped on re-list), with repro steps,
  severity **suggestion**, linked case/use case, and Markdown
  export (`DEF-###.md` + `index.md`).
- `asta retest` reruns only the failed/error cases, prints
  before/after, and moves defects to `retest_passed` with history
  — never auto-closed; severity/close are user actions only.
- Regression plan requires `--changed-since`, selects impacted
  (+ previously failed / open-defect) cases with per-case reasons,
  lists unselected cases with reasons, and states any uncertainty
  fallback instead of guessing.
- Web UI run-detail case table and Defects page match the CLI;
  export, severity confirm, and close work from the UI and are
  visible in the CLI afterwards.
- Original PolyCalc untouched: in `D:\Alabhya\ASTA`,
  `git status --short -- polycalc` is empty. All breakage/fix
  commits live only in the scratch copy.

## Cleanup (optional)

The copy now has three extra commits (break, fix, touch) on the
generated branch; the app code is back to correct (`a + b` plus a
trailing comment). Leave it as-is for the next phase, or reset the
copy branch to the G3 state if you recorded that commit. Do not
delete the copy's `.asta` state in `D:\Alabhya\ASTA-manual-test` —
the defects/history above are the G4 evidence.
