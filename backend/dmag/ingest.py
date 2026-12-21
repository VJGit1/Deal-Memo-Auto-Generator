"""Parse diligence documents and record which source units were readable."""

import csv
import re
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

import pdfplumber
from docx import Document
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .config import RAW_DIR
from .models import DocChunk, SourceCell
from .schema import DocumentCoverage

_BLOCK_SIZE = 7_000
_PERIOD_HEADER = re.compile(r"\b(?:FY\s*)?(?:19|20)\d{2}\b", re.I)
_TABLE_PERIOD = re.compile(r"(?:FY\s*)?(?:19|20)\d{2}[AEFP]?(?:\s*(?:\(\d+\)|\[\d+\]))?", re.I)
_TABLE_UNIT = re.compile(r"\bin\s+(?:thousands|millions|billions)\b", re.I)
_TABLE_FOOTNOTE = re.compile(r"^\s*(?:\(\d+\)|\[\d+\])")


class Ingestor:
    def __init__(self, raw_dir: Path | None = None):
        self.raw_dir = RAW_DIR if raw_dir is None else raw_dir
        self.coverage: list[DocumentCoverage] = []

    def ingest(self) -> list[DocChunk]:
        """Read every supported source and keep a coverage record even on failure."""
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.coverage.clear()
        chunks = []
        readers = {
            ".pdf": ("page", self._parse_pdf),
            ".csv": ("document", self._parse_csv),
            ".xlsx": ("sheet", self._parse_excel),
            ".docx": ("document", self._parse_docx),
            ".txt": ("document", self._parse_txt),
        }
        for path in sorted(self.raw_dir.iterdir()):
            if not path.is_file():
                continue
            reader = readers.get(path.suffix.lower())
            if reader is None or path.name.lower() == "memo_template.docx":
                continue
            unit, parse = reader
            coverage = DocumentCoverage(document=path.name, unit=unit)
            self.coverage.append(coverage)
            try:
                parsed = parse(path, coverage)
            except Exception as exc:
                coverage.warnings.append(f"Could not read file ({type(exc).__name__}).")
                if not coverage.available:
                    coverage.available.append(path.name)
                coverage.unreadable.extend(
                    item for item in coverage.available if item not in coverage.unreadable
                )
                coverage.read.clear()
                continue
            chunks.extend(parsed)

        if not chunks:
            if not self.coverage:
                raise FileNotFoundError(
                    f"No documents in {self.raw_dir}. Add PDF, CSV, xlsx, docx, or txt."
                )
            names = ", ".join(entry.document for entry in self.coverage)
            raise ValueError(f"No readable text or table data in: {names}.")
        return chunks

    def _parse_pdf(self, path: Path, coverage: DocumentCoverage | None = None) -> list[DocChunk]:
        chunks = []
        coverage = coverage or DocumentCoverage(document=path.name, unit="page")
        with pdfplumber.open(path) as pdf:
            coverage.available = [str(i) for i in range(1, len(pdf.pages) + 1)]
            for page_number, page in enumerate(pdf.pages, 1):
                try:
                    parsed = _pdf_page(path.name, page_number, page, coverage)
                except Exception as exc:
                    coverage.warnings.append(
                        f"PDF page {page_number} could not be read ({type(exc).__name__})."
                    )
                    parsed = []
                finally:
                    page.close()
                (coverage.read if parsed else coverage.unreadable).append(str(page_number))
                chunks.extend(parsed)
        if coverage.unreadable:
            coverage.warnings.append("Unreadable pages may be blank, scanned, or image-only. OCR is unavailable.")
        return chunks

    def _parse_csv(self, path: Path, coverage: DocumentCoverage | None = None) -> list[DocChunk]:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            rows = []
            while True:
                start = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                rows.append(tuple(
                    SourceCell(value.strip(), address=f"row {start}, column {column}")
                    for column, value in enumerate(row, 1)
                ))
        chunks = _table_chunks(path.name, path.name, rows)
        _record_document(coverage, path.name, chunks)
        return chunks

    def _parse_excel(self, path: Path, coverage: DocumentCoverage | None = None) -> list[DocChunk]:
        chunks = []
        coverage = coverage or DocumentCoverage(document=path.name, unit="sheet")
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            coverage.available = list(workbook.sheetnames)
            for index, sheet in enumerate(workbook.worksheets, 1):
                try:
                    # Some workbook generators save incorrect sheet dimensions.
                    sheet.reset_dimensions()
                    rows = (
                        tuple(
                            SourceCell(
                                _excel_text(cell),
                                address=f"{get_column_letter(column)}{row_number}",
                            )
                            for column, cell in enumerate(row, 1)
                        )
                        for row_number, row in enumerate(sheet.iter_rows(), 1)
                    )
                    parsed = _table_chunks(
                        path.name, f"{path.name}_sheet{index}", rows, sheet=sheet.title
                    )
                except Exception as exc:
                    coverage.warnings.append(
                        f"Sheet {sheet.title} could not be read ({type(exc).__name__})."
                    )
                    parsed = []
                (coverage.read if parsed else coverage.unreadable).append(sheet.title)
                chunks.extend(parsed)
        finally:
            workbook.close()
        return chunks

    def _parse_docx(self, path: Path, coverage: DocumentCoverage | None = None) -> list[DocChunk]:
        doc = Document(path)
        chunks = _text_chunks(path.name, path.name, [p.text for p in doc.paragraphs])
        for index, table in enumerate(doc.tables, 1):
            rows = (tuple(SourceCell(cell.text.strip()) for cell in row.cells) for row in table.rows)
            chunks.extend(_table_chunks(path.name, f"{path.name}_table{index}", rows))
        _record_document(coverage, path.name, chunks)
        return chunks

    def _parse_txt(self, path: Path, coverage: DocumentCoverage | None = None) -> list[DocChunk]:
        chunks = _text_chunks(path.name, path.name, path.read_text(encoding="utf-8-sig").splitlines())
        _record_document(coverage, path.name, chunks)
        return chunks


