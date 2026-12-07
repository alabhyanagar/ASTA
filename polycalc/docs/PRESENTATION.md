# ASTA Presentation Outline

## Slide Deck: Autonomous Software Testing Platform

**Duration:** 15-20 minutes  
**Audience:** Technical stakeholders, internship evaluators

---

## Slide 1: Title
**ASTA: Autonomous Software Testing Platform**  
*Local-first, deterministic, multi-language, secure*  
**Presenter:** [Name]  
**Date:** [Date]

---

## Slide 2: The Problem
**Testing Today is Broken**
- 🔴 **Fragmented** - Different tools per language (pytest, Jest, JUnit, Go test)
- 🔴 **Insecure** - Tests run with full host access, credentials in CI logs
- 🔴 **Non-deterministic** - Flaky tests, environment drift, no audit trail
- 🔴 **No Standard Evidence** - Can't compare results across languages
- 🔴 **Manual Orchestration** - Complex CI pipelines, sidecar management

---

## Slide 3: ASTA Solution
**One Platform, All Languages, Zero Trust**

| Feature | Benefit |
|---------|---------|
| **Multi-language** | Python, JS/TS, Go, Java, .NET, Rust native adapters |
| **Deterministic** | Same inputs → same verdict, no AI randomness |
| **Secure by Default** | Read-only source, no network, credential injection |
| **Full Audit Trail** | Immutable evidence, immutable decisions |
| **CI/CD Ready** | PR summaries, SARIF, JUnit XML, quality gates |

---

## Slide 4: Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                      ASTA CLI                                │
│  test │ init │ plan │ approve │ run │ report │ diff │ rerun │
└─────────────────────────┬───────────────────────────────────┘
                          │
        ┌─────────────────┼─────────────────┐
        ▼                 ▼                 ▼
┌───────────────┐ ┌───────────────┐ ┌───────────────┐
│   Adapters    │ │   Planner     │ │  Evaluator    │
│  (pytest,     │ │ (inspection,  │ │ (deterministic,│
│   Jest,       │ │  scope,       │ │  no AI)       │
│   Playwright, │ │  approvals)   │ │               │
│   Go, .NET)   │ │               │ │               │
└───────┬───────┘ └───────┬───────┘ └───────┬───────┘
        │                 │                 │
        └─────────────────┼─────────────────┘
                          ▼
              ┌───────────────────────┐
              │   Docker Worker       │
              │  (isolation,          │
              │   sidecars,           │
              │   evidence)           │
              └───────────┬───────────┘
                          │
                          ▼
              ┌───────────────────────┐
              │   Persistence         │
              │  (SQLite + artifacts) │
              └───────────────────────┘
```

---

## Slide 5: Key Features Deep Dive

### 🔐 Security by Default
- **Read-only source mount** - Tests can't modify source
- **No network by default** - Explicit egress allowlist only
- **Credential injection** - Secrets never touch disk/logs
- **Secret redaction** - Automatic in all outputs
- **Non-root containers** - Dropped capabilities, no new privileges

### ⚡ Deterministic Evaluation
- **No AI/LLM** - Pure rule-based evaluation
- **Canonical statuses** - 8 attempt statuses, 4 verdicts
- **Flaky detection** - Failure→Pass = Flaky (preserved history)
- **Quality gates** - Coverage/mutation thresholds

### 🌍 Multi-Language Native
| Language | Adapter | Evidence Format |
|----------|---------|-----------------|
| Python | pytest | JUnit XML |
| JavaScript/TS | Jest/Vitest | JUnit XML |
| Java | Maven/Gradle + JUnit 5 | JUnit XML |
| Go | go test -json | JSON |
| .NET | dotnet test | TRX XML |
| Browser | Playwright + axe-core | JUnit XML |

### 📊 Evidence & Reports
- **HTML** - Interactive, searchable, filterable
- **JUnit XML** - CI/CD standard
- **SARIF** - GitHub Code Scanning, GitLab Security
- **CSV** - QA traceability matrix
- **PDF** - Executive summary
- **Failure Bundle** - One-line reproduction

---

## Slide 6: Live Demo
*Run the demo script (DEMO_SCRIPT.md)*

---

## Slide 7: CI/CD Integration

```yaml
# .github/workflows/test.yml
- name: Run ASTA
  run: |
    asta test --ci-mode --types unit,integration,api
    asta report --format sarif,junit
  env:
    ASTA_GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

**Outputs:**
- ✅ PR comment with test summary
- ✅ SARIF upload to GitHub Code Scanning
- ✅ JUnit XML for test reporting
- ✅ Threshold-based exit codes (0=pass, 1=fail, 2=flaky, 3=blocked)

---

## Slide 8: Advanced Features

### 🔄 Diff-Based Selection
```bash
asta plan --changed-since main
asta diff run_a run_b
asta rerun --flake-check
```

### 🤖 AI Test Gap Analysis (Planned)
```bash
asta suggest      # List coverage gaps
asta draft        # Generate test drafts
```

### 🏗️ Infrastructure Sidecars
```python
from asta.worker.sidecars import create_sidecar_cluster
manager, containers = create_sidecar_cluster(["postgres", "redis", "kafka"])
# Deterministic seeds, reset hooks, health checks
```

---

## Slide 9: Project Status

| Metric | Status |
|--------|--------|
| **Tests** | 270 passed, 18 skipped |
| **Languages** | 6 adapters (Python, JS/TS, Java, Go, .NET, Browser) |
| **Report Formats** | 7 (HTML, JUnit, SARIF, CSV, PDF, Markdown, JSON) |
| **Security** | Read-only, no network, credential injection |
| **CI/CD** | GitHub Actions, GitLab CI, PR summaries, SARIF |
| **Documentation** | Complete API docs, DEMO_SCRIPT.md |

---

## Slide 10: Roadmap

| Phase | Timeline | Focus |
|-------|----------|-------|
| **v1.1** | Q1 2025 | AI gap analysis, diff-based selection |
| **v1.2** | Q2 2025 | Mutation testing integration, custom adapters SDK |
| **v1.3** | Q3 2025 | Distributed workers, remote execution |
| **v2.0** | Q4 2025 | SaaS offering, team management, compliance reports |

---

## Slide 11: Get Started

```bash
# Install
pip install asta

# Quick start
cd your-project
asta init
asta test --types unit,integration

# CI/CD
echo "asta test --ci-mode" >> .github/workflows/test.yml
```

**Links:**
- GitHub: github.com/asta/asta
- Docs: docs.asta.dev
- Issues: github.com/asta/asta/issues

---

## Slide 11: Thank You

**Questions?**

**ASTA** - Making testing deterministic, secure, and universal.

*Open source • Local-first • No AI required*