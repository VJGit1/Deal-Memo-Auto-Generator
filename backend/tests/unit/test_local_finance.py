from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api import review
from dmag.financial import FinancialExtractor
from dmag.financial_gate import financial_blockers
from dmag.models import DocChunk, SourceCell
from dmag.pdf_ocr import _words_from_tsv, raster_regions
from dmag.schema import Citation, FinancialEvidence, FinancialSource, MemoOutput, MemoSection


def test_local_financial_extractor_reuses_native_table_verification_without_provider(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Local financial extraction called Gemini")

    monkeypatch.setattr("dmag.financial.generate_content", unexpected)
    cells = (
        (SourceCell(""), SourceCell("2023"), SourceCell("2024")),
        (SourceCell("Revenue"), SourceCell("$4.0", bbox=(62, 37, 70, 45)),
         SourceCell("$5.0", bbox=(77, 37, 85, 45))),
    )
    chunk = DocChunk("", "Report.pdf", 1, "report-cell", rows=cells, is_table=True, context="($ in millions)")
    first = FinancialExtractor(None, local_only=True).extract([chunk])
    second = FinancialExtractor(None, local_only=True).extract([chunk])
    assert [(record.fiscal_year, record.normalized_value) for record in first] == [
        ("2023", "4000000.0"), ("2024", "5000000.0"),
    ]
    assert first[0].observation_id == second[0].observation_id
    assert all(record.validation_status == "verified" and record.source.bbox for record in first)


def test_financial_export_gate_cannot_be_overridden_by_section_approval(monkeypatch):
    figure = FinancialEvidence(
        metric_name="Revenue", value="$5 million", fiscal_year="2024", doc_name="Report.pdf",
        page_number=1, source_quote="Revenue was $5 million in 2024.", currency="$", scale=1_000_000,
        source=FinancialSource(chunk_id="source", period_label="2024"), validation_status="verified",
    )
    section = MemoSection(
        title="Summary", content="Revenue was $5 million in 2024.", confidence_score=1,
        citations=[Citation(doc="Report.pdf", page=1)], financial_evidence=[figure],
    )
    memo = MemoOutput(company_name="Report", sections=[section], strict_financial_validation=True)
    assert financial_blockers(memo) == {}

    job = SimpleNamespace(result={"memo": memo.model_dump()})
    state = {"sections": {"Summary": {"approved": True, "override_reason": "previous review"}}}
    monkeypatch.setattr(review, "get_memo", lambda _: memo)
    section.content = "Revenue was $6 million in 2024."
    assert financial_blockers(memo) == {"Summary": [section.content]}
    assert review.review_payload(job, state)["export_allowed"] is False
    with pytest.raises(HTTPException, match="lack verified evidence"):
        review.assert_export_allowed(job, state)
    section.content = "Revenue was $5 million in 2024."
    figure.validation_status = "rejected"
    assert not review.export_allowed(job, state)
    memo.strict_financial_validation = False
    assert review.export_allowed(job, state)


def test_ocr_maps_word_boxes_to_original_crop_and_drops_uncertain_signs():
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t10\t20\t30\t10\t99\t2024\n"
        "5\t1\t1\t1\t2\t1\t10\t50\t12\t10\t20\t(\n"
        "5\t1\t1\t1\t2\t2\t22\t50\t30\t10\t97\t50.7\n"
    )
    recognized = _words_from_tsv(tsv, (20, 40, 120, 140), 200, 200)
    word, = recognized["words"]
    assert word["text"] == "2024"
    assert (word["x0"], word["top"], word["x1"], word["bottom"]) == (25, 50, 40, 55)


def test_ocr_selects_embedded_image_without_requiring_a_financial_caption():
    page = SimpleNamespace(
        bbox=(0, 0, 600, 800),
        images=[{"x0": 30, "top": 180, "x1": 560, "bottom": 420}],
    )
    native_lines = [{"x0": 30, "top": 150, "x1": 300, "text": "Appendix A"}]
    assert raster_regions(page, native_lines) == [(30, 180, 560, 420)]

    native_lines.extend({"x0": 30, "top": top, "x1": 300, "text": "Existing text"}
                        for top in (190, 205, 220))
    assert raster_regions(page, native_lines) == []


def test_unresolved_financial_items_block_export_until_acknowledged(monkeypatch):
    from dmag.financial_gate import financial_status
    from dmag.schema import FinancialReviewItem

    section = MemoSection(title="Summary", content="Overview only.", confidence_score=1)
    memo = MemoOutput(
        company_name="Report", sections=[section],
        financial_review=[FinancialReviewItem(document="Report.pdf", page=3, reason="No period found")],
    )
    status = financial_status(memo)
    assert status["open_items"] == 1 and status["level"] == "attention"

    job = SimpleNamespace(result={"memo": memo.model_dump()})
    monkeypatch.setattr(review, "get_memo", lambda _: memo)
    state = {"sections": {"Summary": {}}}
    payload = review.review_payload(job, state)
    assert payload["export_allowed"] is False
    assert payload["export_blockers"] and payload["financial_summary"]["acknowledged"] is False
    with pytest.raises(HTTPException, match="unresolved financial items"):
        review.assert_export_allowed(job, state)

    state["financial_acknowledgment"] = {"reason": "Appendix pages", "signature": status["signature"]}
    assert review.export_allowed(job, state)

    memo.financial_review.append(FinancialReviewItem(document="Report.pdf", page=4, reason="Unreadable"))
    assert not review.export_allowed(job, state)  # a changed open set voids the acknowledgment