def _record_document(coverage: DocumentCoverage | None, name: str, chunks: list[DocChunk]) -> None:
    if coverage is not None:
        coverage.available.append(name)
        (coverage.read if chunks else coverage.unreadable).append(name)


def _pdf_page(name: str, number: int, page, coverage: DocumentCoverage) -> list[DocChunk]:
    lines = page.extract_text_lines(return_chars=False)
    key = f"{name}_p{number}"
    chunks = _text_chunks(
        name, key, [line["text"] for line in lines], page=number,
        boxes=[(line["x0"], line["top"], line["x1"], line["bottom"]) for line in lines],
    )
    try:
        tables = page.find_tables()
        if not tables and len(set(_PERIOD_HEADER.findall(" ".join(line["text"] for line in lines)))) >= 2:
            # Whitespace-aligned statements often lack ruling lines.
            tables = page.find_tables({
                "vertical_strategy": "text", "horizontal_strategy": "text",
                "min_words_vertical": 3,
            })
        extracted = []
        for index, table in enumerate(tables, 1):
            matrix = table.extract()
            if not matrix or max(map(len, matrix)) < 2:
                continue
            rows = [
                tuple(
                    SourceCell((value or "").strip(), bbox=bbox)
                    for value, bbox in zip(values, row.cells)
                )
                for values, row in zip(matrix, table.rows)
            ]
            # Keep nearby currency/scale labels and footnotes attached to the table.
            above = [line["text"] for line in lines if 0 <= table.bbox[1] - line["bottom"] <= 65]
            below = [line["text"] for line in lines if 0 <= line["top"] - table.bbox[3] <= 65]
            # Borderless grids can absorb captions and split their words across cells.
            # Use the original PDF text line for unit labels and note markers.
            period_rows = [row for row in rows if sum(bool(_TABLE_PERIOD.fullmatch(c.text)) for c in row) >= 2]
            header_top = next((c.bbox[1] for row in period_rows for c in row if c.bbox), table.bbox[1])
            contextual = [
                line["text"] for line in lines
                if line["x0"] < table.bbox[2] and line["x1"] > table.bbox[0]
                and (
                    0 <= header_top - line["top"] <= 85
                    and (_TABLE_UNIT.search(line["text"]) or re.match(r"^historical\b", line["text"], re.I))
                    or table.bbox[1] <= line["top"] <= table.bbox[3] + 35
                    and _TABLE_FOOTNOTE.match(line["text"])
                )
            ]
            extracted.extend(_table_chunks(
                name, f"{key}_t{index}", rows, page=number,
                context="\n".join(dict.fromkeys(above[-5:] + contextual + below[:4])),
            ))
        chunks.extend(extracted)
    except Exception as exc:
        coverage.warnings.append(f"Table parsing failed on PDF page {number} ({type(exc).__name__}).")
    return chunks


