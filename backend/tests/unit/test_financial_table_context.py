from types import SimpleNamespace

import pytest

from dmag.financial_source import (
    ProposedFigure, dated_prose_figures, local_financial_figures, normalized_figure,
    structured_pdf_figures, verify_figure,
)
from dmag.ingest import _prose_grid
from dmag.ingest import _pdf_page
from dmag.models import DocChunk, SourceCell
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


def test_misnumbered_cell_recovers_only_a_unique_exact_source_match():
    header = (SourceCell(""), SourceCell("FY2024"), SourceCell("FY2025"))
    row = (SourceCell("Net Revenue"), SourceCell("82.5", address="B2"), SourceCell("82.5", address="C2"))
    chunk = DocChunk("", "statement.pdf", 5, "table", rows=(header, row))
    proposal = ProposedFigure(
        chunk_id="table", row=2, column=1, metric_name="Net Revenue",
        fiscal_year="FY2024", value="82.5",
    )

    evidence = verify_figure(proposal, chunk)
    assert evidence.source.cell == "B2"
    assert evidence.source_quote == "Net Revenue | 82.5 | 82.5"

    with pytest.raises(ValueError, match="selected cell"):
        verify_figure(proposal.model_copy(update={"value": "82.6"}), chunk)
    chunk.rows += ((SourceCell("Net Revenue"), SourceCell("82.5", address="B3")),)
    with pytest.raises(ValueError, match="Multiple source cells"):
        verify_figure(proposal, chunk)


def test_explicit_year_range_extracts_only_its_paired_prose_amounts():
    chunk = DocChunk(
        "From 2001 to 2005, net revenue and EBITDA grew at annual rates\n"
        "of 7.8% and 33.6%, respectively, with revenues increasing from $242.5 million to $328.0\n"
        "million and EBITDA increasing from $28.1 million to $89.4 million.",
        "statement.pdf", 6, "page-6",
        line_boxes=((10, 10, 100, 20), (10, 25, 120, 35), (10, 40, 90, 50)),
    )
    figures = dated_prose_figures(chunk)
    assert [(figure.metric_name, figure.fiscal_year, normalized_figure(figure)) for figure in figures] == [
        ("revenues", "2001", 242_500_000), ("revenues", "2005", 328_000_000),
        ("EBITDA", "2001", 28_100_000), ("EBITDA", "2005", 89_400_000),
    ]
    assert all(figure.source.bbox == (10, 10, 120, 50) for figure in figures)

    chunk.text = "From 2001 to 2005, results rose, with revenues increasing from $242.5 to $328.0 million."
    assert dated_prose_figures(chunk) == []
    chunk.text = "From 2001 to 2005, figures rose in 2004, with EBITDA increasing from $28.1 million to $89.4 million."
    assert dated_prose_figures(chunk) == []


