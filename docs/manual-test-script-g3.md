# G3 manual test script — generated tests + approved write-back (Windows/PowerShell)

Write-back target is a **scratch copy** of PolyCalc, never
`D:\Alabhya\ASTA\polycalc` itself. All comma lists are quoted
(PowerShell splits unquoted commas). Expected results are stated per
step; a clear refusal with the reason named is a pass where noted.

```powershell
cd D:\Alabhya\ASTA
git checkout feat/g3-codegen
git pull
git log --oneline -1
uv sync --extra dev --extra api
```

## 0. Scratch copy of PolyCalc (its own git repo)

```powershell
New-Item -ItemType Directory -Force D:\Alabhya\ASTA-manual-test | Out-Null
if (Test-Path D:\Alabhya\ASTA-manual-test\polycalc-copy) {
  Remove-Item -Recurse -Force D:\Alabhya\ASTA-manual-test\polycalc-copy
}
Copy-Item -Recurse D:\Alabhya\ASTA\polycalc D:\Alabhya\ASTA-manual-test\polycalc-copy
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
git init -b main
git config user.email "manual-test@example.com"
git config user.name "ASTA Manual Test"
git add -A
git commit -m "polycalc copy baseline"
cd D:\Alabhya\ASTA-manual-test
function asta { D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli @args }
```

Expected: clean baseline commit on `main` in the copy only.

## 1. G1 + G2 state on the copy (approved use cases + approved cases)

```powershell
asta understand D:\Alabhya\ASTA-manual-test\polycalc-copy --confirm-ownership --no-ai
asta usecases D:\Alabhya\ASTA-manual-test\polycalc-copy --approve-all
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --types "unit,api" --techniques "boundary,equivalence" --no-ai
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --approve-all
```

Expected: use cases and cases approved; note the case ids (`TC-001…`)
and how many are flagged `[expected: inferred]`.

## 2. Generate code (deterministic, no AI, no key)

```powershell
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --no-ai
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --list
```

Expected: generated pytest tests listed per approved api/unit case with
generator (`template`), assertion strength (`concrete` / `weak
(inferred)` / `user-confirmed`), and `file::test_name` node under
`backend/tests/generated/`; declined cases named with reasons; counts
of concrete vs weak shown; content hash printed. `--list` does not
regenerate. Nothing appears in the copy yet:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
git status --short
cd D:\Alabhya\ASTA-manual-test
```

Expected: empty status (generation wrote only under
`D:\Alabhya\ASTA-manual-test\.asta\`).

## 3. Inspect one generated test + the diff

```powershell
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --show TC-001
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --diff
```

Expected: `--show` prints concrete inputs (e.g. a real `operation`
value such as `add`, numeric `a`/`b`), the assertion plan, and the
code. For an inferred case the assertions are weak only (status class /
no-5xx / shape / finite result) — **no** literal expected result value.
`--diff` shows only new files under `backend/tests/generated/`
(`--- /dev/null`), labelled `proposed (not yet approved)`.

Trap — apply before approval must refuse and write nothing:

```powershell
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --apply --yes
```

Expected: clear refusal naming approval first, exit code 2, no branch
created in the copy (`git branch --list "asta/*"` there is empty).

## 4. Preview run in the Docker sandbox (before write-back)

```powershell
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --run
```

Expected (Docker Desktop running, worker image built): generated tests
execute in the sandbox and per-case pass/fail is reported; failures are
explained as generator vs app issues, never auto-fixed. If Docker or
the worker image is unavailable, a clear "not run" result with the
reason named is a pass for this step. The copy stays untouched either
way.

## 5. Approve + apply on a new branch

```powershell
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --approve-all
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --diff
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --apply
```

Expected: after approve-all the diff is labelled `approved` and is
exactly what apply writes. `--apply` shows the diff and asks for
explicit confirmation — answer `y`. It creates branch
`asta/generated-tests-<yyyymmdd>-<short-hash>` in the copy, commits
exactly the approved generated files there, restores `main`, and prints
inspect/merge/delete commands.

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
git branch --list
git branch --show-current
git status --short
$branch = (git branch --list "asta/generated-tests-*" | Select-Object -First 1).Trim().TrimStart("* ").Trim()
git show --stat $branch
cd D:\Alabhya\ASTA-manual-test
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --apply --yes
```

Expected: current branch back on `main`, working tree clean, generated
files **not** in the `main` working tree; `git show --stat` lists only
the new `backend/tests/generated/test_asta_*.py` files. Re-apply is a
no-op ("already applied").

