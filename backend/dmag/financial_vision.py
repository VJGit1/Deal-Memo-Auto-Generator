"""Read charts and scanned regions with a vision model without trusting it.

The model sees a cropped image and proposes ``metric / period / value`` triples. A
proposal is kept only if the exact printed amount, the printed period label, and the
metric's words are all found as text on the page (native text, or OCR when the region is
an image), and the amount sits in line with its period label. That fixes the citation to a
real box. It does not prove which series a bar belongs to, so every figure produced here
stays ``unresolved`` until a reviewer confirms it against the highlighted source.
"""

from __future__ import annotations

import io
import re

from pydantic import BaseModel, Field

from .financial_cache import cache_key
from .financial_source import (
    _CURRENCY_CODE, _PERIOD, _SYMBOL, _scale, exact_normalized_value,
)
from .normalize import canonical_period
from .pdf_ocr import recognize_region
from .schema import FinancialEvidence, FinancialSource

Box = tuple[float, float, float, float]
PROMPT_VERSION = "vision-v1"
PROMPT = """The image is a cropped region of a financial document page (a chart, graphic, or scanned table).
List only company financial figures whose amount is printed in the image as text.
Copy the amount exactly as printed, including symbols and suffixes. Use the printed metric name
(from the title, legend, or row label) and the printed period label the amount belongs to.
Do not estimate values from bar heights. Do not calculate or infer amounts. Skip anything unclear.
Return an empty list if no printed amount can be tied to both a metric and a period.
"""
_PAD = 10.0


class VisionFigure(BaseModel):
    metric_name: str
    fiscal_year: str
    value: str


class VisionResult(BaseModel):
    financial_evidence: list[VisionFigure] = Field(default_factory=list)


def padded(page, box: Box) -> Box:
    left, top, right, bottom = page.bbox
    return (max(left, box[0] - _PAD), max(top, box[1] - _PAD), min(right, box[2] + _PAD), min(bottom, box[3] + _PAD))


def render_png(page, box: Box, dpi: int = 200) -> bytes:
    crop = page.crop(box, strict=False)
    try:
        stream = io.BytesIO()
        crop.to_image(resolution=dpi, antialias=True).original.save(stream, format="PNG")
        return stream.getvalue()
    finally:
        crop.close()


def region_words(page, box: Box, digest: str, page_number: int) -> list[dict]:
    """Printed words in the region: native text first, OCR only when there is little."""
    crop = page.crop(padded(page, box), strict=False)
    try:
        words = [dict(word) for word in crop.extract_words()]
    finally:
        crop.close()
    if len(words) < 3:
        recognized = recognize_region(page, tuple(box), digest, page_number)
        if recognized:
            words = [dict(word) for word in recognized["words"]]
    return words


def _canon(text: str) -> str:
    text = _CURRENCY_CODE.sub("", text)
    return re.sub(r"[\s$€£¥,]", "", text).replace("−", "-").casefold()


def _center(word: dict) -> tuple[float, float]:
    return (word["x0"] + word["x1"]) / 2, (word["top"] + word["bottom"]) / 2


def _union(words: list[dict]) -> Box:
    return (min(w["x0"] for w in words), min(w["top"] for w in words),
            max(w["x1"] for w in words), max(w["bottom"] for w in words))


def locate(proposal: VisionFigure, words: list[dict], box: Box, *, doc_name: str, page_number: int,
           digest: str) -> FinancialEvidence:
    """Return an unresolved figure anchored to printed text, or raise ValueError."""
    amount = exact_normalized_value(proposal.value)
    if amount is None:
        raise ValueError("The proposed amount is not a number.")
    period_match = _PERIOD.fullmatch(proposal.fiscal_year.strip())
    if period_match is None:
        raise ValueError("The proposed period is not a recognizable period label.")
    period_key = canonical_period(period_match[0])
    tokens = [t for t in re.findall(r"[a-z]{3,}", proposal.metric_name.casefold())]
    text = " ".join(w["text"] for w in words).casefold()
    if not tokens or not all(token in text for token in tokens):
        raise ValueError("The metric name is not printed in the region.")

    # Currency or percentage must be printed; a bare number has no unit.
    region_text = " ".join(w["text"] for w in words)
    value_words = [
        w for w in words
        if re.search(r"\d", w["text"]) and _canon(w["text"]) == _canon(proposal.value)
    ]
    if not value_words:
        raise ValueError("The amount is not printed in the region.")
    periods = [w for w in words if (m := _PERIOD.fullmatch(w["text"].strip())) and canonical_period(m[0]) == period_key]
    if not periods:
        raise ValueError("The period label is not printed in the region.")
    tol_x = max(12.0, 0.05 * (box[2] - box[0]))
    tol_y = max(8.0, 0.03 * (box[3] - box[1]))
    aligned = {
        (id(v), id(p)): (v, p) for v in value_words for p in periods
        if abs(_center(v)[0] - _center(p)[0]) <= tol_x or abs(_center(v)[1] - _center(p)[1]) <= tol_y
    }
    chosen = {id(v): (v, p) for v, p in aligned.values()}
    if len(chosen) != 1:
        raise ValueError(
            "The amount is not aligned with its period label." if not chosen
            else "More than one printed amount matches this period; the series is ambiguous."
        )
    value_word, period_word = next(iter(chosen.values()))

    # The printed unit evidence must be unambiguous; the amount's own symbol counts.
    context = f"{value_word['text']} {region_text}"
    codes = {c.upper() for c in _CURRENCY_CODE.findall(context)}
    symbols = set(_SYMBOL.findall(context))
    percent = "%" in value_word["text"] or "%" in proposal.value
    if not percent and not (codes or symbols):
        raise ValueError("No currency is printed in the region.")
    if len(codes) > 1 or len(symbols) > 1:
        raise ValueError("Currency is ambiguous in the region.")
    scale = None if percent else _scale(value_word["text"], region_text)

    region_id = cache_key("vision-region", digest, page_number, tuple(round(x, 1) for x in box))[:24]
    value_box, period_box = _union([value_word]), _union([period_word])
    figure = FinancialEvidence(
        metric_name=proposal.metric_name.strip(),
        value=value_word["text"],
        fiscal_year=period_word["text"].strip(),
        source_quote=f"{proposal.metric_name.strip()} | {period_word['text'].strip()} | {value_word['text']}",
        page_number=page_number,
        doc_name=doc_name,
        source=FinancialSource(
            chunk_id=f"vision-{region_id}", bbox=value_box, period_label=period_word["text"].strip(),
            period_label_bbox=period_box, row_label=proposal.metric_name.strip(), kind="chart",
            context=" ".join(region_text.split())[:300],
        ),
        currency=None if percent else next(iter(codes), None) or next(iter(symbols), None),
        scale=scale,
        unit="percentage" if percent else None,
        region_id=region_id,
        extraction_method="vision_proposal_text_located",
        normalized_value=str(exact_normalized_value(value_word["text"], scale) or amount),
        validation_status="unresolved",
        review_note=(
            "A model read which metric and period this printed amount belongs to from the image. "
            "The amount and period are printed at the highlighted location; confirm the series before relying on it."
        ),
    )
    figure.observation_id = cache_key(
        "financial-observation", doc_name, region_id, value_box, figure.metric_name, figure.fiscal_year,
        figure.normalized_value,
    )[:24]
    return figure
