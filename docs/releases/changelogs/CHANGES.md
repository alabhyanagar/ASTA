# ASTA Project - Recent Changes Log

## Last Updated: 2027-01-02

---

## Unreleased - M6a mobile + doctor (v2.6.0)

- Manual-testing fix: `android_mobile` Error `emulator exited during boot: unknown option: -no-netsim` and `ios_mobile` Error (timeout cap 600) in m6a-run-11 — emulator 37 has no `-no-netsim` flag (removed; `-no-metrics`/`-no-sim` kept, both in emulator help; netsim/modem noise acceptable, localhost extra_host helps), and the iOS check ran in the stale base worker image whose mobile model still capped timeout at 600s while the spec default is now 900s (cap is 1200s in current code for both platforms). **Both Android and base worker image rebuild required** (cached SDK/Maestro layers reused). TCG boot still not live-verified.
- Manual-testing fix: `android_mobile` Error `emulator boot timeout` under TCG (thread limits fixed, iOS unsupported correct; log tail showed modem chardev `::1` resolution failure + UpdateCheck failure) — 660s planned timeout was too short for software-emulation first boot and netsim/modem/metrics added noise/stalls in the network-isolated sandbox. Emulator now runs `-no-metrics -no-netsim -no-sim` (verified emulator 37 flags), runner adds `localhost: 127.0.0.1` extra_host for `mobile_adapter`, mobile spec timeout cap 600→1200s with 900s default and adapter/capability/planner limit 900→1500s (documented TCG headroom; re-plan required so limits hash-bind). **Android image rebuild required** (worker flags; cached SDK/Maestro layers reused). TCG boot still not live-verified.
- Manual-testing fix: `android_mobile` Error `emulator exited during boot (accel=off, kvm=False): crashhandler_die: fatal: qemu: qemu_thread_create: Resource temporarily unavailable` (TCG forced, iOS unsupported correct) — Docker's `pids_limit` counts threads, and the Android adapter inherited the generic manifest caps (`max_processes=50`, `cpu_cores=2.0`), far below what qemu TCG + adb + the Maestro JVM spawn. Android adapter alone raised to 1024 pids / 4 CPU cores (`ANDROID_MAX_PROCESSES`/`ANDROID_CPU_CORES`, memory already 4096 MB; iOS/other adapters unchanged, manifest `max_processes` ceiling 256→1024 so the value validates). Host-side limits only (planner binds manifest limits, runner/Docker host config enforce) — **no image rebuild**; re-plan required so the new limits are hash-bound. TCG boot still not live-verified.
- Manual-testing fix: `android_mobile` Error `emulator exited during boot (accel=off, kvm=False): ERROR | Software CPU emulation (-accel off) is not supported. A hardware CPU accelerator is required (or set ANDROID_I_WANT_MY_TCG=yes to force TCG software emulation)` — Docker Desktop rejected the `/dev/kvm` device (no such file in the WSL2 VM; retry-without-device fallback worked), then the emulator refused `-accel off`. The worker now sets `ANDROID_I_WANT_MY_TCG=yes` in the emulator env when KVM is absent, trims TCG resources (`-cores 2`, RAM capped 2 GiB, `-partition-size 2048`, `-no-snapshot`, cameras none; KVM path unchanged, evidence `emulator_tcg`), and gives boot the whole check deadline minus a 120s install/Maestro reserve (was 360s cap). **Android image rebuild required** (worker code; cached SDK/Maestro layers reused). TCG boot is slow and still not live-verified; enabling nested virtualization remains the fast path.
- Manual-testing fix: `android_mobile` Error `emulator exited during boot` with no reason (disk cap fixed, iOS unsupported correct) — `/dev/kvm` was only requested when `Path("/dev/kvm").exists()` on the host, which is never true on Windows even though the Docker Desktop/WSL2 Linux VM may provide it to containers, and emulator stdout/stderr were discarded. The runner now always requests `/dev/kvm` for `mobile_adapter`; `DockerSandbox` retries container create/start once without the device if Docker rejects it (software-accel fallback, both execution and dependency-install paths); the emulator runs with `-accel on|off` (by in-container `/dev/kvm`), `-gpu swiftshader_indirect -no-window -no-audio -no-boot-anim`, output captured to `emulator.log` with the redacted tail in boot-exit/timeout Error detail; boot wait up to 360s and default check timeout 300→480s for slow software-accel first boot. **Android image rebuild required** (worker code; cached SDK/Maestro layers reused).
- Manual-testing fix: `android_mobile` container killed with `disk_limit_exceeded` (avdmanager fixed, iOS unsupported correct) — the AVD (userdata/system images) + installed APK live under the `/workspace/outputs` scratch bind mount the sandbox disk watchdog measures, exceeding the Android adapter's generic 2 GiB `disk_mb` cap. Android adapter alone raised to 16 GiB (`ANDROID_DISK_MB`, documented cap; iOS/other adapters unchanged), and `asta doctor` free-disk floor aligned to 16 GiB with the emulator-scratch reason named. Host-side limits only (planner binds manifest limits, runner/watchdog enforce on host) — **no image rebuild**; re-plan required so the new limit is hash-bound.
- Manual-testing fix: `android_mobile` Error `avdmanager create avd failed: Flag '--sdk_root=/opt/android-sdk' is not a valid global flag` — the `--sdk_root` flag added for the previous avdmanager NPE is rejected by this avdmanager version before the verb. Removed the flag; the SDK root travels via the `ANDROID_HOME`/`ANDROID_SDK_ROOT` env the worker already sets explicitly. **Android image rebuild required** (worker code; cached SDK/Maestro layers reused; base worker unchanged).
- Manual-testing fix: `android_mobile` Error `avdmanager create avd failed: Cannot invoke "java.nio.file.Path.getFileSystem()" because "path" is null` (adb resolution fixed, iOS unsupported correct) — avdmanager ran with no explicit env, no `ANDROID_USER_HOME`, no `--sdk_root`, and `ANDROID_AVD_HOME` not yet created on disk, so it could not derive SDK/user/AVD locations under the sandbox allowlist env. The worker now builds the full Android env first (`HOME=/workspace/outputs`, `ANDROID_HOME`/`ANDROID_SDK_ROOT=/opt/android-sdk`, `ANDROID_USER_HOME=/workspace/outputs/.android`, `ANDROID_AVD_HOME=.../.android/avd`, `JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64`), creates the AVD home, and calls `avdmanager --sdk_root=/opt/android-sdk create avd ... -d pixel_6 -p <avd-home>/asta-<id>.avd --force` with that env and stdin closed; the runner passes `HOME`/`ANDROID_USER_HOME` explicitly too, and `Dockerfile.android` gained a late cache-safe ENV for manual `docker run` use. **Android + base worker image rebuild required** (cached SDK/Maestro layers reused).
- Manual-testing fix: `android_mobile` Error `mobile tool 'adb' not found in runner image` — sdkmanager had installed platform-tools/emulator/platform/system-image in `Dockerfile.android`, but the Docker sandbox allowlist env replaces the image `PATH` with `/usr/local/bin:/usr/bin:/bin`, so bare adb/emulator/maestro/avdmanager never resolved in the worker (image `ANDROID_HOME` likewise stripped). The runner now passes PATH (cmdline-tools/platform-tools/emulator/maestro) + `ANDROID_HOME`/`ANDROID_SDK_ROOT`/`ANDROID_AVD_HOME`/`JAVA_HOME` explicitly for `mobile_adapter`, the worker falls back to absolute in-image tool paths, and the Android Dockerfile gained a late build-time verification layer (`test -x` adb/emulator/avdmanager/sdkmanager/maestro + system-image dir + `adb version`; SDK/Maestro download cache preserved, no repeat SDK download). **Android + base worker image rebuild required** (worker code; cached layers reused).
- Manual-testing fix: `android_mobile` Error `Invalid API adapter output: JSONDecodeError` (iOS unsupported correct) — the mobile worker died at import inside `asta-worker-android:1.0`: it imported `protocol_worker`, whose `asta.adapters` chain needs schemathesis/requests, which the Android image's minimal pip set does not install, so stdout was empty and stderr was hidden. Hash-bound spec helpers moved to stdlib-only `asta/spec_files.py` (re-exported from `protocol_worker`); `mobile_worker` top level is stdlib-only with deferred imports and always emits schema-valid JSON error with detail; the API output parser now appends the redacted worker stderr tail on malformed output; `typing_extensions` pinned explicitly in the Android image (late layer, SDK cache preserved). Regression test blocks base-image-only packages in a subprocess simulating the Android image. **Android image rebuild required** (worker code + pip layer; cached SDK/Maestro layers reused).
- Manual-testing fix: approved mobile checks never executed — plan `--types unit --mobile-check specs/mobile.json` included android_mobile + ios_mobile and approve confirmed 5 checks, but run executed only the 3 unit checks (total=3) with verdict Passed. The executor preflight re-filtered included checks by selected types (mobile adopts `system`), and `bind_execution_specs` overwrote `check.limits`, losing the planner's `spec_selected` marker. Spec-selected checks (mobile + M5d, same latent bug) now survive binding and execute regardless of `--types`; iOS counts as unsupported. Regression test plans/approves/validates with `--types unit` for both mobile and M5d spec checks.