def _single_period_table(page=1, suffix="a"):
    cells = (
        (SourceCell(""), SourceCell("2024")),
        (SourceCell("Revenue"), SourceCell("$5.0", bbox=(77, 37, 85, 45))),
    )
    return DocChunk("", "Report.pdf", page, f"report-{suffix}", rows=cells, is_table=True, context="($ in millions)")


class _Reply:
    def __init__(self, proposals, company="Acme"):
        import json
        self.text = json.dumps({"company_name": company, "financial_evidence": proposals})


def _proposal(chunk_id, value="$5.0"):
    return {"chunk_id": chunk_id, "row": 2, "column": 2, "metric_name": "Revenue",
            "value": value, "fiscal_year": "2024", "quote": ""}


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr("dmag.financial_cache.FINANCIAL_CACHE_DIR", tmp_path)
    monkeypatch.setattr("dmag.financial.API_DELAY_SEC", 0)


def test_escalation_sends_only_unresolved_excerpts_and_accepts_source_verified_figures(monkeypatch, isolated_cache):
    resolved_chunk = _single_period_table(1, "unresolved")
    complete = DocChunk("", "Report.pdf", 2, "report-complete", rows=(
        (SourceCell(""), SourceCell("2023"), SourceCell("2024")),
        (SourceCell("Revenue"), SourceCell("$4.0", bbox=(1, 1, 2, 2)), SourceCell("$5.0", bbox=(3, 1, 4, 2))),
    ), is_table=True, context="($ in millions)")
    sent = []

    def fake(client, **kwargs):
        sent.append(kwargs["contents"])
        return _Reply([_proposal("report-unresolved")])

    monkeypatch.setattr("dmag.financial.generate_content", fake)
    extractor = FinancialExtractor(object(), local_only=True, escalate=True)
    figures = extractor.extract([complete, resolved_chunk])
    assert len(sent) == 1 and "report-complete" not in sent[0] and "report-unresolved" in sent[0]
    assert extractor.escalation["calls"] == 1 and extractor.escalation["resolved"] == 1
    gained = [f for f in figures if f.extraction_method == "model_proposal_source_verified"]
    assert len(gained) == 1 and gained[0].validation_status == "verified" and gained[0].observation_id
    assert extractor.review == []  # the region is now explained by a verified figure


def test_escalation_rejects_unverifiable_proposals_and_keeps_region_unresolved(monkeypatch, isolated_cache):
    monkeypatch.setattr("dmag.financial.generate_content",
                        lambda client, **kw: _Reply([_proposal("report-a", value="$9.9")]))
    extractor = FinancialExtractor(object(), local_only=True, escalate=True)
    assert extractor.extract([_single_period_table()]) == []
    assert len(extractor.review) == 1 and extractor.escalation["resolved"] == 0


def test_escalation_respects_call_budget_and_cache(monkeypatch, isolated_cache):
    calls = []

    def fake(client, **kwargs):
        calls.append(1)
        return _Reply([])

    monkeypatch.setattr("dmag.financial.generate_content", fake)
    big = [_single_period_table(page, f"p{page}") for page in range(1, 4)]
    for chunk in big:
        chunk.context = "x" * 12_000  # forces one excerpt per request
    extractor = FinancialExtractor(object(), local_only=True, escalate=True, max_calls=1)
    extractor.extract(big)
    assert len(calls) == 1 and extractor.escalation["deferred"] == 2
    FinancialExtractor(object(), local_only=True, escalate=True, max_calls=1).extract(big)
    assert len(calls) == 2  # the first excerpt batch was cached; only a new one used the budget


def test_local_only_never_calls_the_model_and_failures_are_not_cached(monkeypatch, isolated_cache):
    monkeypatch.setattr("dmag.financial.generate_content", lambda *a, **k: pytest.fail("called"))
    extractor = FinancialExtractor(object(), local_only=True, escalate=False)
    extractor.extract([_single_period_table()])
    assert len(extractor.review) == 1

    def boom(client, **kwargs):
        raise RuntimeError("quota")

    monkeypatch.setattr("dmag.financial.generate_content", boom)
    failing = FinancialExtractor(object(), local_only=True, escalate=True)
    failing.extract([_single_period_table()])
    assert failing.escalation["deferred"] == 1 and len(failing.review) == 1