def _excel_text(cell) -> str:
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fmt = cell.number_format or ""
        if "%" in fmt and '"%"' not in fmt and r"\%" not in fmt:
            return f"{Decimal(str(value)) * 100:f}%"
        explicit_code = re.search(r'(?i)"(USD|EUR|GBP|CAD|AUD|JPY|CHF)\s*"', fmt)
        if explicit_code:
            return f"{explicit_code[1].upper()} {value}"
        for symbol in ("$", "€", "£", "¥"):
            if symbol in fmt and not (symbol == "$" and fmt.count("$") == fmt.count("[$")):
                return f"{symbol}{value}"
    return str(value).strip()


def _text_chunks(
    name: str, key: str, lines: list[str], *, page: int = 1,
    boxes: list[tuple[float, float, float, float]] | None = None,
) -> list[DocChunk]:
    def make(start: int, end: int) -> DocChunk:
        return DocChunk(
            "\n".join(lines[start:end]), name, page, f"{key}_text{start + 1}",
            line_boxes=tuple(boxes[start:end]) if boxes else (), first_line=start + 1,
        )

    chunks = []
    start = size = 0
    for index, line in enumerate(lines):
        if index > start and size + len(line) > _BLOCK_SIZE:
            chunks.append(make(start, index))
            start = index
            size = 0
        size += len(line) + 1
    if start < len(lines):
        chunks.append(make(start, len(lines)))
    return [chunk for chunk in chunks if chunk.text.strip()]


def _table_chunks(
    name: str, key: str, rows: Iterable[tuple[SourceCell, ...]], *,
    page: int = 1, sheet: str | None = None, context: str = "",
) -> list[DocChunk]:
    def make(part: int, block: list[tuple[SourceCell, ...]]) -> DocChunk:
        return DocChunk(
            "\n".join(" | ".join(cell.text for cell in row) for row in block),
            name, page, f"{key}_rows{part}", is_table=True,
            rows=tuple(block), sheet=sheet, context=context,
        )

    chunks = []
    block: list[tuple[SourceCell, ...]] = []
    headers: list[tuple[SourceCell, ...]] = []
    size = 0
    for row in rows:
        if not any(cell.text for cell in row):
            continue
        width = len(row)
        while width and not row[width - 1].text:
            width -= 1
        row = row[:width]
        row_size = sum(len(cell.text) + 3 for cell in row)
        if block and size + row_size > _BLOCK_SIZE:
            chunks.append(make(len(chunks), block))
            # Carry real headers, including their original workbook/PDF locations.
            block = list(headers)
            size = sum(len(cell.text) + 3 for row in block for cell in row)
        block.append(row)
        size += row_size
        if any(_PERIOD_HEADER.fullmatch(cell.text) for cell in row) or len(headers) < 1:
            headers = (headers + [row])[-4:]
    if block:
        chunks.append(make(len(chunks), block))
    return chunks
