from types import SimpleNamespace

from dmag.financial_source import ProposedFigure, normalized_figure, verify_figure
from dmag.ingest import _pdf_page
from dmag.schema import DocumentCoverage


def test_pdf_units_and_period_specific_notes_survive_split_table_cells():
    text = [
        (45, "Historical Operating Results"),
        (55, "($ in millions)"),
        (70, "FY2024 FY2025E(2)"),
        (90, "Operating income 15.5 17.3"),
        (115, "(2) Excludes the pending divestiture."),
    ]
    grid = [
        ["", "($ in", "million"],
        ["", "FY2024", "FY2025E(2)"],
        ["Operating income", "15.5", "17.3"],
    ]
    table = SimpleNamespace(
        bbox=(20, 40, 300, 120), extract=lambda: grid,
        rows=[SimpleNamespace(cells=[(30, y, 290, y + 6)] * 3) for y in (55, 70, 90)],
    )
    page = SimpleNamespace(
        extract_text_lines=lambda **_: [
            {"text": line, "top": y, "bottom": y + 5, "x0": 30, "x1": 290}
            for y, line in text
        ],
        find_tables=lambda: [table],
    )
    coverage = DocumentCoverage(document="statement.pdf", unit="page")
    _, block = _pdf_page("statement.pdf", 1, page, coverage)

    historical = verify_figure(ProposedFigure(
        chunk_id=block.chunk_id, row=3, column=2, metric_name="Operating income",
        value="15.5", fiscal_year="FY2024",
    ), block)
    estimated = verify_figure(ProposedFigure(
        chunk_id=block.chunk_id, row=3, column=3, metric_name="Operating income",
        value="17.3", fiscal_year="FY2025E",
    ), block)

    assert normalized_figure(historical) == 15_500_000
    assert historical.currency == "$"
    assert historical.reporting_status == "historical"
    assert "divestiture" not in historical.source.context
    assert estimated.reporting_status == "estimated"
    assert estimated.source.period_label == "FY2025E(2)"
    assert "Excludes the pending divestiture." in estimated.source.context