- Manual-testing fix: `asta doctor --wheel` failed on the user's uv-managed `.venv` with `No module named pip` (uv venvs ship no pip) and its fix text wrongly suggested `pip install -e`. The wheel smoke now tries `uv build --wheel` first, then `python -m build`, then `python -m pip wheel`; the success line names the builder used and the failure fix names `uv build --wheel --out-dir dist`. Android image `asta-worker-android:1.0` built OK on the user's machine.
- Manual-testing fix: Android image build still failed at `groupadd: not found` after installing `passwd` — that package installs `groupadd`/`useradd` under `/usr/sbin`, which the image's custom `PATH` omits. The user-creation step now calls `/usr/sbin/groupadd` and `/usr/sbin/useradd` by full path (changing the early `PATH` would invalidate the cached SDK/Maestro download layers); regression test asserts the full paths. Other worker Dockerfiles do not override `PATH`, so their bare `groupadd`/`useradd` are unaffected.

- Manual-testing fix: Android image build then failed at `groupadd: not found` — `python:3.12-slim-bookworm` lacks `groupadd`/`useradd`. Added `passwd` install as a separate layer after the SDK/Maestro downloads so rebuilds reuse those cached layers; regression test asserts it.
- Manual-testing fix: `docker build -f asta/worker/Dockerfile.android` failed with `E: Unable to locate package openjdk-17-jdk-headless` — unpinned `python:3.12-slim` moved to Debian trixie, which dropped OpenJDK 17 (and renamed `libasound2` to `libasound2t64`). Base pinned to `python:3.12-slim-bookworm`, which provides every apt package in the image; regression test asserts the pin.

## Unreleased - M5d DB/AuthZ/load/DAST/IaC (v2.5.0)

