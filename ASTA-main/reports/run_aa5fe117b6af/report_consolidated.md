# ASTA Consolidated Test Report

- **Run ID:** `run_aa5fe117b6af`
- **Project:** asta_benchmark_sample
- **Run status:** failed
- **Overall verdict:** **Failures found**
- **Quality disposition:** Rejected
- **Report schema:** 1.0.0
- **Tested scope:** unit, integration
- **Authorized targets:** local

> Results apply only to the checks and scope recorded in this report. They do not certify the software as bug-free, secure, or release-ready.

## Provenance

- Source: D:\asta_benchmark_sample
- Source hash before: 86c9108816f6b24f8a13f60a2ac1c0c60bd27997662a103fa1a2d0f53e478185
- Source hash after: 86c9108816f6b24f8a13f60a2ac1c0c60bd27997662a103fa1a2d0f53e478185
- Plan revision/hash: 2 / 3bf3ca07f5b6d6f049a5c3e0ddc08162da156ae2f14af49399ad5225b240b8fa
- Approval binding: bind_dbe1e288ed13

## Final check status counts (used for the run verdict)

| Status | Count |
|---|---:|
| Passed | 0 |
| Failed | 1 |
| Flaky | 0 |
| Skipped | 0 |
| Blocked | 0 |
| Inconclusive | 0 |
| Unsupported | 0 |
| Error | 0 |

## Recorded attempt counts

| Attempt status | Count |
|---|---:|
| Passed | 0 |
| Failed | 1 |
| Flaky | 0 |
| Skipped | 0 |
| Blocked | 0 |
| Inconclusive | 0 |
| Unsupported | 0 |
| Error | 0 |

## Non-executed dispositions

- **Pending:** not represented in run snapshot
- **Declined:** httpx_api_assert, schemathesis_api
- **Unsupported:** not represented in run snapshot
- **Not applicable:** not represented in run snapshot
- **Blocked:** not represented in run snapshot
- **Awaiting authorization:** not represented in run snapshot

## Checks

- **Check(test_level=unit)** — Failed: 2 test failure(s) reported
  - Evidence `art_21b77f2276d01c42` SHA-256 `65fa48cdaf58f89f3bdaf4b4ba98874d02b445e106d3165d70d39cd4df43cf95` (verified).
  - Evidence `art_34cf9fabd3dd38ca` SHA-256 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` (verified).
  - Evidence `art_29b22c9239fd5300` SHA-256 `e0dd33bc093d41ee4df855a1e08d912635447afdde45788978c7ada566c0ce94` (verified).
  - Evidence `art_d65740d017d0021d` SHA-256 `1bf2922fd5c493e924a2c05ac803725957755ecf3669558b597b763f10716ac9` (verified).

## Findings

- **Check(test_level=unit) reported Failed** (severity: unknown; test_failure). 2 test failure(s) reported

## Measurements

- Coverage: not measured
- Mutation score: not measured

## Limitations

- Excluded checks (not executed): httpx_api_assert, schemathesis_api.
- Expected versus actual behavior and reproduction commands were not fully recorded for every finding.

## Recommendations

- Review failed check evidence and confirm the expected behavior against an authoritative requirement or existing test.
