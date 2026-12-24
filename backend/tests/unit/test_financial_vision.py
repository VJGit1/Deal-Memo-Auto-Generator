import json
from types import SimpleNamespace

import pytest

from dmag import financial_vision as fv
from dmag.financial import FinancialExtractor
from dmag.schema import FinancialReviewItem

BOX = (0.0, 0.0, 400.0, 300.0)


def word(text, x, y, w=30.0):
    return {"text": text, "x0": x, "x1": x + w, "top": y, "bottom": y + 10}


def chart_words():
    # Title and unit line, then two bars: value above, period label below, same column.
    return [
        word("Revenue", 10, 5, 50), word("($", 70, 5, 10), word("in", 82, 5, 10), word("millions)", 95, 5, 50),
        word("$4.0", 100, 100), word("$5.0", 250, 60),
        word("2023", 100, 250), word("2024", 250, 250),
    ]


def locate(value="$5.0", period="2024", metric="Revenue", words=None):
    return fv.locate(fv.VisionFigure(metric_name=metric, fiscal_year=period, value=value),
                     chart_words() if words is None else words, BOX,
                     doc_name="Deck.pdf", page_number=3, digest="d" * 64)


def test_located_figure_is_anchored_to_printed_text_but_stays_unresolved():
    figure = locate()
    assert figure.validation_status == "unresolved" and figure.review_note
    assert figure.source.bbox == (250, 60, 280, 70) and figure.source.period_label_bbox == (250, 250, 280, 260)
    assert figure.source.kind == "chart" and figure.extraction_method == "vision_proposal_text_located"
    assert figure.currency == "$" and figure.scale == 1_000_000 and figure.observation_id


@pytest.mark.parametrize("kwargs, message", [
    ({"value": "$6.0"}, "not printed"),
    ({"period": "2025"}, "period label is not printed"),
    ({"metric": "EBITDA"}, "metric name is not printed"),
    ({"value": "$4.0", "period": "2024"}, "not aligned"),  # 4.0 sits over 2023, not 2024
])
def test_locate_rejects_proposals_the_page_does_not_support(kwargs, message):
    with pytest.raises(ValueError, match=message):
        locate(**kwargs)


def test_locate_rejects_ambiguous_series_and_missing_currency():
    duplicated = chart_words() + [word("$5.0", 250, 120)]  # a second identical amount above the same period
    with pytest.raises(ValueError, match="ambiguous"):
        locate(words=duplicated)
    no_currency = [w for w in chart_words() if w["text"] not in ("($",)]
    no_currency = [dict(w, text=w["text"].replace("$", "")) for w in no_currency]
    with pytest.raises(ValueError, match="No currency"):
        locate(value="5.0", words=no_currency)


class _Page:
    bbox = BOX

    def flush_cache(self):
        pass


class _Pdf:
    pages = [_Page(), _Page(), _Page()]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _setup(monkeypatch, tmp_path, reply):
    (tmp_path / "Deck.pdf").write_bytes(b"%PDF-fake")
    monkeypatch.setattr("dmag.financial_cache.FINANCIAL_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("dmag.financial.API_DELAY_SEC", 0)
    monkeypatch.setattr("pdfplumber.open", lambda path: _Pdf())
    monkeypatch.setattr(fv, "render_png", lambda page, box, dpi=200: b"png")
    monkeypatch.setattr(fv, "region_words", lambda *a, **k: chart_words())
    calls = []

    def fake(client, **kwargs):
        calls.append(kwargs["contents"])
        return SimpleNamespace(text=json.dumps({"financial_evidence": reply}))

    monkeypatch.setattr("dmag.financial.generate_content", fake)
    return calls


def _extractor(tmp_path, **kwargs):
    extractor = FinancialExtractor(object(), local_only=True, escalate=True, pdf_dir=tmp_path, **kwargs)
    extractor.review.append(FinancialReviewItem(
        document="Deck.pdf", page=3, bbox=(20, 20, 380, 280), kind="raster", reason="OCR could not read this region."))
    return extractor


def test_image_reading_sends_a_crop_keeps_only_located_figures_and_replaces_the_region(monkeypatch, tmp_path):
    good = {"metric_name": "Revenue", "fiscal_year": "2024", "value": "$5.0"}
    bad = {"metric_name": "Revenue", "fiscal_year": "2024", "value": "$9.9"}
    calls = _setup(monkeypatch, tmp_path, [good, bad])
    extractor = _extractor(tmp_path)
    figures = extractor._read_images()
    assert len(calls) == 1 and len(calls[0]) == 2 and calls[0][1].inline_data.mime_type == "image/png"
    assert [f.value for f in figures] == ["$5.0"] and figures[0].validation_status == "unresolved"
    assert extractor.review == []
    assert extractor.vision_stats["proposed"] == 2 and extractor.vision_stats["located"] == 1
    extractor._read_images()  # same region and prompt: served from the cache, no new request
    assert len(calls) == 1


def test_image_reading_keeps_region_open_when_nothing_is_located_and_respects_budget(monkeypatch, tmp_path):
    calls = _setup(monkeypatch, tmp_path, [{"metric_name": "Revenue", "fiscal_year": "2024", "value": "$9.9"}])
    extractor = _extractor(tmp_path, vision_max_calls=0)
    assert extractor._read_images() == [] and not calls and extractor.vision_stats["deferred"] == 1
    extractor = _extractor(tmp_path)
    assert extractor._read_images() == [] and len(extractor.review) == 1


def test_extract_takes_ownership_of_ingest_regions_and_resolves_them_through_images(monkeypatch, tmp_path):
    calls = _setup(monkeypatch, tmp_path, [{"metric_name": "Revenue", "fiscal_year": "2024", "value": "$5.0"}])
    region = FinancialReviewItem(document="Deck.pdf", page=3, bbox=(20, 20, 380, 280), kind="raster", reason="x")
    extractor = FinancialExtractor(object(), local_only=True, escalate=True, pdf_dir=tmp_path)
    figures = extractor.extract([], [region])
    assert len(calls) == 1 and [f.value for f in figures] == ["$5.0"]
    assert extractor.review == []

    local_only = FinancialExtractor(object(), local_only=True, escalate=False, pdf_dir=tmp_path)
    local_only.extract([], [region])
    assert len(calls) == 1 and local_only.review == [region]