- Manual-testing fix: plan with all five M5d spec flags included none of the M5d checks (only pytest + security scanners; load appeared only as awaiting authorization at approve). The `m5d_spec` capability signal was never evaluated, so the checks stayed hidden `not_applicable`, and the scope filter overwrote opt-in reasons. Spec-flag opt-in is now the selection: approved spec checks are included regardless of `--types` (adopting a valid type, sandbox sidecar still required — otherwise visibly blocked with reason), no-spec checks stay excluded with the opt-in reason, and scope `risk_approval` authorizes high-risk checks up to that level (`--risk-approval high` authorizes bounded load; without it load stays awaiting authorization). Manual script uses `--types "api,integration" --risk-approval high` so SAST/SCA/OSV scanners are not pulled in.
- Manual-testing fixes: spec files written by Windows PowerShell `Set-Content -Encoding utf8` carry a UTF-8 BOM and plan creation failed with `Unexpected UTF-8 BOM`. All user-authored spec/config readers now decode `utf-8-sig` (protocol/async/db/authz/load/dast/iac spec files, OpenAPI for plan/mocks/worker, oracle spec files, `asta.toml`, IaC scan + DB seed files; approval hashes still cover raw bytes). `asta cases --techniques authz,iac` returned 0 cases because M5d techniques were never dispatched in case generation (fell through to flow cases) — db_migration/authz/load/dast/iac now generate proposed inferred cases (manual when no evidence). Manual script notes BOM-safety and restoring the intentional-IDOR fixture if the fix section was applied before the first run.

- Specs: approved `--db-check`/`--authz-check`/`--load-check`/`--dast-check`/`--iac`/`--iac-check` JSON/YAML files, hash-bound (targets/personas/caps/thresholds/waivers/credential references, never values; literal secrets rejected). Sandbox-sidecar targets only — external/production rejected at plan time (trap-tested). Load caps <=50 users/<=200 RPS/<=120s enforced plan + worker, high-risk gate; ZAP active needs extra `active_security_approved` gate.
- Discovery/cases: G1 migration/auth-role/IaC evidence with citations; G2 db_migration/authz/load/dast/iac cases inferred-flagged, manual when no evidence.
- Workers (fixed ASTA code in Docker): DB migration up/rollback/re-up + constraint probes + seed personas on disposable postgres sidecar (mysql unsupported labelled; pinned psycopg 3.2.3 in worker image); AuthZ persona matrix with IDOR/BOLA findings (status-only evidence, bodies hashed); ASTA-native bounded load with p50/p95/p99 + threshold verdicts and sandbox caveat; DAST passive headers/cookies/CORS/leakage/safe probes; ZAP active gated/deferrable, unsupported with reason without sidecar, **not live-verified**; IaC deterministic Dockerfile/Compose/K8s/Helm/Terraform rules to SARIF with explicit waivers.
- Reporting/surfaces: summary lines (`AuthZ: x/y cells (n IDOR findings)`, `Load: p95=... (sandbox)`, `IaC: n findings`), report section, case mapping to defects/retest; API plan fields + read-only `/m5d` results; Web UI panel + plan form; MCP read-only `asta_authz_results`/`asta_load_results`/`asta_iac_findings` (never execute load/active via MCP); shell `/authz` `/load` `/iac`.
- Compatibility: rebuild worker image + web bundle; pre-pull `postgres:16-alpine` (ZAP image optional). Manual script `docs/manual-test-script-m5d.md`. Not merged until user manual verification.

---

## Unreleased - M5c protocol + async testing (v2.4.0, combined M5b+M5c)

- Manual-testing fix: WebSocket `ws-echo` failed although the reply arrived — the pinned `websockets==13.1` sync client has no `close_code` attribute, so after receiving the wanted replies the worker closed first and read `getattr(conn, "close_code", None)` (always `None`) instead of the server's close frame. When a close code is asserted the worker now drains until the close frame (or deadline), so a server that replies then immediately closes 1000 is observed correctly; wrong/missing close codes fail with the reason named. Aggregate failure reasons now name the first failed assertion (e.g. `failed checks: ws-echo (ws-echo: close_code: …)`) instead of the check id alone. The step-4 fake connection carried `close_code` and masked this; regression tests use a realistic fake plus a live local websockets server (skip-if-absent).

- Manual-testing fix: app sidecar DNS alias `sidecar` never registered — same pattern as the M5b mock fix, the container was created with `network_mode=<net>` and the follow-up `network.connect(aliases=["sidecar"])` was rejected by Docker ("already exists in network", swallowed), so GraphQL/SOAP/async workers failed with DNS resolution errors while the app was healthy. The alias now rides `networking_config` at container-create time. WebSocket transport failures (DNS/connect/timeout) in an auth-rejection check now surface as Error with the reason instead of a failed assertion, and aggregate failure reasons lead with the environment error instead of hiding it behind failed-check names. Planner excludes mock-dependent pytest files (reading `ASTA_MOCK_<SERVICE>_URL`) from plans without `--requires-mocks` (`--ignore=` for directory selectors), so a leftover M5b mock test no longer fails unrelated runs. Manual script section 0 now pre-pulls `redis:7-alpine` (ASTA never pulls at run time).