def test_borderless_statement_uses_printed_year_columns_and_retains_full_labels():
    text_rows = [
        [("($ in millions)", 350)],
        [("Year Ended December 31,", 300)],
        [("2004", 300), ("2005", 350), ("2006E(1)", 400)],
        [("Net income", 100), ("$20.9", 300), ("$32.0", 350), ("$25.6", 400)],
        [("Depreciation", 100), ("and amortization", 165), ("23.5", 300), ("23.3", 350), ("28.6", 400)],
        [("Other current assets", 100), ("(0.3", 300), (")", 313), ("(0.7)", 350), ("(2.5)", 400)],
        [("Sale of securities", 100), ("—", 300), ("4.2", 350), ("—", 400)],
        [("(1) Includes acquisition.", 100)],
    ]
    words = []
    lines = []
    for row_number, row in enumerate(text_rows):
        top = 50 + 12 * row_number
        line_words = [
            {"text": text, "x0": left, "x1": left + min(len(text) * 3, 30), "top": top, "bottom": top + 6}
            for text, left in row
        ]
        words.extend(line_words)
        lines.append({
            "text": " ".join(text for text, _ in row), "x0": line_words[0]["x0"],
            "x1": line_words[-1]["x1"], "top": top, "bottom": top + 6,
        })
    page = SimpleNamespace(
        extract_text_lines=lambda **_: lines, extract_words=lambda: words, find_tables=lambda: [],
    )
    coverage = DocumentCoverage(document="cash-flow.pdf", unit="page")
    prose, table = _pdf_page(coverage.document, 49, page, coverage)

    assert "Depreciation" not in prose.text
    assert table.rows[2][0].text == "Depreciation and amortization"
    assert [cell.text for cell in table.rows[0]] == ["", "2004", "2005", "2006E(1)"]
    record = verify_figure(ProposedFigure(
        chunk_id=table.chunk_id, row=3, column=4, metric_name="Depreciation and amortization",
        value="28.6", fiscal_year="2006E",
    ), table)
    assert normalized_figure(record) == 28_600_000
    assert record.reporting_status == "estimated"
    assert "Includes acquisition" in record.source.context
    assert table.rows[3][1].text == "(0.3 )"
    sparse = [figure for figure in structured_pdf_figures(table) if figure.metric_name == "Sale of securities"]
    assert [(figure.fiscal_year, normalized_figure(figure)) for figure in sparse] == [("2005", 4_200_000)]


def test_misnumbered_prose_line_requires_a_unique_verbatim_quote():
    quote = "Revenue was $10 million in 2024."
    chunk = DocChunk(f"Heading\n{quote}", "memo.pdf", 2, "prose")
    proposal = ProposedFigure(
        chunk_id=chunk.chunk_id, row=3, metric_name="Revenue", value="$10 million",
        fiscal_year="2024", quote=quote,
    )
    assert verify_figure(proposal, chunk).source.line == 2
    chunk.text = f"{quote}\n{quote}"
    with pytest.raises(ValueError, match="outside the supplied text"):
        verify_figure(proposal, chunk)


def test_metric_column_headers_use_entity_rows_and_a_unique_context_period():
    header = (SourceCell(""), SourceCell("Net revenue"), SourceCell("EBITDA"))
    stratosphere = (
        SourceCell("Stratosphere"), SourceCell("197.6", bbox=(80, 40, 90, 50)),
        SourceCell("42.3", bbox=(100, 40, 110, 50)),
    )
    chunk = DocChunk(
        "", "statement.pdf", 5, "properties",
        rows=(header, stratosphere), is_table=True, context="2006E Pro Forma ($ in millions)",
    )
    figures = local_financial_figures(chunk)
    assert [(figure.entity, figure.metric_name, normalized_figure(figure)) for figure in figures] == [
        ("Stratosphere", "Net revenue", 197_600_000),
        ("Stratosphere", "EBITDA", 42_300_000),
    ]
    assert all(figure.fiscal_year == "2006E" for figure in figures)


def test_wrapped_prose_sentence_keeps_one_amount_and_period_pair():
    chunk = DocChunk(
        "Revenue was $10 million\nin 2024.",
        "memo.pdf", 2, "prose",
        line_boxes=((10, 10, 80, 20), (10, 22, 40, 32)),
    )
    figures = local_financial_figures(chunk)
    assert [(figure.metric_name, figure.fiscal_year, normalized_figure(figure)) for figure in figures] == [
        ("Revenue", "2024", 10_000_000),
    ]


def test_text_strategy_drops_sentence_grids_but_keeps_numeric_tables():
    prose = [
        (SourceCell("The company expanded into two new markets during the year."), SourceCell("Additional commentary followed.")),
        (SourceCell("Management discussed the pipeline at length on this page."), SourceCell("No tabulated amounts appear here.")),
    ]
    assert _prose_grid(prose, (0, 0, 400, 700), (0, 0, 400, 800)) is True
    numeric = [
        (SourceCell(""), SourceCell("2023"), SourceCell("2024")),
        (SourceCell("Revenue"), SourceCell("10.0"), SourceCell("12.0")),
    ]
    assert _prose_grid(numeric, (40, 80, 300, 140), (0, 0, 400, 800)) is False
