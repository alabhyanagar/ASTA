# M6a manual test script — Mobile (Android/iOS gate) + doctor/wheel (Windows/PowerShell)

Continues from verified M5d state: scratch copy
`D:\Alabhya\ASTA-manual-test\polycalc-copy`. Original
`D:\Alabhya\ASTA\polycalc` is never touched; fixtures/specs/APK only in
the copy. **One command at a time.** Deterministic/offline (`--no-ai`).
Docker Desktop running.

**Honest labelling:** Android emulator execution is **not live-verified**
until this script passes on your machine (it was fake-tested only; no
Docker/KVM in the build environment). iOS is **unsupported on
Windows/Linux** (requires macOS + Xcode simulator) and must report
unsupported with that reason — never a pass. If the emulator cannot boot
(KVM/nested virtualization), record the exact Error and use the fallback
criteria in section 8; do not burn presentation week on it.

**BOM-safe:** PowerShell 5.1 `Set-Content -Encoding utf8` writes a BOM —
ASTA spec readers decode `utf-8-sig`, so files below work as written.

## 0. Branch, doctor first, pre-pull/build images, clean leftovers

```powershell
cd D:\Alabhya\ASTA
```
```powershell
git fetch origin feat/m6a-mobile-doctor
```
```powershell
git checkout feat/m6a-mobile-doctor
```
```powershell
git pull
```
```powershell
git log --oneline -1
```
Expected: M6a head, version 2.6.0 (check next command).
```powershell
uv sync --extra dev --extra api
```
```powershell
D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli --version
```
Expected: `asta, version 2.6.0`.
```powershell
D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli doctor
```
Expected: Python OK; Docker daemon OK; missing images listed as WARN
with exact `docker build ...` fix commands; iOS host-gate WARN;
Android emulator/KVM line. Fix any FAIL using its printed fix command,
then re-run doctor.
```powershell
docker system df
```
Check reclaimable space before building (Android image is several GiB).
```powershell
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
```
```powershell
docker build -t asta-worker-android:1.0 -f asta/worker/Dockerfile.android .
```
This downloads the Android SDK + system image + Maestro (pinned);
expect several minutes and GiB. If the build fails, paste the last
30 lines — do not continue to the run sections.
```powershell
D:\Alabhya\ASTA\.venv\Scripts\python.exe -m asta.cli doctor --wheel
```
Expected: `wheel_build` OK (built `asta-2.6.0-...whl`, entry point
present). Docker/image lines should now be OK for base + android.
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
Leftover fixtures from earlier phases (check, remove only these):
```powershell
git -C D:\Alabhya\ASTA-manual-test\polycalc-copy status --short
```
```powershell
Remove-Item -ErrorAction SilentlyContinue D:\Alabhya\ASTA-manual-test\polycalc-copy\backend\tests\integration\test_mock_health.py
```
```powershell
docker ps -a --filter "name=asta" --format "{{.Names}} {{.Status}}"
```
Expected: no leftover ASTA containers. If any exist, paste the list
before removing anything.

## 1. Fixture in copy only (manifest + your APK + spec)

You need one real APK of an app you may test (your own build or a sample
app APK). Copy it into the scratch copy as `app.apk` (adjust the source
path to where your APK actually is):
```powershell
Copy-Item D:\path\to\your-app.apk D:\Alabhya\ASTA-manual-test\polycalc-copy\app.apk
```
```powershell
@'
<manifest package="com.example.app">
    <uses-permission android:name="android.permission.CAMERA"/>
    <application android:label="Fixture">
        <activity android:name=".MainActivity" android:exported="true"/>
    </application>
</manifest>
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\AndroidManifest.xml
```
```powershell
New-Item -ItemType Directory -Force D:\Alabhya\ASTA-manual-test\polycalc-copy\specs
```
Write the spec, then edit `app_id` and the asserted text to match your
APK (exact edits in section 2):
```powershell
@'
{"checks": [
  {"id": "android-main", "name": "Android main journey", "platform": "android",
   "app_id": "com.example.app", "app_path": "app.apk",
   "steps": [{"action": "launch", "clear_state": true},
             {"action": "assert_visible", "text": "TODO_VISIBLE_TEXT"},
             {"action": "screenshot", "name": "home"}]},
  {"id": "ios-main", "name": "iOS main journey", "platform": "ios",
   "app_id": "com.example.app",
   "steps": [{"action": "launch"},
             {"action": "assert_visible", "text": "TODO_VISIBLE_TEXT"}]}
]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json
```

## 2. Edit spec to your APK (exact edits, then verify)