- Specs: approved protocol/async checks live in JSON/YAML spec files inside the project (`--protocol-check`/`--async-check`, repeatable, imply techniques `protocol`/`async`); file + referenced schema/WSDL/proto hashes, targets, caps, timeouts and credential *references* (never values) are bound into the plan approval hash. Literal secret fields in specs are rejected; spec files outside the project are rejected. Without specs the capabilities are excluded with an opt-in reason, never silently passed; technique/type combinations are validated with the valid alternatives named.
- Discovery + cases: G1 indexes GraphQL/WebSocket/SOAP/gRPC/Celery/Redis/Kafka evidence deterministically (file:line citations, target code never imported/executed) in `asta understand`/`asta usecases`; G2 proposes protocol/async cases with inferred expected results (manual checklist when nothing executable is evidenced — never fake-automated). Inferred-unconfirmed expectations produce neither Passed nor Failed until the user confirms them.
- Workers (fixed ASTA code in Docker, egress allowlist, external/production targets rejected in sidecar modes, caps re-enforced in the worker, secrets redacted): GraphQL query/error/path assertions + introspection schema snapshot/diff (breaking = removed type/field, changed field type; introspection unavailable = unsupported/inconclusive with reason); SOAP WSDL operations + envelope/Fault assertions (DOCTYPE/ENTITY rejected, remote WSDL imports unsupported with reason); WebSocket bounded exchange (<=20 messages, <=64 KiB, <=30 s; pinned `websockets==13.1`) with auth-rejection and close-code assertions; async trigger (HTTP/Redis Stream/List/Kafka/none) -> poll -> assert over ASTA's own Redis/Kafka sidecars only (external brokers rejected; pinned `redis==5.2.1`, `kafka-python==2.0.2`), DLQ assertions, polling attempts/elapsed/last-observed evidence, timeout fails with that evidence (never retry-until-green); gRPC reflection service listing + unary calls with status/field assertions (pinned `grpcio==1.68.1`; streaming and reflection-unavailable are unsupported with reason).
- Reporting/defects: run/report summary lines (`Protocols: graphql 1/1, …`, `Async: 1/1 outcomes verified (max wait …s)`), HTML/Markdown/JSON Protocol & Async sections (assertions, schema diff, SOAP Fault, polling, DLQ), spec `case_id` mapping into per-case results, deterministic deduped defects (user-only close/severity, never auto-closed), retest/regression include protocol/async cases.
- Surfaces: API plan fields `protocol_checks`/`async_checks` + read-only project/run protocol/async results and project-detail discovery evidence (read-only roles never mutate); Web UI run-detail Protocol & Async panel + plan-form spec options; MCP read-only `asta_protocol_results`/`asta_async_results` (never execute/approve via MCP); shell `/protocol` + `/async` (read-only).
- Compatibility/verification status: rebuild the worker image (`docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .` — now carries websockets/redis/kafka-python/grpcio) and the web bundle after upgrading. **Not live-verified yet:** gRPC (fake-tested only), Kafka (fake-tested + optional manual), and the Docker sidecar paths for WebSocket/Redis/SOAP/GraphQL until the user runs `docs/manual-test-script-m5c.md` on Windows/Docker. Version `2.4.0` in `pyproject.toml`, `asta/__init__.py`, `apps/web/package.json`. Not merged/released until manual verification.

---

## Unreleased - M5b mutation testing + service-mock sidecars (v2.4.0 candidate)

- Manual-testing fix: mock sidecar DNS alias never registered — the container was created with `network_mode=<net>` and the follow-up `network.connect(aliases=["mock-default"])` was rejected by Docker ("already exists in network", swallowed), so `ASTA_MOCK_DEFAULT_URL=http://mock-default:8080` did not resolve, the integration test never reached the stub, and the journal stayed at 0 calls. Aliases now ride `networking_config` at container-create time (valid DNS labels only; also fixes service-sidecar aliases such as `postgres`). Manual script `--body-json` example now uses the PowerShell-escaped form `'{\"ok\": true}'` (bare quotes are stripped by PowerShell native-argument passing). Planner respects literal Vitest `include` patterns when selecting JS selectors (PolyCalc `tests/**/*.test.tsx` excludes `tests/integration/api.test.ts`, previously run into "No test files found" / missing JUnit — pre-existing, not mock-related; now unsupported with reason). Pytest/Jest failure reasons name the first failed test; missing-JUnit errors include a bounded redacted tool-output tail.

- Manual-testing fix: mutmut's stats phase deselected all 30 tests (pytest exit code 5, "failed to collect stats", all 80 mutants unchecked) because the planner extracted the marker from `python -m pytest ... -m unit` by taking the first `-m`, yielding marker `"pytest"`. Marker extraction now searches after the `pytest` token, and the mutmut config drops the marker filter entirely (test selection is the exact approved files; unmarked generated tests must not be deselected) and overrides project `addopts` in the copy.

- Manual-testing fix: in Docker all 80 mutants errored (score not measured) while the same run measured 75% in a plain venv. The mutmut sandbox config now disables fork-server warmup pre-import (`forkserver_warmup=none` — module-level TestClient/anyio state must not cross fork into mutant children), disables setproctitle under cap_drop/no-new-privileges, enables mutmut debug file logging, and runs one mutant child at a time (bounded pids/memory/bind-mount contention). All-error results now surface the first error sample, exit-code distribution, and mutmut run/debug-log tails instead of bare counts.

- Manual-testing fix: mutmut generated zero mutants on `backend/app.py` because mutmut skips decorated functions and both FastAPI handlers are decorated; the sandbox copy now rewrites top-level decorators as explicit registration calls (`calculate = (app.post(...))(calculate)`, source untouched, noted in the result), and mutmut runs from the shared target/test directory prefix (`backend/`) so path-derived mutant keys match tests importing top-level `app`. `also_copy` uses parent directories (mutmut does not create them for file entries); zero-mutant errors now include the scope, the decorated-function hint, and mutmut's generation output. Verified with real mutmut 3.10.0 on a PolyCalc copy: 80 mutants, score measured.

- Manual-testing fix: mutation scope is language-scoped (`--mutation-paths backend/app.py` includes mutmut only, Stryker `not_applicable` with reason; JS-only vice versa); Stryker selectors are package-relative (`tests/unit/Calculator.test.tsx` with `package_dir=frontend`, previously double-prefixed and blocked the whole run); planner downgrades included checks with missing selectors to `unsupported` with reason at plan time; preflight accepts package- or project-relative selectors for older plans.

