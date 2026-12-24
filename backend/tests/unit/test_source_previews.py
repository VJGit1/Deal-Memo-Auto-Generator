from io import BytesIO
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from api import main
from dmag.financial import FinancialExtractor
from dmag.financial_source import ProposedFigure, verify_figure
from dmag.ingest import Ingestor
from dmag.schema import FinancialEvidence, FinancialReviewItem, FinancialSource, MemoOutput, MemoSection
from dmag.source_preview import capture_source_previews


def _make_pdf(path, content=b"BT /F1 18 Tf 40 145 Td (FY2024 Revenue was $82.4M.) Tj ET"):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 340 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(pdf)


def test_same_page_has_one_image_and_distinct_source_coordinates(tmp_path):
    source_file = tmp_path / "synthetic.pdf"
    _make_pdf(source_file)
    block, = Ingestor(tmp_path).ingest()
    prose = verify_figure(ProposedFigure(
        chunk_id=block.chunk_id, row=1, metric_name="Revenue", value="$82.4M",
        fiscal_year="FY2024", quote="FY2024 Revenue was $82.4M.",
    ), block)
    cell = FinancialEvidence(
        metric_name="Net revenue", value="82.4", fiscal_year="FY2024",
        source_quote="Net revenue | 82.4", page_number=1, doc_name=source_file.name,
        source=FinancialSource(
            chunk_id="synthetic_table", period_label="FY2024", bbox=(160, 75, 200, 100),
            row_label_bbox=(40, 75, 110, 100), period_label_bbox=(160, 45, 200, 70),
        ),
    )
    memo = MemoOutput(company_name="Synthetic", sections=[MemoSection(
        title="Financials", content="", confidence_score=1, financial_evidence=[prose, cell],
    )])
    pages = {}
    previews = capture_source_previews(tmp_path, memo, pages.__setitem__)

    assert list(pages) == [0]
    with Image.open(BytesIO(pages[0])) as image:
        assert image.format == "PNG"
        assert image.size == (680, 400)
    prose_mark, = previews[0]["highlights"]
    assert prose_mark["kind"] == "value"
    assert prose_mark["box"][0] > prose.source.bbox[0] / 340
    assert previews[1]["page_id"] == previews[0]["page_id"]
    assert [item["kind"] for item in previews[1]["highlights"]] == ["value", "row", "period"]
    assert previews[1]["highlights"][0]["box"] == pytest.approx((160 / 340, 75 / 200, 200 / 340, 100 / 200))


def test_unresolved_region_has_clickable_preview_without_any_verified_figures(tmp_path):
    _make_pdf(tmp_path / "chart.pdf")
    memo = MemoOutput(company_name="Synthetic", sections=[], financial_review=[FinancialReviewItem(
        document="chart.pdf", page=1, reason="Unresolved chart", region_id="chart-region",
        bbox=(38, 25, 300, 74), kind="chart",
    )])
    images = {}
    previews = capture_source_previews(tmp_path, memo, images.__setitem__)
    preview = previews["chart-region"]
    assert preview["page_id"] in images
    assert preview["highlights"][0]["kind"] == "region"


def test_source_page_route_only_serves_pages_listed_for_completed_job(monkeypatch):
    job = SimpleNamespace(status="complete", result={"source_previews": {"0": {"page_id": 2}}})
    monkeypatch.setattr(main, "get_job", lambda job_id: job if job_id == "own-job" else None)
    reads = []

    def load(job_id, page_id):
        reads.append((job_id, page_id))
        return b"png-preview"

    monkeypatch.setattr(main, "load_source_page", load)
    client = TestClient(main.app)
    path = "/api/pipeline/own-job/source-page/2"
    rendered = client.get(path)
    assert rendered.status_code == 200
    assert rendered.headers["content-type"] == "image/png"
    assert rendered.headers["cache-control"] == "private, no-store"
    assert client.get("/api/pipeline/own-job/source-page/3").status_code == 404
    assert client.get("/api/pipeline/missing-job/source-page/2").status_code == 404
    job.status = "running"
    assert client.get(path).status_code == 404
    assert reads == [("own-job", 2)]

    job.status = "complete"
    monkeypatch.setattr(main, "load_source_page", lambda *_: None)
    assert client.get(path).status_code == 404


def test_vector_chart_preserves_printed_text_without_assigning_values_to_bars(tmp_path, monkeypatch):
    path = tmp_path / "chart.pdf"
    _make_pdf(path, rb"""
        BT /F1 11 Tf 35 167 Td (Historical EBITDA) Tj ET
        BT /F1 9 Tf 150 167 Td (\($ in millions\)) Tj ET
        0 0.47 0.84 rg
        70 50 20 45 re f 115 50 20 55 re f 160 50 20 60 re f
        0 0 0 rg
        BT /F1 8 Tf 68 98 Td ($20.0) Tj ET
        BT /F1 8 Tf 113 108 Td ($25.2) Tj ET
        BT /F1 8 Tf 32 110 Td ($100.0) Tj ET
        BT /F1 8 Tf 71 38 Td (2022) Tj ET
        BT /F1 8 Tf 116 38 Td (2023) Tj ET
        BT /F1 8 Tf 161 38 Td (2024) Tj ET
    """)
    requests = []

    def no_proposals(client, **kwargs):
        requests.append(kwargs["contents"])
        return SimpleNamespace(text='{"financial_evidence": []}')

    monkeypatch.setattr("dmag.financial.generate_content", no_proposals)
    chunks = Ingestor(tmp_path).ingest()
    assert any("$20.0" in chunk.text and "$25.2" in chunk.text for chunk in chunks)
    assert FinancialExtractor(None).extract(chunks) == []
    assert requests
