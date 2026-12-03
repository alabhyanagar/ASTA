# ASTA Compatibility and Dependency Policy

**Status:** Gate D evidence updated on 2026-12-02; formal release approval and stakeholder decisions remain open
**Sources:** [`SRS.md`](SRS.md) §§4, 6, 8, 13, 15; [`TAD.md`](TAD.md) §§7, 13, 16
**Related:** [`TAXONOMY_AND_ADAPTER_MATRIX.md`](TAXONOMY_AND_ADAPTER_MATRIX.md), [`ADR_REGISTER.md`](ADR_REGISTER.md)

## 1. Support claim rules

- Publish a verified OS/project-type/adapter support matrix for every release (`NFR-COMP-001`).
- Support is a tuple, not a broad language label: **OS/version × runtime × framework/project profile × adapter/tool version × mode**.
- Mark each combination `Supported`, `Partial`, `Unsupported`, or `Not verified`; never silently fall back to an unrelated tool or test language.
- Only adapters with manifest, applicability evidence, prerequisites, risk, limits, output mapping, supported OS/runtime, version, and license can execute.
- Tool/provider/model license review is required before distribution/hosting (`NFR-LIC-001`). Automated compliance checks must not be described as legal/regulatory certification (`NFR-COMP-002`).

## 2. Language and framework policy

The language-boundary rule is confirmed:

- White-box unit checks use the target module’s language and compatible runtime/build ecosystem unless an adapter explicitly declares supported binding.
- Black-box API/E2E/UI/performance checks may use another supported test language against an isolated running target.
- Component/integration scenarios declare white-box or black-box before language binding.
- No silent language substitution. Unsupported runtime/tool → `Unsupported`; missing resolvable prerequisite or policy → `Blocked`.

Initial target language/framework list is TBD. Python web/API and plain websites were a proposal only. The core technology proposal of Python modular monolith does not automatically imply all tested projects must be Python.

## 3. Dependency and adapter inventory requirements

Maintain a release inventory with at least:

| Field | Reason |
|---|---|
| Dependency/adapter ID and purpose | Identify application runtime vs. optional test tool. |
| Exact version and provenance | Reproduce reports and support update/rollback decisions. |
| License and redistribution terms | Required review before distribution/hosting. |
| Supported OS/runtime | Avoid unsupported execution claims. |
| Source and package integrity evidence | Record approved registry/artifact source; exact signing/SBOM policy is a pending decision. |
| Known vulnerabilities/review date | Release decision and mitigation tracking. |
| Adapter manifest/schema version | Ensure compatibility with the shared engine. |
| Commands, permissions, network needs | Prevent arbitrary commands and unintended egress. |
| Output schema/parser version | Preserve deterministic evidence mapping. |
| Limits and cleanup behavior | Enforce resource and security contracts. |

## 4. Candidate technologies recorded (not selected)

| Area | Candidate(s) | Status and required decision |
|---|---|---|
| Core | Python modular monolith | Recommended; validate packaging, target compatibility, and security. |
| CLI | Typer | Candidate; exact package/command name TBD. |
| Workflow | Persisted Python state machine; LangGraph if needs warrant | Recommendation, not selection. Define durability/idempotency first. |
| Persistence | SQLite; SQLAlchemy/Alembic optional | Proposed local baseline; migration/backup/concurrency decisions pending. |
| Artifact store | Local content-addressed files | Proposed; hash algorithm, path, deletion, backup TBD. |
| Secrets | OS keyring or selected encrypted store | Unselected; never store secret values in ordinary records. |
| Worker/sandbox | One worker per machine; Docker/rootless where supported | Proposed; must pass proof; Docker alone is not a hostile-code guarantee. |
| AI | Ollama local-first; remote OpenAI-compatible provider optional/off by default | Proposed; choose model/provider only after quality, hardware, privacy, and license review. |
| REST API | FastAPI + Pydantic | M3 candidate; auth/network/error contract unselected. |
| Web UI | React + TypeScript + Vite | M3 candidate; same core services. |
| Reports | Markdown + versioned JSON; later HTML/JUnit XML/SARIF | M1/M3 candidates; only offer validated formats. |
| Testing tools | Playwright, axe-core, Schemathesis, pytest/HTTPX, Semgrep, Bandit, Gitleaks, pip-audit, OSV-Scanner, OWASP ZAP, Locust | Candidates; exact versions, licenses, commands, platform, and output parsers unverified. |

## 5. Dependency installation and execution boundary