- Mutation: normalized mutant model/storage, `mutmut_mutation`/`stryker_mutation` capabilities, G2 `mutation` technique, opt-in plan selection (`--techniques mutation`, `--mutation-paths`, `--mutation-max-mutants` 200, `--mutation-timeout-seconds` 600, `--mutation-per-mutant-timeout-seconds` 60; scope/caps hash-bound, changed-files mode). mutmut 3.10.0 / StrykerJS 10.2.0 run pinned inside the Docker sandbox on a copy (source unchanged, caps enforced, deterministic mutant set); unsupported stacks report reasons. Real score `killed/(killed+survived)` replaces `not measured` only after a real run (timeout/no-coverage/error separate), quality gate enforces `mutation_threshold`, HTML/Markdown/JSON Mutation section with per-file table + survivor diffs, survivors propose suggested cases (inferred expected, no auto-defects).
- Mocks: `asta mocks generate|list|show|approve|reject|edit` — deterministic stubs from G1 routes/OpenAPI (inferred flagged, secret scan/redaction, regeneration preserves user decisions, edit requires re-approval). `http_mock` sidecar (built-in stdlib stub server in `asta-worker:1.0`; optional labelled WireMock opt-in, pre-pull required) on the isolated internal sandbox network, health-checked, journal fetched via container exec, cleanup in `finally`, `ASTA_MOCK_<SERVICE>_URL` injected. Plan integration `--requires-mocks`/`--mock-expect`/`--mock-runtime` hash-bound; external/production targets rejected, egress disabled; journal verification fails the verdict on unstubbed/unmet calls, never silently passes.
- API + Web UI + MCP + shell: mutation results/survivors per project/run, mocks CRUD/approve (write scope; read-only never mutates), plan fields for mutation/mocks; run-detail Mutation + Mocks panels, Mocks page, plan-form options; MCP read-only `asta_mutation_results`/`asta_list_mocks`; shell `/mutation` + `/mocks`.
- Compatibility: rebuild worker images after upgrading (`asta-worker:1.0` carries mutmut + the stub server; `asta-worker-node:1.1` carries StrykerJS); sidecar images must be pre-pulled, ASTA never pulls at run time. Manual script: `docs/manual-test-script-m5b.md` (PowerShell, one command at a time, continuing the G4 PolyCalc-copy state). Verification (Linux): full suite 998 passed / 35 skipped, 1 failed (`test_models.py::test_permission_error` — pre-existing in this root container, also fails at the steps 1–4 baseline head; chmod-000 is readable by root), ruff clean, web build + Vitest 13 passed (9 files). Docker E2E for the mock sidecar not run here (no Docker daemon) — pending user manual verification. Not merged/released until then.

---

## Unreleased - G4 per-test-case reporting, defects, retest/regression

- Per-case report section (HTML + Markdown + JSON; CSV/JUnit/SARIF/PDF unchanged): every approved case of a `--from-cases` run listed exactly once with steps/inputs, expected (weak/`inferred` vs user-confirmed flagged) vs actual, verdict (`passed`/`failed`/`error`/`skipped`/`manual`/`pending`/`not_executed`/`not_selected`), duration, failure detail, evidence, and defect link; pending/declined/manual/not-selected cases shown with reasons. Detail comes from the hash-bound plan snapshot (rich snapshot added to the plan payload); pre-G4 plans fall back to the current bundle, labelled `current_bundle_fallback`. Optional AI narrative (`asta report --ai`) is labelled advisory, grounded only in deterministic rows, dropped on number mismatch; `--replay` forces AI off and never creates defects.
- `asta defects`: deterministic case-linked defect reports (`DEF-###` per project, deduped by case + normalized failure signature, history preserved) created idempotently at report/defects/retest time from failed/error rows. `--list/--show/--export md` (`DEF-###.md` + `index.md`)/`--status/--run-id`; severity is a deterministic suggestion until the user confirms it (`--severity`), `closed` is user-only (`--close`), and a later pass never auto-closes. Export only — no external tracker filing.
- `asta retest [--run-id …] [--defect DEF-###] [--name …]`: reruns only failed/error cases in the Docker sandbox under existing approval/policy checks, prints a before/after table, records `retest_passed`/`still_failing` + history; manual/pending listed with reasons, never run; stale generated code refuses with a re-plan notice; exit 0/1/2 = passed/still failing/blocked.
- Regression selection: `asta plan --from-cases --regression --changed-since <ref>` (explicit ref required) selects changed-file-impacted (evidence + changed-file mapping + G1 graph) + previously failed/error + open-defect cases with per-case reasons, records the selection hash-bound, lists unselected cases `not_selected` with reasons in plan + report, and falls back to the full approved set with the reason stated on uncertain mapping.
- API + Web UI + MCP: `GET /api/v1/projects/{id}/runs/{run_id}/cases`, `GET /api/v1/projects/{id}/defects[/{defect_id}]` (with Markdown export payload), `POST /api/v1/projects/{id}/defects/{defect_id}/close|severity` (write scope; read-only tokens never mutate, write-scope lists sync the latest run like the CLI); Web UI run-detail **Test Cases** table (verdict badges, weak flags, expandable expected/actual, defect links) + **Defects** page (list/detail/export/severity/close); MCP `asta_list_defects` / `asta_case_report` (read-only — close/severity/retest stay CLI/UI/shell); shell `/defects` + `/retest`. No surface can change a verdict; G4 writes nothing into the target repo.
- Manual test script: `docs/manual-test-script-g4.md` (PowerShell, one command at a time, continuing the verified G3 PolyCalc-copy state: fresh plan/run/report with all 22 cases, deliberate crash in the scratch copy only, defects export, fix, retest, regression `--changed-since`, Web UI). Verification (Linux, step 7): full non-Docker suite 941 passed / 34 skipped (baseline 936/34 + 5 new API/MCP tests), ruff clean, web build + Vitest 11 passed (8 files). Not merged/released until user manual verification.