## 6. Plan + run from cases (generated branch checked out)

The generated files live on the generated branch, so check it out in
the copy before planning/running:

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
git checkout $branch
cd D:\Alabhya\ASTA-manual-test
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --from-cases --name g3-plan --no-ai
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --confirm-all
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy
```

Expected: plan maps approved cases to their generated
`backend/tests/generated/…::test_tc_…` nodes instead of pending (manual
cases stay checklist, declined/unsupported stay pending with reasons);
run executes in Docker and ends with a per-case
pass/fail/error/manual/pending/not_executed summary keyed by case id.
Generated files carry `pytestmark = [pytest.mark.unit, …]` so the
pytest unit check's `-m unit` filter selects them: the pytest check's
executed count includes the generated tests (PolyCalc copy: 21
generated + existing), and the summary shows `passed=21, pending=1`
(the declined case, reason named) — never `pending=22`. A bound case
absent from the results shows as `not_executed` with the reason, which
means deselection/collection trouble, not a pass.

If you plan while still on `main` (generated branch not checked out),
the generated cases show as pending — "applied on branch
`asta/generated-tests-…` but not in the current checkout" — and no
missing generated file is bound as a selector, so approve/run are not
blocked by a non-existent path. Check out that branch and re-plan
(new `--name`) to execute them. If the applied branch was deleted,
regenerate (`asta codegen <project> --no-ai`): changed content resets
tests to `proposed`; `--approve-all` then `--apply` writes a fresh
branch. There is no state where tests show `[applied]` but cannot be
approved or applied.

## 7. Optional: strengthen a weak case (user-confirmed oracle)

Pick a weak/inferred case id from step 2 and vouch for its expected
result, then regenerate:

```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --edit TC-001 --expected "result == 5 for a=2, b=3, operation=add" --confirm-expected
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --approve TC-001
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --no-ai
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --show TC-001
```

Expected: that case now generates `user-confirmed` concrete assertions
(including the vouched value); other inferred cases stay weak. (Use a
case whose concrete inputs match the expected text you vouch for —
check with `--show` first; adjust the text to the actual inputs.)

## 8. Optional: AI generation (needs Gemini key in this terminal only)

```powershell
$env:ASTA_AI_API_KEY = "<your Gemini key>"
asta codegen D:\Alabhya\ASTA-manual-test\polycalc-copy --ai --yes
```

Expected: payload preview/consent honoured; AI blocks only for
template-declined cases, labelled `generator=ai`, bundle mode
`ai_assisted` only if a block was accepted; invented symbols or
over-strong assertions dropped with reasons; provider failure ⇒
labelled deterministic fallback, not a crash. Never paste the key into
chat or files.

## 9. Web UI Generated Tests page (rebuild first — stale bundle trap)

```powershell
cd D:\Alabhya\ASTA\apps\web
npm install
npm run build
cd D:\Alabhya\ASTA-manual-test
asta serve --port 8001
```

Open http://127.0.0.1:8001 → **Generated Tests** in the sidebar.
Expected: same tests as the CLI with generator/assertion-strength
labels (`weak (inferred)` visible), declined cases with reasons, diff
view, approve/reject buttons; **Apply approved tests** stays disabled
until you tick the explicit "I reviewed this diff and confirm…"
checkbox (and at least one test is approved). Hard-refresh
(Ctrl+Shift+R) if the sidebar lacks Generated Tests. Stop the server
with Ctrl+C when done.

## Pass criteria

- Deterministic generation from approved cases only, no AI/key needed;
  regeneration byte-identical; review status preserved.
- No inferred case asserts a literal result value; weak assertions are
  labelled everywhere; a user-confirmed case asserts concretely.
- `--diff` exactly matches what `--apply` writes; apply touches only a
  new branch in the copy, original branch restored, dirty/conflict/
  stale/unapproved apply refuses with the reason named, re-apply no-op.
- Preview run executes generated code in the sandbox before write-back
  (or reports not-run with reason); post-apply plan/run map cases to
  `file::test_name` nodes and report per-case results.
- Manual/rejected/proposed/stale cases never generate code.
- UI matches CLI; apply in the UI needs the explicit confirm checkbox.
- `D:\Alabhya\ASTA\polycalc` untouched: in `D:\Alabhya\ASTA`,
  `git status --short -- polycalc` is empty.

## Cleanup (optional)

```powershell
cd D:\Alabhya\ASTA-manual-test\polycalc-copy
git checkout main
git branch -D $branch
```
