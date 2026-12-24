"""Render cited PDF pages before the original uploads are cleaned up."""

from collections import defaultdict
from collections.abc import Callable
from io import BytesIO
import logging
from math import isfinite
from pathlib import Path
from typing import Literal, TypedDict

import pdfplumber

from .schema import FinancialEvidence, FinancialReviewItem, MemoOutput

logger = logging.getLogger(__name__)
Box = tuple[float, float, float, float]


class SourceHighlight(TypedDict):
    kind: Literal["value", "passage", "row", "period", "region"]
    box: Box


class SourcePreview(TypedDict):
    page_id: int
    highlights: list[SourceHighlight]


def _relative_box(box: Box, page_box: Box) -> Box | None:
    """Translate pdfplumber's top-left coordinates into image-relative edges."""
    if not all(map(isfinite, (*box, *page_box))):
        return None
    x0, top, x1, bottom = page_box
    if x1 <= x0 or bottom <= top:
        return None
    width, height = x1 - x0, bottom - top
    left = max(0.0, (box[0] - x0) / width)
    upper = max(0.0, (box[1] - top) / height)
    right = min(1.0, (box[2] - x0) / width)
    lower = min(1.0, (box[3] - top) / height)
    return (left, upper, right, lower) if left < right and upper < lower else None


def _highlights(page, page_box: Box, figure: FinancialEvidence) -> list[SourceHighlight]:
    source = figure.source
    if source is None:
        return []
    primary = source.bbox
    kind: Literal["value", "passage"] = "value"
    if primary and source.line is not None:
        # A verified prose locator covers the source lines. Narrow it to the
        # amount only when that exact text has one match inside those lines.
        kind = "passage"
        if _relative_box(primary, page_box):
            passage = page.crop((
                max(primary[0], page_box[0]), max(primary[1], page_box[1]),
                min(primary[2], page_box[2]), min(primary[3], page_box[3]),
            ), strict=False)
            try:
                matches = passage.search(str(figure.value), regex=False)
                if len(matches) == 1:
                    hit = matches[0]
                    primary = (hit["x0"], hit["top"], hit["x1"], hit["bottom"])
                    kind = "value"
            finally:
                passage.close()
    highlights: list[SourceHighlight] = []
    for label, box in ((kind, primary), ("row", source.row_label_bbox), ("period", source.period_label_bbox)):
        relative = _relative_box(box, page_box) if box else None
        if relative:
            highlights.append({"kind": label, "box": relative})
    return highlights


def capture_source_previews(
    raw_dir: Path, memo: MemoOutput, save_page: Callable[[int, bytes], None]
) -> dict[int | str, SourcePreview]:
    """Capture each cited page once and map every figure to its own marks."""
    documents: dict[str, dict[int, list[tuple[int | str, FinancialEvidence | FinancialReviewItem]]]] = defaultdict(lambda: defaultdict(list))
    figures = [figure for section in memo.sections for figure in section.financial_evidence]
    for index, figure in enumerate(figures):
        name = figure.doc_name
        if Path(name).name == name and Path(name).suffix.lower() == ".pdf":
            documents[name][figure.page_number].append((figure.observation_id or index, figure))
    for issue in memo.financial_review:
        name = issue.document
        if issue.region_id and issue.bbox and Path(name).name == name and Path(name).suffix.lower() == ".pdf":
            documents[name][issue.page].append((issue.region_id, issue))

    previews: dict[int | str, SourcePreview] = {}
    next_page_id = len(figures)
    for document, pages in documents.items():
        path = raw_dir / document
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with pdfplumber.open(path) as pdf:
                for number, citations in pages.items():
                    if not 1 <= number <= len(pdf.pages):
                        continue
                    page = pdf.pages[number - 1]
                    page_id = next((key for key, _ in citations if isinstance(key, int)), next_page_id)
                    if page_id == next_page_id:
                        next_page_id += 1
                    try:
                        width = page.cropbox[2] - page.cropbox[0]
                        height = page.cropbox[3] - page.cropbox[1]
                        resolution = min(144, 1800 * 72 / max(width, height))
                        image = page.to_image(resolution=resolution, antialias=True)
                        with BytesIO() as content:
                            image.original.save(content, format="PNG")
                            save_page(page_id, content.getvalue())
                        for index, figure in citations:
                            if isinstance(figure, FinancialReviewItem):
                                box = _relative_box(figure.bbox, image.bbox) if figure.bbox else None
                                highlights = [{"kind": "region", "box": box}] if box else []
                            else:
                                highlights = _highlights(page, image.bbox, figure)
                            previews[index] = {"page_id": page_id, "highlights": highlights}
                    except Exception:
                        logger.warning("Unable to prepare financial source PDF page %d", number, exc_info=True)
                    finally:
                        page.close()
        except Exception:
            logger.warning("Unable to open a financial source PDF for preview", exc_info=True)
    return previews