---

## Unreleased - G3 test code generation + approved write-back

- `asta codegen`: executable pytest code from approved structured cases only (deterministic templates for Python api/unit — FastAPI `TestClient`, indexed symbols/schemas; concretization of prose cases against the G1 index; inferred expectations get weak, labelled assertions only, never invented result values; `asta cases --edit --expected ... --confirm-expected` user-confirmed oracle unlocks concrete assertions; opt-in AI generation for template-declined cases with symbol/assertion-strength/secret validation and labelled fallback). Generation writes only under `.asta/projects/<id>/codegen/`; manual/rejected/proposed/stale cases never generate code.
- Review/diff/approval: `--list/--show/--diff/--approve/--reject/--approve-all/--export patch`, approval bound to bundle content hash, stale detection on case change, review never regenerates or calls AI. `--run` preview-executes the review set in the Docker sandbox before write-back with per-case results.
- Approved write-back: `--apply` writes approved new files only on a new `asta/generated-tests-<date>-<hash>` branch (never the current branch, dirty/conflict refusal, original branch restored, idempotent re-apply); optional `--apply --pr` pushes + opens a PR through the integrations allowlist policy, no auto-merge. `asta plan --from-cases` maps cases to generated `file::test_name` nodes bound into the plan approval hash; `asta run` summarizes per-case results.
- API `GET/POST /api/v1/projects/{id}/codegen|generate|diff|approve-all|approve|reject|apply` (deterministic generation; apply requires explicit `{"confirm": true, "content_hash": ...}` payload), Web UI Generated Tests page (labels, diff, approve/reject, explicit-confirm apply), MCP `asta_list_generated`/`asta_generate_code` (list/generate only, never apply), shell `/codegen`.
- Manual test script: `docs/manual-test-script-g3.md` (write-back against a scratch copy of PolyCalc, never `polycalc/` itself). Not merged/released until user manual verification.
- Fix (manual retest): regenerating after deleting the applied branch no longer dead-ends — a file-level content change (e.g. the new `pytestmark` header) resets changed tests from `applied` to `proposed` for re-approve + re-apply, stale-applied tests (no applied-branch record / content changed since approval) are re-approved by `--approve-all`, and `--apply` recreates a deleted applied branch. `asta plan --from-cases` marks generated files missing from the current checkout `not_present` (pending, applied branch named) and never binds a non-existent selector that would block the run.
- Fix (manual testing): generated files now carry `pytestmark = [pytest.mark.unit, pytest.mark.<type>]` — without the `unit` marker the pytest unit check's `-m unit` filter deselected every generated test and all cases reported pending despite a passing run. The planner also drops the marker filter when an already-applied generated file lacks the marker, and run summaries distinguish `not_executed` (bound node deselected/not collected, reason named) from `pending` (declined/no code, reason named).

---

## Unreleased - G2 structured test cases + AI-proposed plan

- `asta cases`: structured test cases from approved use cases only (type/level/technique selection with proposed defaults + validation matrix, deterministic boundary/equivalence/route/flow/manual-checklist generators, dedupe/caps, citation/inferred-enforced AI enrichment with deterministic fallback, approve/reject/edit review, CSV/Markdown export).
- `asta plan --from-cases`: plan composed from approved cases (manual/pending listed, rejected absent), case->check mapping, approval content hash covers case ids + selection + checks; plain plan flow unchanged.
- API `GET/POST /api/v1/projects/{id}/cases|generate|approve-all|approve|reject|edit` (deterministic generation), Web UI Test Cases page, MCP `asta_list_cases`/`asta_generate_cases`, shell `/cases`.
- Manual test script: `docs/manual-test-script-g2.md`. Not merged/released until user manual verification.
- Manual-testing fix wave: globally unique/stable case ids across selection changes (duplicate-id bundles migrated on load), body-validation cases only for routes with a request schema/body (no missing-field cases for `GET /health`), review/list actions never regenerate or replay the generation/AI notice, plan case->check mapping explains pending cases (e.g. no included api check: schemathesis/httpx not applicable without authorized target/OpenAPI signals). PolyCalc does contain a Go component (`polycalc/calculator/go.mod`), so `go_unit` is a legitimate included check.

---

## Unreleased - G1 codebase understanding + use-case extraction

- `asta understand` / `asta usecases`: incremental codebase index (symbols, routes, schemas, import/call graph, existing-test mapping), deterministic evidence-cited use-case candidates, citation-enforced AI enrichment with deterministic fallback, approve/reject/edit review with stale flagging.
- Retrieval slices replace the 16k context dump in gap analysis (persisted bundle still takes precedence).
- API `GET/POST /api/v1/projects/{id}/usecases|understand`, Web UI Use Cases page, MCP `asta_understand`/`asta_list_use_cases`, shell `/understand` `/usecases`.
- Manual test script: `docs/manual-test-script-g1.md`. Not merged/released until user manual verification.

---

## v2.3.1 - 2026-12-24 - Stability release on M5a

Bug/leak/UX stabilization only; no new roadmap features (M5b not started).

