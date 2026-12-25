"""Parse diligence documents and record which source units were readable."""

import csv
from hashlib import file_digest
import re
from bisect import bisect_right
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pdfplumber
from docx import Document
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .config import LOCAL_FINANCIAL_EXTRACTION, RAW_DIR
from .financial_cache import cache_key
from .models import DocChunk, SourceCell
from .pdf_ocr import raster_regions, recognize_region
from .schema import DocumentCoverage, FinancialReviewItem

_BLOCK_SIZE = 7_000
_PERIOD_HEADER = re.compile(r"\b(?:FY\s*)?(?:19|20)\d{2}\b", re.I)
_TABLE_PERIOD = re.compile(r"(?:FY\s*)?(?:19|20)\d{2}[AEFP]?(?:\s*(?:\(\d+\)|\[\d+\]))?", re.I)
_TABLE_UNIT = re.compile(r"\bin\s+(?:thousands|millions|billions)\b", re.I)
_TABLE_FOOTNOTE = re.compile(r"^\s*(?:\(\d+\)|\[\d+\])")
_ANNUAL_HEADING = re.compile(r"^years?\s+ended\s+[a-z]+\s+\d{1,2},?$", re.I)
_STATEMENT_AMOUNT = re.compile(r"\(?\s*[+−-]?\s*[$€£¥]?\s*\d[\d,]*(?:\.\d+)?\s*\)?")


class Ingestor:
    def __init__(self, raw_dir: Path | None = None, *, local_finance: bool = LOCAL_FINANCIAL_EXTRACTION):
        self.raw_dir = RAW_DIR if raw_dir is None else raw_dir
        self.coverage: list[DocumentCoverage] = []
        self.financial_review: list[FinancialReviewItem] = []
        self.local_finance = local_finance

    def ingest(self) -> list[DocChunk]:
        """Read every supported source and keep a coverage record even on failure."""
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.coverage.clear()
        self.financial_review.clear()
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
            if self.local_finance and self.financial_review:
                return [DocChunk("No readable source text. Inspect the unresolved regions.", "DMAG", 1, "unreadable-source")]
            if not self.coverage:
                raise FileNotFoundError(
                    f"No documents in {self.raw_dir}. Add PDF, CSV, xlsx, docx, or txt."
                )
            names = ", ".join(entry.document for entry in self.coverage)
            raise ValueError(f"No readable text or table data in: {names}.")
        return chunks

    def _parse_pdf(self, path: Path, coverage: DocumentCoverage | None = None, *, page_numbers=None) -> list[DocChunk]:
        chunks = []
        coverage = coverage or DocumentCoverage(document=path.name, unit="page")
        digest = None
        budget = 12
        if self.local_finance:
            with path.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
        with pdfplumber.open(path) as pdf:
            selected = range(1, len(pdf.pages) + 1) if page_numbers is None else page_numbers
            coverage.available = [str(i) for i in selected]
            for page_number in selected:
                page = pdf.pages[page_number - 1]
                try:
                    lines = page.extract_text_lines(return_chars=False) if digest else None
                    parsed = _pdf_page(path.name, page_number, page, coverage, lines=lines)
                    if digest is not None:
                        for index, box in enumerate(raster_regions(page, lines), 1):
                            if budget == 0:
                                self._region_issue(path.name, digest, page_number, box, "raster",
                                                   "Local OCR region budget reached.")
                                continue
                            budget -= 1
                            recognized = recognize_region(page, box, digest, page_number)
                            if not recognized or not recognized["lines"]:
                                self._region_issue(path.name, digest, page_number, box, "raster",
                                                   "Local OCR was unavailable or could not read this region reliably.")
                                continue
                            ocr_lines = recognized["lines"]
                            key = f"{path.name}_p{page_number}_ocr{index}"
                            table, used = _annual_pdf_statement(
                                path.name, key, page_number,
                                SimpleNamespace(extract_words=lambda: recognized["words"]), ocr_lines,
                            )
                            recognized_chunks = table + _text_chunks(
                                path.name, key, ["" if n in used else line["text"] for n, line in enumerate(ocr_lines)],
                                page=page_number,
                                boxes=[(line["x0"], line["top"], line["x1"], line["bottom"]) for line in ocr_lines],
                            )
                            for chunk in recognized_chunks:
                                chunk.extraction_method = "tesseract"
                            parsed.extend(recognized_chunks)
                            if not table:
                                self._region_issue(path.name, digest, page_number, box, "raster",
                                                   "OCR read text here, but did not verify a table or chart layout.")
                        for chunk in parsed:
                            chunk.document_digest = digest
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
            coverage.warnings.append(
                "Unreadable pages may be blank, scanned, or image-only."
                if self.local_finance else "Unreadable pages may be blank, scanned, or image-only. OCR is unavailable."
            )
        return chunks

    def _region_issue(self, document, digest, page, box, kind, reason) -> None:
        self.financial_review.append(FinancialReviewItem(
            document=document, page=page, bbox=box, kind=kind, reason=reason,
            region_id=cache_key("review-region", digest, page, box, kind)[:24],
        ))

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


