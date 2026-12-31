"""G1 steps 4-5: deterministic candidates, merge/stale, AI enrichment."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from asta.context_extractor import PageContext, PageFormInfo
from asta.understand.index import build_index
from asta.understand.models import UseCaseBundle
from asta.understand.usecases import deterministic_candidates, enrich_with_ai, merge_use_cases

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def test_candidates_from_fixture_have_citations() -> None:
    cases = deterministic_candidates(build_index(FIXTURE), project_id="proj_x")
    assert cases
    assert all(c.evidence and c.evidence[0].citation() for c in cases)
    assert all(c.id.startswith("UC-") for c in cases)
    titles = " ".join(c.title.lower() for c in cases)
    assert "pricing" in titles or "checkout" in titles


def test_candidates_routes_and_black_box_pages() -> None:
    index = build_index(REPO / "polycalc" / "backend")
    pages = [
        PageContext(
            url="http://127.0.0.1:3000/",
            title="PolyCalc",
            forms=[PageFormInfo(action="/calc", method="POST", submit_text="Calculate")],
        )
    ]
    cases = deterministic_candidates(index, pages=pages)
    assert any(c.source == "code" and c.confidence == "high" for c in cases)
    bb = [c for c in cases if c.source == "black_box"]
    assert bb and bb[0].confidence == "medium"
    assert bb[0].evidence[0].url == "http://127.0.0.1:3000/"


def test_merge_preserves_status_and_flags_stale() -> None:
    index = build_index(FIXTURE)
    first = deterministic_candidates(index)
    first[0].status = "approved"
    prev = UseCaseBundle(use_cases=first, index_hash=index.index_hash)
    evidence_file = first[0].evidence[0].file
    second = deterministic_candidates(index)
    merged = merge_use_cases(prev, second, changed_files={evidence_file} if evidence_file else set())
    assert merged[0].status == "approved"
    assert merged[0].stale is True


class _FakeLLM:
    def __init__(self, payload=None, fail=False):
        self.payload = payload
        self.fail = fail

    def generate_structured(self, **kw):
        if self.fail:
            raise RuntimeError("provider unavailable")
        # Echo one cited merge + one uncited invention (must be dropped).
        from asta.understand.usecases import _AIUseCase, _AIUseCasesPayload

        listing = kw["untrusted_context"]
        first_cand = listing.splitlines()[0].split(":")[0].strip("- ").strip()
        return SimpleNamespace(
            parsed=_AIUseCasesPayload(
                use_cases=[
                    _AIUseCase(
                        title="Merged use case",
                        goal="Do the thing",
                        flows=["Step 1"],
                        candidate_ids=[first_cand],
                    ),
                    _AIUseCase(title="Invented", candidate_ids=["cand_nope"]),
                ]
            )
        )


def test_ai_enrichment_drops_uncited_and_keeps_rest() -> None:
    candidates = deterministic_candidates(build_index(FIXTURE))
    enriched, notice = enrich_with_ai(candidates, _FakeLLM())
    assert notice is None
    assert enriched[0].title == "Merged use case"
    assert enriched[0].source == "ai_merged"
    assert all(c.title != "Invented" for c in enriched)
    assert len(enriched) >= len(candidates) - 0  # unmentioned kept


def test_ai_enrichment_failure_falls_back() -> None:
    candidates = deterministic_candidates(build_index(FIXTURE))
    enriched, notice = enrich_with_ai(candidates, _FakeLLM(fail=True))
    assert enriched == candidates
    assert notice and "deterministic" in notice


def test_ai_enrichment_uses_dedicated_task_and_untrusted_context() -> None:
    seen = {}

    class Spy(_FakeLLM):
        def generate_structured(self, **kw):
            seen.update(kw)
            return super().generate_structured(**kw)

    candidates = deterministic_candidates(build_index(FIXTURE))
    enrich_with_ai(candidates, Spy())
    assert seen["task"].value == "usecase_extract"
    assert "cand_" in seen["untrusted_context"]
    assert "cand_" not in seen["user_prompt"]
