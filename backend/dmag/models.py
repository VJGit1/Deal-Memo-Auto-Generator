"""
DMAG Data Models.

Simple dataclasses for internal use.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SourceCell:
    text: str
    address: str | None = None
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class DocChunk:
    """A chunk of document text with metadata for RAG."""

    text: str
    doc_name: str
    page: int
    chunk_id: str
    is_table: bool = False
    rows: tuple[tuple[SourceCell, ...], ...] = ()
    line_boxes: tuple[tuple[float, float, float, float], ...] = ()
    first_line: int = 1
    sheet: str | None = None
    context: str = ""
    annual_statement: bool = False
    extraction_method: str = "native_pdf"
    document_digest: str | None = None
