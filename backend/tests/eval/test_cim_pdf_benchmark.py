from dmag.schema import FinancialEvidence, FinancialSource
from evals.cim_pdf_benchmark import FIXTURE_DIR, _labels, _read_json, _saved_evidence, score


def test_saved_cim_prose_citations_do_not_count_as_chart_citations():
    fixture = _read_json(FIXTURE_DIR / "labels.json")
    snapshot = _read_json(FIXTURE_DIR / "saved_run.json")
    labels = _labels(fixture)
    result = score(labels, _saved_evidence(snapshot), fixture["metric_aliases"])

    assert sum(case["expected"] for case in result.values()) == 67
    assert result["prose-endpoints"]["anchored"] == 8
    assert result["historical-revenue-bars"]["anchored"] == 0
    assert result["historical-revenue-bars"]["value_only"] == 2
    assert result["cash-flow"]["dash_controls"] == 12
    assert result["cash-flow"]["dash_false_positives"] == []


def test_chart_score_requires_citation_of_the_labeled_bar_amount():
    fixture = _read_json(FIXTURE_DIR / "labels.json")
    label = next(
        label for label in _labels(fixture)
        if label.case == "historical-revenue-bars" and label.period == "2004"
    )
    record = FinancialEvidence(
        metric_name="Net revenue", value="$300.0", fiscal_year="2004",
        source_quote="$300.0", page_number=6, doc_name="sample_CIM.pdf",
        currency="$", scale=1_000_000, reporting_status="historical",
        source=FinancialSource(
            chunk_id="chart", period_label="2004", bbox=(220.2, 247.5, 242.5, 255.5),
        ),
    )
    assert score([label], [record], {})[label.case]["anchored"] == 1

    record.source.bbox = (95, 252, 120, 270)
    axis_citation = score([label], [record], {})[label.case]
    assert axis_citation["anchored"] == 0
    assert axis_citation["value_only"] == 1
    assert len(axis_citation["wrong_in_region"]) == 1


def test_duplicate_or_unknown_prediction_counts_against_precision():
    fixture = _read_json(FIXTURE_DIR / "labels.json")
    snapshot = _read_json(FIXTURE_DIR / "saved_run.json")
    labels = [label for label in _labels(fixture) if label.case == "prose-endpoints"]
    first, *_ = _saved_evidence(snapshot)
    extra = first.model_copy(update={"metric_name": "Unrelated invented metric"})
    metrics = score(labels, [first, first, extra], fixture["metric_aliases"])["prose-endpoints"]
    assert (metrics["anchored"], metrics["false_positives"], metrics["false_negatives"]) == (1, 2, 7)
    assert metrics["precision"] == 1 / 3