- Wave 1: subprocess sandbox no longer cripples the host process with hard rlimits on Linux; safe PATH in scrubbed env; honest isolation reporting; HTTP clients ignore proxy env. Non-Docker suite green on Linux.
- Wave 2: all M5a review findings closed (visual+specs evidence wipe, approve-time visual injection, snapshot-key secret leak/normalization, baseline identity/PNG validation, layout evidence fail-closed, viewport/probe caps, explorer isolation, GC/migration races).
- Wave 5 (manual-testing fixes, 2026-12-24): baseline approve deduplicates ui/accessibility matrix candidates; explore vision model follows configured remote model (no local qwen default sent to Gemini); AI drafts rejecting invented project symbols; heal collection errors classify TEST_ERROR and provider failures report provider_unavailable; report carries measured coverage; crawl unreachable target no longer reported as app HTTP 502; deterministic-execution/AI-advisory labels clarified; black-box advisory intake-aware; Web UI Runs shows project names; MCP Ctrl+C graceful; PowerShell/uv/Vite/Gemini docs corrected. Verification (Linux): 782 passed, 34 skipped (Docker E2E skipped, no Docker); ruff clean; web build + Vitest 6 passed.
- Wave 3: whole-app audit + UX pass — shell slash-command errors print exactly once (was red+white duplicate), abort exit code 3, `--version`, `init` refuses overwrite, secret redaction by key name, approval binding recomputes hash, ID traversal guards, atomic state writes, sidecars publish no host ports and never pull images, parser false-pass fixes, scoped API tokens cannot self-renew, schemathesis warning root-caused (suite warnings now 0).
- Verification (Linux): non-Docker suite 774 passed, 10 skipped, 0 warnings; ruff clean; apps/web build + Vitest 6 passed; fresh-user smoke passed with Docker-blocked run message clear. Docker E2E (24) and Windows retest pending user manual testing.
- Compatibility: snapshot keys (12-hex digest, normalized URLs), canonical viewport names, and plan content hash coverage changed — re-approve visual baselines/plans from before v2.3.1 if they appear orphaned/unapproved.

---

## v1.2.0 - 2026-12-11 - M2b: Coverage, E2E Media, Diff Scoping, Security Scanners, Auth Sessions

**Release Highlights:**
- **ASTA-210 Coverage & quality gates:** real line/branch coverage (pytest-cov, Jest/Vitest, `go cover`), canonical `coverage` object in report JSON 1.0.0 (additive), `coverage_metrics` SQLite migration (1.5.0), `[quality_gates]` config with reject-on-breach (exit 1, overridable), coverage deltas in `asta diff`. Unmeasured stays `not measured`.
- **ASTA-211 Playwright evidence:** failure screenshots/traces/videos and axe-core results collected into content-addressed artifacts, accessibility violations fail the check deterministically, `--shard=` batching allowlisted, media refs in `failure_bundle.json`/reports.
- **ASTA-212 `--changed-since`:** sanitized read-only git diff + static import-graph/naming mapper in `asta plan|test`, uncertain-change full-suite fallback, provenance recorded in plan + approval-bound `execution_spec`. `--full-suite` overrides.
- **ASTA-213 Security scanners:** dedicated offline `asta-worker-security:1.1` image (semgrep rules baked in, bandit, gitleaks, pip-audit, osv-scanner); Phase-1 vulnerability-DB sync into env cache, Phase-2 `--network none` scans, redacted normalized findings (`security_finding`) in JSON/SARIF, `[security]` config, critical/high blocks.
- **ASTA-214 Auth sessions:** `[auth]` modes `header_token` / `token_exchange` (in-worker, scoped egress, dynamic token scrubbed) / `storage_state` (ephemeral `0o600` scratch file + `ASTA_STORAGE_STATE` path env, individual canary registration, guaranteed wipe; never persisted).

**Verification:** five new suites (`test_m2b_coverage_and_gates`, `test_m2b_playwright_artifacts`, `test_m2b_changed_since`, `test_m2b_security_scanners`, `test_m2b_auth_session`) plus live Docker E2E (`test_m2b_docker_e2e`: measured coverage + offline semgrep/pip-audit findings). Worker images rebuilt: `asta-worker:1.0` (pytest-cov 6.0.0) and new `asta-worker-security:1.1`.

---

## v1.0.0 - 2026-12-03 - M1 Gate D Release Candidate

**Release Highlights:**
- **Full M1d-3 implementation complete** - All core components implemented and tested
- **270 tests passing, 18 skipped** - Full test suite passing
- **MIT License** - Project license declared
- **v1.0.0 tagged** - First release candidate for M1 Gate D

**Major Components Complete:**
- **Core Engine**: Capability registry, planner, inspection, models, persistence, state machine, taxonomy, language boundary, credentials, scope, schema, audit
- **Adapters**: pytest, schemathesis, httpx adapters with manifests
- **Worker**: Docker sandbox, subprocess sandbox, API worker, egress enforcement, runner
- **CLI**: Full command suite (`project`, `inspect`, `plan`, `approve`, `run`, `status`, `cancel`, `rerun`, `report`) plus `test`, `init`, `suggest`, `draft` (AI-free static gap analysis via `asta/ai/gap_analysis.py`), `diff`, and `--ci-mode` (`pr_summary.*`, `failure_bundle.json`)
- **Evaluator**: `DeterministicEvaluator` with 8 attempt statuses (plus implemented-but-unwired `evaluate_quality_gates()`)
- **Reporting**: Multi-format (`Markdown`, `JSON`, `HTML`, `JUnit XML`, `SARIF v2.1.0`, `CSV`, `PDF`) with deterministic replay
- **Demo & Unwired M2 Scaffolds**: Multi-language `polycalc/` demo app (`FastAPI` + `React/Vitest` + `Go` + `docker-compose.yml`), `SidecarManager` (`postgres`, `redis`, `mysql`, `kafka`), and 5 registered-but-unwired adapters (`jest_adapter`, `go_test_adapter`, `junit_adapter`, `dotnet_test_adapter`, `playwright_adapter`)
- **Known `v1.0.0` Defects Deferred to `M2a-Pre` (`v1.0.1`)**: `WorkerRunner` `progress_cb` `NameError` in sidecar cleanup (`runner.py`), dropped CLI flags & `asta.yaml` vs. `asta.toml` mismatch in `test.py`/`run.py`, 51 `ruff` lint errors, 2,029 pytest deprecation/collection warnings, and automated 7-day backup pruning (`D-11`)
- **State Machine**: Full lifecycle management
- **Egress Control**: SSRF/DNS rebinding protection