def _pdf_page(name: str, number: int, page, coverage: DocumentCoverage, *, lines=None) -> list[DocChunk]:
    if lines is None:
        lines = page.extract_text_lines(return_chars=False)
    key = f"{name}_p{number}"
    extracted = []
    table_lines: set[int] = set()
    try:
        tables = page.find_tables()
        text_strategy = False
        if not tables:
            extracted, table_lines = _annual_pdf_statement(name, key, number, page, lines)
        if (
            not tables and not extracted
            and len(set(_PERIOD_HEADER.findall(" ".join(line["text"] for line in lines)))) >= 2
        ):
            # Whitespace-aligned statements often lack ruling lines.
            tables = page.find_tables({
                "vertical_strategy": "text", "horizontal_strategy": "text",
                "min_words_vertical": 3,
            })
            text_strategy = bool(tables)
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
            if text_strategy and _prose_grid(rows, table.bbox, getattr(page, "bbox", None)):
                continue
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
    except Exception as exc:
        coverage.warnings.append(f"Table parsing failed on PDF page {number} ({type(exc).__name__}).")
    chunks = _text_chunks(
        name, key, ["" if index in table_lines else line["text"] for index, line in enumerate(lines)], page=number,
        boxes=[(line["x0"], line["top"], line["x1"], line["bottom"]) for line in lines],
    )
    return chunks + extracted


def _prose_grid(rows, table_bbox, page_bbox) -> bool:
    """Drop text-strategy grids that reconstructed a page of sentences, not a table."""
    populated = [cell.text for row in rows for cell in row if cell.text]
    if not populated:
        return True
    long_cells = sum(1 for text in populated if len(text.split()) >= 8)
    if long_cells / len(populated) > 0.4:
        return True
    if page_bbox and table_bbox:
        page_height = page_bbox[3] - page_bbox[1]
        if page_height > 0 and (table_bbox[3] - table_bbox[1]) > 0.8 * page_height and len(rows) > 12:
            return True
    return False


def _annual_pdf_statement(
    name: str, key: str, number: int, page, lines: list[dict],
) -> tuple[list[DocChunk], set[int]]:
    """Recover a borderless annual statement from its printed year-column positions."""
    for index, line in enumerate(lines[1:], 1):
        if not _ANNUAL_HEADING.fullmatch(lines[index - 1]["text"].strip()):
            continue
        periods = line["text"].split()
        if len(periods) < 3 or not all(_TABLE_PERIOD.fullmatch(period) for period in periods):
            continue
        words = page.extract_words()

        def on_line(line: dict) -> list[dict]:
            return [word for word in words if line["top"] <= (word["top"] + word["bottom"]) / 2 <= line["bottom"]]

        def cell(words: list[dict]) -> SourceCell:
            if not words:
                return SourceCell("")
            return SourceCell(" ".join(word["text"] for word in words), bbox=(
                min(word["x0"] for word in words), min(word["top"] for word in words),
                max(word["x1"] for word in words), max(word["bottom"] for word in words),
            ))

        header = on_line(line)
        if [word["text"] for word in header] != periods:
            continue
        centers = [(word["x0"] + word["x1"]) / 2 for word in header]
        if any(right - left < 15 for left, right in zip(centers, centers[1:])):
            continue
        boundaries = [centers[0] - (centers[1] - centers[0]) / 2]
        boundaries.extend((left + right) / 2 for left, right in zip(centers, centers[1:]))
        right_edge = centers[-1] + (centers[-1] - centers[-2]) / 2
        rows = [(SourceCell(""), *(cell([word]) for word in header))]
        covered = {index}
        end = index
        for row_index in range(index + 1, len(lines)):
            row_line = lines[row_index]
            if row_line["top"] - lines[row_index - 1]["bottom"] > 30:
                break
            if _TABLE_FOOTNOTE.match(row_line["text"]):
                break
            columns: list[list[dict]] = [[] for _ in range(len(periods) + 1)]
            for word in on_line(row_line):
                center = (word["x0"] + word["x1"]) / 2
                if center > right_edge:
                    break
                column = bisect_right(boundaries, center)
                columns[column].append(word)
            else:
                cells = tuple(cell(column) for column in columns)
                if not cells[0].text or not re.search(r"[a-z]", cells[0].text, re.I):
                    continue
                amounts = [bool(_STATEMENT_AMOUNT.fullmatch(c.text)) for c in cells[1:]]
                # A row with one value is still a financial row if all of
                # the other year columns have visibly printed dash marks.
                missing = {"-", "–", "—", "�"}
                sparse = sum(amounts) == 1 and all(
                    is_amount or c.text in missing for is_amount, c in zip(amounts, cells[1:])
                )
                if (sum(amounts) >= 2 or sparse) and all(
                    is_amount or c.text in missing | {""}
                    for is_amount, c in zip(amounts, cells[1:])
                ):
                    rows.append(cells)
                    covered.add(row_index)
                    end = row_index
        if len(rows) >= 3:
            context = "\n".join(
                source_line["text"] for source_line in lines[max(0, index - 5):index]
            )
            footnotes = [
                source_line["text"] for source_line in lines[end + 1:]
                if _TABLE_FOOTNOTE.match(source_line["text"])
            ]
            return _table_chunks(
                name, f"{key}_annual", rows, page=number, context="\n".join([context, *footnotes]),
                annual_statement=True,
            ), covered
    return [], set()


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
    page: int = 1, sheet: str | None = None, context: str = "", annual_statement: bool = False,
) -> list[DocChunk]:
    def make(part: int, block: list[tuple[SourceCell, ...]]) -> DocChunk:
        return DocChunk(
            "\n".join(" | ".join(cell.text for cell in row) for row in block),
            name, page, f"{key}_rows{part}", is_table=True,
            rows=tuple(block), sheet=sheet, context=context, annual_statement=annual_statement,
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