- Treat project dependencies, package installation hooks, compiler/build scripts, test scripts, and tool output as untrusted.
- Separate dependency installation from test execution. Installation phase may reach only approved package sources/registries and runs under isolation/resource limits.
- Execution phase has no network except approved target paths through the egress controller.
- Record lockfiles/resolved versions, tool versions, and environment identity in run evidence.
- Do not pass host-wide credentials or environment variables into adapters. Use scoped, short-lived references.
- Exact registry allowlist, cache behavior, package signing verification, SBOM format, and vulnerability response SLA remain open decisions.

## 6. M1 observed environment and dependency evidence (2026-12-02)

The following tuple was used for the M1 full-suite and live Docker acceptance. It records what was tested; it is not a broad product support claim or hostile-code containment certification.

| Dimension | Observed/tested value | Status / limitation |
|---|---|---|
| Host | Windows 11 build `10.0.26300` (`Windows-11-10.0.26300-SP0`) | Verified for this run only |
| Host Python / ASTA | CPython `3.12.6` 64-bit; ASTA `1.0.0`, editable install in `venv/` | Existing development env; disposable locked source-checkout install/uninstall also passed; no signed installer |
| Container runtime | Docker Desktop/Engine `29.8.1`, `desktop-linux`; WSL2 kernel `6.6.87.2-microsoft-standard-WSL2` | Live Gate C tests ran |
| Worker image | `asta-worker:1.0`, image ID `sha256:e70e57d96efbad1ee949ad12a7b8753d2d4c72fe4e0c6a9e3fb0cc56ee6e962b` | Built 2026-12-02; Python `3.12.16`, Debian 13.8, non-root `asta` UID 1000 |
| Verified checks | Python `pytest` unit/integration; checked OpenAPI API via Schemathesis/HTTPX | M1 vertical slices; adapter applicability and approved scope apply |
| Other OSes/languages/adapters | Linux host, macOS, Java, browser/UI, mobile, database, SAST/DAST, performance | Not verified or deferred; do not infer support |

### Dependency and license evidence

Exact locked package versions, runtime/dev/transitive roles, publisher-reported license metadata, and the advisory result are recorded in [Dependency License Inventory](DEPENDENCY_LICENSE_INVENTORY.md). On 2026-12-02, `uv audit` reported no known vulnerabilities or adverse project statuses in 65 locked dependency packages. This point-in-time scan does not audit ASTA source code or predict future advisories.

A live Windows keyring test selected `keyring.backends.Windows.WinVaultKeyring`; ASTA `CredentialResolver` wrote and read a unique temporary credential, and cleanup removed it. This validates the host round-trip on this machine. It does not settle the open keyring-scope policy or establish database encryption.

The inventory contains metadata, not legal advice or approved redistribution notices. ASTA has no root `LICENSE` file or `[project].license` declaration, so the owner must select and add an ASTA license and complete legal/redistribution review before distribution. `uv` is a standalone tool, not a locked runtime dependency; its publisher identifies MIT OR Apache-2.0 terms.

### Current repository verification

The full suite collected 288 tests: **283 passed, 5 skipped, 0 failed** on 2026-12-02 in 125.36 seconds, with 2,700 warnings. The five skips are platform-specific. Docker Gate C and E2E tests ran. Ruff passed with zero errors; `uv lock --check` resolved 66 records. The persistence suite passed 7 tests covering backup/restore, hash integrity, tamper rejection, and Windows cleanup. See [Bug Garden Benchmark Report](BUG_GARDEN_BENCHMARK_REPORT.md) and [Dependency License Inventory](DEPENDENCY_LICENSE_INVENTORY.md).

## 7. Versioning and compatibility policy to approve

Before the first stable release, select:

1. Product SemVer policy and whether pre-1.0 breaking changes are allowed.
2. Adapter manifest contract version and compatibility rules between core and adapter.
3. Report JSON `schema_version` and migration/backward-compatibility window.
4. `.testagent.yaml` schema versioning and unknown-key behavior.
5. Supported Python/runtime/OS versions and deprecation window.
6. Tool update cadence, security patch response, pinning, and rollback policy.
7. SBOM generation, package-source provenance/signature verification, vulnerability triage, and license approval process.
8. Whether optional adapters are bundled, downloaded on demand, or invoked from user-installed tools; each changes license, update, and sandbox obligations.

## 8. Release compatibility evidence

For each declared combination, retain a passing representative project fixture, negative/unsupported fixture, resource and security evidence, adapter output parser result, license review, and known limitation. If any evidence is missing, mark the combination `Not verified` or `Partial`; do not infer support from a successful compile or tool installation.