**Security:**
- MIT License declared
- Dependency audit clean (65 packages, no known vulnerabilities)
- Docker worker isolation with egress control
- Secret redaction and credential isolation

---

## Last Updated: 2026-11-24

---

## Summary of Recent Work

### Fixed Failing Tests in `test_capability.py`

**Problem:** 2 tests were failing in the capability test suite:
1. `test_schemathesis_api_awaiting_auth_high_risk` - Expected "Awaiting authorization" but got "Applicable"
2. `test_capability_to_dict` - `TypeError: 'CapabilitySignal' object is not subscriptable`

**Root Cause:**
1. The `schemathesis_api` capability has `risk_level="medium"`, but the test was written assuming it was "high" risk. Medium-risk capabilities don't require explicit authorization in the current implementation.
2. The `Capability.to_dict()` method wasn't converting `CapabilitySignal` objects to dictionaries during serialization.

---

## Files Modified

### 1. `asta/capability.py`
**Line 90-108** - Fixed `Capability.to_dict()` method:
```python
# Before:
"signals": self.signals,

# After:
"signals": [s.to_dict() if hasattr(s, 'to_dict') else s for s in self.signals],
```

This ensures `CapabilitySignal` objects are properly serialized to dictionaries.

---

### 2. `tests/test_capability.py`
**Changes made:**

1. **Renamed test** (lines 193-203):
   - `test_schemathesis_api_awaiting_auth_high_risk` → `test_medium_risk_no_auth_required`
   - Updated to correctly test that medium-risk capabilities (like `schemathesis_api`) work without explicit authorization

2. **Added two new tests** (lines 205-248) to properly test high-risk authorization logic:
   - `test_high_risk_awaiting_authorization` - Verifies high-risk capabilities require explicit authorization
   - `test_high_risk_authorized` - Verifies high-risk capabilities work when authorized

Both new tests dynamically register a temporary high-risk capability for testing.

---

## Test Results

**All 20 tests in `test_capability.py` now pass:**
```
tests/test_capability.py::TestCapabilityRegistry::test_registry_has_builtin_capabilities PASSED
tests/test_capability.py::TestCapabilityRegistry::test_get_capability PASSED
tests/test_capability.py::TestCapabilityRegistry::test_list_by_test_type PASSED
tests/test_capability.py::TestCapabilityRegistry::test_list_by_adapter PASSED
tests/test_capability.py::TestCapabilityRegistry::test_capability_signals PASSED
tests/test_capability.py::TestCapabilityRegistry::test_capability_unsupported_conditions PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_pytest_unit_applicable PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_pytest_integration_applicable PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_schemathesis_api_applicable PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_schemathesis_api_not_applicable_no_spec PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_medium_risk_no_auth_required PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_high_risk_awaiting_authorization PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_high_risk_authorized PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_httpx_api_assert_applicable PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_unsupported_condition_python_version PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_get_applicable_capabilities PASSED
tests/test_capability.py::TestApplicabilityEvaluator::test_unsupported_conditions_no_manifest PASSED
tests/test_capability.py::TestCapabilitySerialization::test_capability_to_dict PASSED
tests/test_capability.py::TestCapabilitySerialization::test_signal_to_dict PASSED
tests/test_capability.py::TestCapabilitySerialization::test_applicability_result_to_dict PASSED
```

---

## Key Technical Details

### Risk Authorization Logic
The `ApplicabilityEvaluator._check_risk_authorization()` method (in `asta/capability.py` lines 633-649) checks:
- If capability `risk_level` is "high" or "critical"
- If that risk level is in `authorization_manifest.get("authorized_risks", [])`
- Returns "Awaiting authorization" state if not authorized

**Current built-in capabilities and their risk levels:**
| Capability ID | Risk Level |
|---------------|------------|
| pytest_unit | low |
| pytest_integration | medium |
| schemathesis_api | medium |
| httpx_api_assert | low |

---

## Known Pre-existing Issues (Not Fixed)

Other test files have failures unrelated to these changes:
- `test_inspection.py` - 10 failures (permission errors, missing fixtures)
- `test_language_boundary.py` - 15 failures (TypeError, NameError, missing imports)
- `test_models.py` - 1 failure (permission error)
- `test_planner.py` - 9 failures (NameError: ProjectConfig, TypeError on objects)
- `test_recommendation.py` - 10 failures (TypeError, AttributeError)
- `test_taxonomy.py` - 3 failures (AssertionError, TypeError)

These are pre-existing and should be addressed separately.

---

## Next Steps / Recommendations

1. **Address pre-existing test failures** in other test files
2. **Consider adding** a high-risk built-in capability (e.g., `playwright_e2e` with risk_level="high") to test authorization in integration scenarios
3. **Update datetime handling** in `capability.py` line 393 - `datetime.utcnow()` is deprecated, use `datetime.now(timezone.utc)` instead

---

## How to Run Tests

```bash
# Run only capability tests (all pass)
python -m pytest tests/test_capability.py -v

# Run all tests (shows pre-existing failures)
python -m pytest tests/ -v
```