Replace `com.example.app` with your APK's package id (both checks):
```powershell
(Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json -Raw) -replace 'com\.example\.app', 'YOUR.PACKAGE.ID' | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json
```
Replace `TODO_VISIBLE_TEXT` with text visible on the app's first screen:
```powershell
(Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json -Raw) -replace 'TODO_VISIBLE_TEXT', 'YOUR VISIBLE TEXT' | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json
```
```powershell
Get-Content D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile.json
```
Expected: your package id + visible text, no TODO left.

## 3. Discovery + cases

```powershell
asta understand D:\Alabhya\ASTA-manual-test\polycalc-copy --no-ai
```
Expected: Android app use case citing `AndroidManifest.xml:1` (or similar).
Approve use cases if asked by the next step (usual G1/G2 flow), then:
```powershell
asta cases D:\Alabhya\ASTA-manual-test\polycalc-copy --types "system" --techniques "mobile_test"
```
Expected: mobile journey case(s), expected **inferred** flagged,
permission/offline case included. Note the mobile case id (TC-xxx) if
you want defect linking in section 6: add `"case_id": "TC-xxx"` to the
android check in `specs\mobile.json` before planning.

## 4. Traps (must be rejected / labelled, never passed)

External link trap — write a trap spec and plan with it:
```powershell
@'
{"checks": [{"id": "trap", "name": "Trap", "platform": "android",
  "app_id": "com.example.app", "app_path": "app.apk",
  "steps": [{"action": "open_link", "url": "https://example.com/x"}]}]}
'@ | Set-Content -Encoding utf8 D:\Alabhya\ASTA-manual-test\polycalc-copy\specs\mobile-trap.json
```
```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "unit" --mobile-check specs/mobile-trap.json --no-ai --name m6a-trap-plan
```
Expected: rejection (sandbox-only/external link). If it succeeds, stop: bug.
Literal-secret trap: add `"password": "hunter2"` to a copy of the spec —
plan must reject naming `credential_reference`. Over-cap trap:
`"timeout_seconds": 1201` — plan must reject (cap 1200; TCG boot needs the headroom).

## 5. Plan, approve, run (Android flow + iOS unsupported)

Note `--types "unit"`: the spec flag alone must still include the
mobile checks (M5d lesson).
```powershell
asta plan D:\Alabhya\ASTA-manual-test\polycalc-copy --types "unit" --mobile-check specs/mobile.json --no-ai --name m6a-plan
```
Expected: included `android_mobile` (emulator-only) and `ios_mobile`
(iOS host gate reason named), app hash bound.
```powershell
asta approve D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m6a-plan --confirm-all
```
```powershell
asta run D:\Alabhya\ASTA-manual-test\polycalc-copy --plan m6a-plan --name m6a-run
```
Expected summary like:
`Mobile: android 1/1 flows (1 screenshots, not-live-verified until manual emulator test), ios unsupported (host gate: requires macOS + Xcode simulator)`.
First emulator boot can take minutes. If Android reports **Error**
(boot timeout / KVM / install), that is an environment result, not a
test failure — paste the exact error and go to section 8.
```powershell
asta report D:\Alabhya\ASTA-manual-test\polycalc-copy --run-id m6a-run --no-ai
```
Expected: same Mobile line + Mobile report section with assertions,
screenshot name, logcat note. Web UI: start API/UI the usual way,
Ctrl+F5, run detail shows the **Mobile** panel.

## 6. Break assertion → defect → fix → retest (only if case_id linked)

Edit the asserted text in `specs\mobile.json` to text that is NOT on
screen, re-plan as `m6a-plan-2`, approve, run as `m6a-run-2` (same
commands as section 5 with new names). Expected: Android **failed**
(assertion), iOS still unsupported.
```powershell
asta defects D:\Alabhya\ASTA-manual-test\polycalc-copy --list
```
Expected: a DEF-### for the mobile case (only when `case_id` was set).
Restore the correct text, re-plan/approve/run as `m6a-plan-3` /
`m6a-run-3`, or retest the defect:
```powershell
asta retest D:\Alabhya\ASTA-manual-test\polycalc-copy --defect DEF-001
```
Use your actual DEF id. Expected: retest passed recorded; defect not
auto-closed (closing stays your action).

## 7. Cleanup checks

```powershell
docker ps -a --filter "name=asta" --format "{{.Names}} {{.Status}}"
```
```powershell
docker network ls --filter "name=asta"
```
Expected: no leftover ASTA containers/networks; emulator gone;
source unchanged in run summary.

## 8. Fallback criteria (emulator cannot boot)

Merge-acceptable fallback (per approved M6a plan) if the emulator will
not boot on this machine after doctor fixes: sections 0–4 pass
(doctor, wheel, discovery, cases, traps, plan inclusion, iOS
unsupported) and Android is recorded **not-live-verified** with the
exact boot Error pasted. Do not claim Android live-verified, and do
not merge until you explicitly approve with that labelling.
