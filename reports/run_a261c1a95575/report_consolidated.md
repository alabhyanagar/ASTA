# ASTA Consolidated Test Report

- **Run ID:** `run_a261c1a95575`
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
- Plan revision/hash: 1 / 99d9bd255c2ece388dbeebbcfecf286622142cee9a6bdfcb0bcb35a33904ec01
- Approval binding: bind_32c7550a208d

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
  - Evidence `art_b6e815f2867c464a` SHA-256 `a37793d4854151b029df29bfc1381f10ca3699cef6be5ef37b4bf4aa14b47626` (verified).
  - Evidence `art_b3d97ac14f0f0ae7` SHA-256 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` (verified).
  - Evidence `art_e79fd07eaf267e2e` SHA-256 `aff13c5493552d4e41df7b572179b666e9872099d463a2539bfd4792cf0ecc6b` (verified).
  - Evidence `art_70d05aacea49da19` SHA-256 `1bf2922fd5c493e924a2c05ac803725957755ecf3669558b597b763f10716ac9` (verified).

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
