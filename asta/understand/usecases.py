"""Deterministic use-case candidates + AI enrichment (G1 steps 4-5).

Candidates come from routes, CLI commands, black-box pages/forms, public
service modules, and spec oracles. Every candidate carries evidence
citations. AI enrichment may merge/rename candidates but every resulting
use case must reference candidate ids; uncited claims are dropped.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asta.understand.models import CodeIndex, Evidence, UseCase, UseCaseBundle


def _humanize(name: str) -> str:
    text = re.sub(r"[_-]+", " ", name).strip()
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return text[:1].upper() + text[1:] if text else name


def _candidate_id(kind: str, key: str) -> str:
    return "cand_" + hashlib.sha256(f"{kind}:{key}".encode()).hexdigest()[:10]


def deterministic_candidates(
    index: CodeIndex,
    *,
    oracles: list[Any] | None = None,
    pages: list[Any] | None = None,
    project_id: str | None = None,
) -> list[UseCase]:
    cases: list[UseCase] = []
    seq = 0

    def add(case: UseCase) -> None:
        nonlocal seq
        seq += 1
        case.id = f"UC-{seq:03d}"
        case.project_id = project_id
        case.index_hash = index.index_hash
        cases.append(case)

    # Spec oracles first: authoritative user criteria.
    for oracle in oracles or []:
        title = str(getattr(oracle, "title", "") or "Spec requirement")
        add(
            UseCase(
                id="",
                title=_humanize(title),
                goal=str(getattr(oracle, "description", "") or title),
                flows=list(getattr(oracle, "acceptance_criteria", []) or []),
                evidence=[
                    Evidence(
                        file=str(getattr(oracle, "source_file", "") or None),
                        note=f"spec oracle {getattr(oracle, 'oracle_id', '')}",
                    )
                ],
                confidence="high",
                source="spec",
                candidate_ids=[_candidate_id("spec", title)],
            )
        )

    # Routes/endpoints.
    route_handlers: set[tuple[str, str]] = set()
    for f in index.files:
        if f.is_test:
            continue
        symbol_lines = {s.name.rsplit(".", 1)[-1]: s for s in f.symbols}
        for route in f.routes:
            route_handlers.add((f.path, route.handler))
            sym = symbol_lines.get(route.handler.rsplit(".", 1)[-1])
            title = _humanize(route.handler) if route.handler else f"{route.method} {route.path}"
            add(
                UseCase(
                    id="",
                    title=title,
                    goal=f"{route.method} {route.path} via {route.handler}",
                    flows=[f"Call {route.method} {route.path}", "Verify response"],
                    evidence=[
                        Evidence(
                            file=f.path,
                            line_start=sym.line_start if sym else None,
                            line_end=sym.line_end if sym else None,
                            symbol=route.handler,
                            route=f"{route.method} {route.path}",
                        )
                    ],
                    confidence="high",
                    source="code",
                    candidate_ids=[_candidate_id("route", f"{route.method} {route.path}")],
                )
            )

    # M5c protocol/async surfaces (evidence-cited, deterministic).
    from asta.protocols.discovery import aggregate_signals

    _seen_signal_uc: set[str] = set()
    for signal in aggregate_signals(index):
        if signal["kind"] in {
            "graphql_root_type", "grpc_method", "soap_operation",
            "redis_usage", "kafka_usage",
        }:
            continue  # detail signals; parent surface gets the use case
        key = f"{signal['group']}:{signal['kind']}:{signal['file']}:{signal['name']}"
        if key in _seen_signal_uc:
            continue
        _seen_signal_uc.add(key)
        group = signal["group"]
        label = {
            "graphql": "GraphQL API", "websocket": "WebSocket endpoint",
            "soap": "SOAP service", "grpc": "gRPC service",
            "async": "Async task",
        }.get(group, group)
        name = signal["name"] or signal["file"]
        add(
            UseCase(
                id="",
                title=f"{label}: {name}",
                goal=(
                    f"Verify the {label.lower()} {name} behaves per its "
                    "contract (protocol/async check with user-confirmed "
                    "expected values)"
                ),
                flows=[
                    f"Exercise {name} via an approved "
                    + ("async trigger/outcome" if group == "async" else f"{group} check"),
                    "Verify response/outcome against confirmed expectations",
                ],
                evidence=[
                    Evidence(
                        file=signal["file"],
                        line_start=signal["line"],
                        symbol=signal["name"] or None,
                        note=f"{signal['kind']} discovery evidence",
                    )
                ],
                confidence="high",
                source="code",
                candidate_ids=[_candidate_id("protocol", key)],
            )
        )

    # M6a mobile surfaces (evidence-cited, deterministic).
    _seen_mobile_uc: set[str] = set()
    for signal in aggregate_signals(index):
        if signal["group"] not in {"android", "ios", "mobile"}:
            continue
        if signal["kind"] in {"android_permission", "android_activity"}:
            continue  # detail signals; manifest surface gets the use case
        key = f"{signal['group']}:{signal['kind']}:{signal['file']}"
        if key in _seen_mobile_uc:
            continue
        _seen_mobile_uc.add(key)
        label = {"android": "Android app", "ios": "iOS app",
                 "mobile": "Mobile app"}[signal["group"]]
        add(
            UseCase(
                id="",
                title=f"{label}: {signal['name'] or signal['file']}",
                goal=(
                    f"Verify the {label.lower()} main user journey "
                    "(launch, tap/type, assert visible) via an approved "
                    "--mobile-check spec with user-confirmed expectations"
                ),
                flows=[
                    "Install/launch the app on an emulator (Android) or "
                    "simulator (iOS, macOS only)",
                    "Exercise the main journey and assert visible outcomes",
                ],
                evidence=[
                    Evidence(
                        file=signal["file"],
                        line_start=signal["line"],
                        symbol=signal["name"] or None,
                        note=f"{signal['kind']} discovery evidence",
                    )
                ],
                confidence="high",
                source="code",
                candidate_ids=[_candidate_id("mobile", key)],
            )
        )

    # Black-box pages/forms (observed; confidence capped at medium).
    for page in pages or []:
        url = str(getattr(page, "url", "") or "")
        if not url:
            continue
        forms = list(getattr(page, "forms", []) or [])
        title = str(getattr(page, "title", "") or "") or f"Page {url}"
        flows = [f"Open {url}"]
        for form in forms:
            submit = getattr(form, "submit_text", None)
            flows.append(f"Submit form{f' ({submit})' if submit else ''}")
        add(
            UseCase(
                id="",
                title=_humanize(title),
                goal=f"Use page {url}",
                flows=flows,
                evidence=[Evidence(url=url, note="black-box crawl observation")],
                confidence="medium",
                source="black_box",
                candidate_ids=[_candidate_id("page", url)],
            )
        )

    # CLI commands (click-style decorators / __main__ entry points).
    for f in index.files:
        if f.is_test:
            continue
        for sym in f.symbols:
            decorators = " ".join(sym.decorators)
            if "command(" in decorators or sym.name == "main" and f.path.endswith("__main__.py"):
                add(
                    UseCase(
                        id="",
                        title=f"Run {_humanize(sym.name)} command",
                        goal=sym.docstring or f"CLI entry point {sym.name}",
                        flows=[f"Invoke {sym.name}", "Verify output and exit code"],
                        evidence=[
                            Evidence(
                                file=f.path,
                                line_start=sym.line_start,
                                line_end=sym.line_end,
                                symbol=sym.name,
                            )
                        ],
                        confidence="high",
                        source="code",
                        candidate_ids=[_candidate_id("cli", f"{f.path}:{sym.name}")],
                    )
                )

    # Public service modules (clustered per module, medium confidence).
    for f in index.files:
        if f.is_test or f.language == "markdown":
            continue
        public = [
            s
            for s in f.symbols
            if not s.name.rsplit(".", 1)[-1].startswith("_")
            and (f.path, s.name) not in route_handlers
            and s.kind in {"function", "async_function"}
        ]
        if not public:
            continue
        module_name = f.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        add(
            UseCase(
                id="",
                title=f"{_humanize(module_name)} operations",
                goal="; ".join(
                    s.docstring or _humanize(s.name) for s in public[:4]
                ),
                flows=[f"Call {s.name}" for s in public[:8]],
                evidence=[
                    Evidence(
                        file=f.path,
                        line_start=s.line_start,
                        line_end=s.line_end,
                        symbol=s.name,
                    )
                    for s in public[:8]
                ],
                confidence="medium",
                source="code",
                candidate_ids=[_candidate_id("module", f.path)],
            )
        )
    return cases


def merge_use_cases(
    previous: UseCaseBundle | None,
    new_cases: list[UseCase],
    *,
    changed_files: set[str] | None = None,
) -> list[UseCase]:
    """Preserve user review state across re-extraction; flag stale evidence."""
    if previous is None:
        return new_cases
    changed = changed_files or set()
    by_candidate: dict[str, UseCase] = {}
    by_title: dict[str, UseCase] = {}
    for old in previous.use_cases:
        for cid in old.candidate_ids:
            by_candidate[cid] = old
        by_title[old.title.lower()] = old
    for case in new_cases:
        old = next(
            (by_candidate[c] for c in case.candidate_ids if c in by_candidate),
            by_title.get(case.title.lower()),
        )
        if old is None:
            continue
        case.status = old.status
        if old.status == "edited":
            case.title, case.goal, case.flows = old.title, old.goal, old.flows
            case.actor, case.preconditions = old.actor, old.preconditions
        evidence_files = {e.file for e in case.evidence if e.file}
        if case.status in {"approved", "edited"} and evidence_files & changed:
            case.stale = True
    return new_cases


# --- AI enrichment (step 5) -------------------------------------------------


class _AIUseCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    actor: str = "User"
    goal: str = ""
    flows: list[str] = Field(default_factory=list)
    alternate_flows: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    candidate_ids: list[str] = Field(default_factory=list)


class _AIUseCasesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_cases: list[_AIUseCase] = Field(default_factory=list)


def enrich_with_ai(
    candidates: list[UseCase],
    llm_client: Any,
    *,
    confirm_remote_cb: Any = None,
) -> tuple[list[UseCase], str | None]:
    """Merge/rename candidates via AI; drop anything uncited.

    Returns (use_cases, notice). On any provider failure returns the
    deterministic candidates with a clear notice — never raises.
    """
    if not candidates:
        return candidates, None
    from asta.ai.provider import AITask

    listing = "\n".join(
        f"- {c.candidate_ids[0] if c.candidate_ids else c.id}: {c.title} "
        f"({c.goal}) evidence={[e.citation() for e in c.evidence]}"
        for c in candidates
    )
    try:
        result = llm_client.generate_structured(
            task=AITask.USECASE_EXTRACT,
            system_prompt=(
                "You are a software tester extracting use cases. Merge and rename "
                "the deterministic candidates into human use cases. Every use case "
                "MUST list candidate_ids it is based on; never invent behaviour "
                "not present in the candidates."
            ),
            user_prompt=(
                "Extract use cases from these candidates. Return JSON "
                "{use_cases: [{title, actor, goal, flows, alternate_flows, "
                "preconditions, candidate_ids}]}."
            ),
            response_model=_AIUseCasesPayload,
            untrusted_context=listing,
            confirm_remote_cb=confirm_remote_cb,
        )
    except Exception as exc:
        return candidates, (
            f"AI use-case enrichment skipped ({exc}); "
            "showing deterministic candidates."
        )
    by_candidate = {
        c.candidate_ids[0]: c for c in candidates if c.candidate_ids
    }
    enriched: list[UseCase] = []
    used: set[str] = set()
    for item in result.parsed.use_cases:
        refs = [r for r in item.candidate_ids if r in by_candidate]
        if not refs:
            continue  # uncited claim: dropped, never presented as fact
        evidence: list[Evidence] = []
        for ref in refs:
            used.add(ref)
            evidence.extend(by_candidate[ref].evidence)
        base = by_candidate[refs[0]]
        enriched.append(
            UseCase(
                id=f"UC-{len(enriched) + 1:03d}",
                title=item.title,
                actor=item.actor or "User",
                goal=item.goal,
                flows=item.flows,
                alternate_flows=item.alternate_flows,
                preconditions=item.preconditions,
                evidence=evidence,
                confidence=base.confidence,
                source="ai_merged",
                candidate_ids=refs,
                project_id=base.project_id,
                index_hash=base.index_hash,
            )
        )
    if not enriched:
        return candidates, (
            "AI use-case enrichment returned no cited use cases; "
            "showing deterministic candidates."
        )
    # Candidates the AI did not mention are kept, not silently lost.
    for cand in candidates:
        if cand.candidate_ids and cand.candidate_ids[0] not in used:
            cand = cand.model_copy(deep=True)
            cand.id = f"UC-{len(enriched) + 1:03d}"
            enriched.append(cand)
    return enriched, None
