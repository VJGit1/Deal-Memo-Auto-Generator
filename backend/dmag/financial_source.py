"""Verify proposed financial figures against parsed source text and cells."""

import re
from decimal import Decimal, InvalidOperation
from math import isfinite

from pydantic import BaseModel, Field

from .models import DocChunk
from .normalize import canonical_period, parse_numeric_value
from .schema import FinancialEvidence, FinancialSource

_PERIOD = re.compile(
    r"(?<!\w)(?:Q[1-4]\s*(?:FY\s*)?'?(?:\d{4}|\d{2})|FY\s*'?\d{2,4}|"
    r"(?:19|20)\d{2}|TTM|LTM)(?:\s?(?:E|A|F|P)\b)?(?!\w)", re.I
)
_NUMBER = re.compile(
    r"(?<![\w.,])\(?[+\-−]?\s*(?:(?:USD|EUR|GBP|CAD|AUD|JPY|CHF|[$€£¥])\s*)?"
    r"\d[\d,]*(?:\.\d+)?(?:\s?(?:%|[KMBT]|MM|BN|thousand|million|billion)(?!\w))?"
    r"\s*\)?(?![\w]|[.,]\d)", re.I
)
_SCALE_WORDS = {
    "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000,
    "k": 1_000, "m": 1_000_000, "mm": 1_000_000, "b": 1_000_000_000,
    "bn": 1_000_000_000, "t": 1_000_000_000_000,
}
_SUFFIX = re.compile(r"(?<=\d)\s*(thousand|million|billion|mm|bn|[kmbt])\s*\)?$", re.I)
_CONTEXT_SCALE = re.compile(r"\b(?:in|amounts in)\s+(thousands|millions|billions)\b", re.I)
_TABLE_QUALIFIER = re.compile(
    r"^(?:\(?\s*(?:(?:USD|EUR|GBP|CAD|AUD|JPY|CHF|[$€£¥])\s*)?in\s+"
    r"(?:thousands|millions|billions)\s*\)?|actual|historical|projected|forecast|pro[ -]forma|adjusted)$",
    re.I,
)
_CURRENCY_CODE = re.compile(r"(?<![A-Za-z])(?:USD|EUR|GBP|CAD|AUD|JPY|CHF)(?![A-Za-z])", re.I)
_SYMBOL = re.compile(r"[$€£¥]")
_FOOTNOTE = re.compile(r"\(\d+\)|\[\d+\]")
_REPORTING_HEADER = re.compile(r"actuals?|historical|projected|estimated|forecast|pro[ -]forma|adjusted", re.I)
_CONNECTORS = re.compile(
    r"\b(?:was|were|is|are|of|for|in|at|stood|totaled|totalled|reached|amounted|to|reported|"
    r"estimated|projected|forecast|actual|historical|adjusted|pro\s+forma|consolidated|"
    r"approximately|about|as|ended|fiscal|year)\b|[\s:;,=–—-]+", re.I
)
_DATED_PASSAGE = re.compile(
    r"(?<!\w)From\s+(?P<start>(?:19|20)\d{2})\s+to\s+(?P<end>(?:19|20)\d{2}),"
    r"\s+(?P<body>.+?(?:\.(?=\s|$)|$))",
    re.I | re.S,
)
_AMOUNT_PAIR = re.compile(
    rf"\b(?:with|and)\s+(?P<label>(?:consolidated\s+)?(?:net\s+)?revenues?|(?:adjusted\s+)?EBITDA)"
    rf"\s+(?:increasing|decreasing|growing|declining|rising|falling)\s+from\s+"
    rf"(?P<first>{_NUMBER.pattern})\s+to\s+(?P<last>{_NUMBER.pattern})(?=\s*(?:[,;.]|and\b|$))",
    re.I,
)
_STANDALONE_METRIC = re.compile(
    r"\b(?:net revenue|total revenues?|revenue|adjusted EBITDA|EBITDA|net income|operating income|"
    r"net profit|gross profit|gross margin|operating margin|capital expenditures|free cash flow)\b", re.I,
)


class ProposedFigure(BaseModel):
    chunk_id: str
    row: int = Field(ge=1)
    column: int | None = None
    metric_name: str
    value: str
    fiscal_year: str
    quote: str = ""


def _check_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    if chunk.rows:
        raw_value, period, quote, source = _table_source(proposal, chunk)
    else:
        raw_value, period, quote, source = _text_source(proposal, chunk)
    if _period_key(period) != _period_key(proposal.fiscal_year) or not _period_key(period):
        raise ValueError("The proposed period does not match the source period.")
    if _canonical_value(raw_value) != _canonical_value(proposal.value):
        raise ValueError("The proposed value does not match the source figure.")
    return raw_value, period, quote, source


def _find_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    try:
        return _check_source(proposal, chunk)
    except ValueError:
        if not chunk.rows:
            words = proposal.quote.split()
            if not words:
                raise
            pattern = r"\s+".join(re.escape(word) for word in words)
            matches = list(re.finditer(pattern, chunk.text, re.I))
            if len(matches) != 1:
                raise
            row = chunk.text.count("\n", 0, matches[0].start()) + 1
            if row == proposal.row:
                raise
            return _check_source(proposal.model_copy(update={"row": row}), chunk)
        # A model can miscount empty or merged cells. Recover only a unique
        # match in the same table excerpt that passes the original checks.
        matched = None
        expected_value = _canonical_value(proposal.value)
        for row_number, row in enumerate(chunk.rows, 1):
            for column, cell in enumerate(row, 1):
                if not cell.text or _canonical_value(cell.text) != expected_value:
                    continue
                candidate = proposal.model_copy(update={"row": row_number, "column": column})
                try:
                    source = _check_source(candidate, chunk)
                except ValueError:
                    continue
                if matched is not None:
                    raise ValueError("Multiple source cells matched the proposed metric, period, and value.")
                matched = source
        if matched is None:
            raise
        return matched


def verify_figure(proposal: ProposedFigure, chunk: DocChunk) -> FinancialEvidence:
    """Derive a financial record from one verified cell or one unambiguous sentence."""
    raw_value, period, quote, source = _find_source(proposal, chunk)
    return _build_evidence(chunk, raw_value, period, quote, source)


def structured_pdf_figures(chunk: DocChunk) -> list[FinancialEvidence]:
    """Accept figures whose geometry establishes the metric, period and printed amount."""
    figures = []
    if not chunk.annual_statement or not chunk.rows:
        return figures
    for row_number, row in enumerate(chunk.rows[1:], 2):
        for column, cell in enumerate(row[1:], 2):
            if column > len(chunk.rows[0]) or not _NUMBER.fullmatch(cell.text):
                continue
            period = _PERIOD.search(chunk.rows[0][column - 1].text)
            if period is None:
                continue
            proposal = ProposedFigure(
                chunk_id=chunk.chunk_id, row=row_number, column=column, metric_name=row[0].text,
                value=cell.text, fiscal_year=period[0],
            )
            try:
                raw_value, label, quote, source = _check_source(proposal, chunk)
                figures.append(_build_evidence(chunk, raw_value, label, quote, source))
            except ValueError:
                continue
    return figures


def dated_prose_figures(chunk: DocChunk) -> list[FinancialEvidence]:
    """Read explicit from/to figure pairs in prose with a stated year range."""
    if chunk.is_table:
        return []
    figures = []
    for passage in _DATED_PASSAGE.finditer(chunk.text):
        start, end = passage.group("start", "end")
        if start >= end or _PERIOD.search(passage["body"]):
            continue
        quote = " ".join(passage[0].split())
        index = chunk.text.count("\n", 0, passage.start())
        final_index = chunk.text.count("\n", 0, passage.end())
        boxes = chunk.line_boxes[index:final_index + 1]
        bbox = (
            min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes),
        ) if boxes else None
        for pair in _AMOUNT_PAIR.finditer(passage["body"]):
            label = " ".join(pair["label"].split())
            paired_figures = []
            for period, amount in zip((start, end), pair.group("first", "last")):
                source = FinancialSource(
                    chunk_id=chunk.chunk_id, line=chunk.first_line + index, bbox=bbox,
                    row_label=label, period_label=period, context=quote, kind="prose",
                )
                try:
                    paired_figures.append(_build_evidence(chunk, " ".join(amount.split()), period, quote, source))
                except ValueError:
                    break
            if (
                len(paired_figures) == 2
                and not any(figure.unit == "percentage" for figure in paired_figures)
                and bool(paired_figures[0].scale) == bool(paired_figures[1].scale)
            ):
                figures.extend(paired_figures)
    return figures


def _build_evidence(
    chunk: DocChunk, raw_value: str, period: str, quote: str, source: FinancialSource,
    *, entity: str | None = None,
) -> FinancialEvidence:
    source_context = " ".join((raw_value, period, source.row_label or "", source.context))
    codes = {code.upper() for code in _CURRENCY_CODE.findall(source_context)}
    symbols = set(_SYMBOL.findall(source_context))
    code = next(iter(codes), None)
    symbol = next(iter(symbols), None)
    expected_symbol = {"USD": "$", "CAD": "$", "AUD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}.get(code)
    if len(codes) > 1 or len(symbols) > 1 or (code and symbol and symbol != expected_symbol):
        raise ValueError("Currency is ambiguous in the source context.")
    is_percentage = any("%" in text for text in (raw_value, source.row_label or "", source.period_label))
    is_per_share = bool(re.search(r"\bper (?:common )?share\b|\bEPS\b", source.row_label or "", re.I))
    scale = None if is_percentage or is_per_share else _scale(raw_value, source_context)
    flags = []
    if re.search(r"\bpro[ -]forma\b|\bPF\b", source_context, re.I):
        flags.append("pro forma")
    if re.search(r"\badj\.?\b|\badjusted\b", source_context, re.I):
        flags.append("adjusted")
    status_context = f"{source.period_label} {source.reporting_header or ''}" if chunk.rows else source.context
    if re.search(r"\dE\b|\bestimat(?:e|ed)\b", status_context, re.I):
        status = "estimated"
    elif re.search(r"\dF\b|\bforecast\b", status_context, re.I):
        status = "forecast"
    elif re.search(r"\dP\b|\bprojected\b", status_context, re.I):
        status = "projected"
    elif re.search(r"\dA\b|\bhistorical\b|\bactuals?\b", status_context, re.I) or (
        chunk.rows and any(line.lower().startswith("historical ") for line in chunk.context.splitlines())
    ):
        status = "historical"
    else:
        status = None
    if entity is None and source.kind == "table" and source.row_label:
        first_cell = (quote.split(" | ") or [""])[0].strip()
        if first_cell and not _same_label(first_cell, source.row_label) and not _NUMBER.fullmatch(first_cell):
            entity = first_cell
    evidence = FinancialEvidence(
        metric_name=source.row_label or "",
        value=raw_value,
        fiscal_year=period,
        source_quote=quote,
        page_number=chunk.page,
        doc_name=chunk.doc_name,
        source=source,
        entity=entity,
        currency=None if is_percentage else code or symbol,
        scale=scale,
        unit="percentage" if is_percentage else "per_share" if is_per_share else None,
        basis=", ".join(flags) or None,
        reporting_status=status,
    )
    if normalized_figure(evidence) is None:
        raise ValueError("The source value could not be normalized safely.")
    return evidence


def _table_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    try:
        return _row_metric_table_source(proposal, chunk)
    except ValueError as row_error:
        try:
            return _column_metric_table_source(proposal, chunk)
        except ValueError:
            raise row_error


def _table_cell(proposal: ProposedFigure, chunk: DocChunk):
    row_index = proposal.row - 1
    col_index = (proposal.column or 0) - 1
    if not 0 <= row_index < len(chunk.rows) or not 0 <= col_index < len(chunk.rows[row_index]):
        raise ValueError("The proposed table cell is outside the supplied source.")
    row = chunk.rows[row_index]
    cell = row[col_index]
    if not _NUMBER.fullmatch(cell.text) or _PERIOD.fullmatch(cell.text):
        # A plain four-digit amount can be a value if the table headers prove it.
        if not re.fullmatch(r"\d{4}", cell.text):
            raise ValueError("The selected cell does not contain a financial value.")
    return row_index, col_index, row, cell


def _row_metric_table_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    row_index, col_index, row, cell = _table_cell(proposal, chunk)
    labels = []
    label_cell_for_bbox = None
    for label_cell in row[:col_index]:
        if _PERIOD.fullmatch(label_cell.text) or _NUMBER.fullmatch(label_cell.text):
            break
        if label_cell.text:
            labels.append(label_cell.text)
            if label_cell_for_bbox is None:
                label_cell_for_bbox = label_cell
    if not labels or not _same_label(labels[0], proposal.metric_name):
        raise ValueError("The proposed metric does not match the selected row label.")
    period = ""
    period_label = ""
    period_bbox = None
    header_context = []
    for header_index in range(row_index - 1, -1, -1):
        header = chunk.rows[header_index]
        if col_index >= len(header):
            continue
        value_heading = header[col_index].text
        period_match = _PERIOD.search(value_heading)
        headings_with_periods = sum(bool(_PERIOD.fullmatch(c.text)) for c in header)
        period_header = headings_with_periods >= 2 or not header[0].text or bool(re.match(
            r"(?:metric|line item|description|fiscal|financial|year|period|quarter|ending|as of|in |\()",
            header[0].text, re.I,
        ))
        if period_match and period_header:
            period = period_match[0]
            period_label = value_heading
            period_bbox = header[col_index].bbox
            header_context.append(value_heading)
            break
        if re.fullmatch(r"(?:value|amount|balance|actual|reported)(?:\s*\([^)]*\))?", value_heading, re.I):
            for index, heading in enumerate(header[:col_index]):
                heading_text = heading.text.replace("_", " ")
                if index < len(row) and re.fullmatch(r"(?:fiscal\s+)?(?:year|period|date|fy)", heading_text, re.I):
                    match = _PERIOD.search(row[index].text)
                    if match:
                        period = match[0]
                        period_label = row[index].text
                        period_bbox = row[index].bbox
                        header_context.append(value_heading)
                        break
            if period:
                break
    if not period:
        raise ValueError("No period header could be tied to the selected column.")
    reporting_header = None
    for heading in chunk.rows[max(0, header_index - 5):header_index]:
        populated = [cell.text for cell in heading if cell.text]
        if col_index < len(heading) and _REPORTING_HEADER.fullmatch(heading[col_index].text):
            reporting_header = heading[col_index].text
            header_context.append(reporting_header)
        elif len(populated) == 1 and _TABLE_QUALIFIER.fullmatch(populated[0]) and not _REPORTING_HEADER.fullmatch(populated[0]):
            header_context.append(populated[0])
        elif col_index < len(heading) and _TABLE_QUALIFIER.fullmatch(heading[col_index].text):
            header_context.append(heading[col_index].text)
    markers = _FOOTNOTE.findall(period_label) + _FOOTNOTE.findall(labels[0])
    table_context = [
        line for line in chunk.context.splitlines()
        if not _FOOTNOTE.match(line.strip()) or any(line.lstrip().startswith(marker) for marker in markers)
    ]
    context = "\n".join(dict.fromkeys(part for part in (*table_context, *header_context, *labels[1:]) if part))
    quote = " | ".join(c.text for c in row)
    return cell.text, period, quote, FinancialSource(
        chunk_id=chunk.chunk_id, sheet=chunk.sheet, cell=cell.address, bbox=cell.bbox,
        kind="table",
        row_label_bbox=label_cell_for_bbox.bbox if label_cell_for_bbox else None,
        period_label_bbox=period_bbox,
        row_label=labels[0], period_label=period_label, reporting_header=reporting_header, context=context,
    )


def _unique_period_from_headers_and_context(
    chunk: DocChunk, row_index: int, col_index: int,
) -> tuple[str, str, tuple[float, float, float, float] | None]:
    found: list[tuple[str, str, tuple[float, float, float, float] | None]] = []
    for header in chunk.rows[:row_index]:
        if col_index < len(header) and (match := _PERIOD.search(header[col_index].text)):
            found.append((match[0], header[col_index].text, header[col_index].bbox))
        row_matches = [(match, cell) for cell in header if (match := _PERIOD.search(cell.text))]
        keys = {_period_key(match[0]) for match, _ in row_matches}
        if len(keys) == 1:
            match, cell = row_matches[0]
            found.append((match[0], cell.text, cell.bbox))
    context_matches = list(_PERIOD.finditer(chunk.context))
    context_keys = {_period_key(match[0]) for match in context_matches}
    if len(context_keys) == 1:
        match = context_matches[0]
        found.append((match[0], match[0], None))
    keys = {_period_key(period) for period, _, _ in found if _period_key(period)}
    if len(keys) != 1:
        raise ValueError("No period header could be tied to the selected column.")
    return next(item for item in found if _period_key(item[0]) in keys)


def _column_metric_table_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    row_index, col_index, row, cell = _table_cell(proposal, chunk)
    metric_cell = None
    header_context = []
    for header in chunk.rows[row_index - 1::-1]:
        if col_index >= len(header) or not header[col_index].text:
            continue
        heading = header[col_index].text
        header_context.append(heading)
        if _same_label(heading, proposal.metric_name):
            metric_cell = header[col_index]
            break
    if metric_cell is None:
        raise ValueError("The proposed metric does not match the selected row label.")
    period, period_label, period_bbox = _unique_period_from_headers_and_context(chunk, row_index, col_index)
    entity = row[0].text if row[0].text and not _NUMBER.fullmatch(row[0].text) and not _PERIOD.search(row[0].text) else ""
    markers = _FOOTNOTE.findall(period_label) + _FOOTNOTE.findall(metric_cell.text)
    table_context = [
        line for line in chunk.context.splitlines()
        if not _FOOTNOTE.match(line.strip()) or any(line.lstrip().startswith(marker) for marker in markers)
    ]
    extra = [entity] if entity and not _same_label(entity, proposal.metric_name) else []
    context = "\n".join(dict.fromkeys(part for part in (*table_context, *header_context, *extra) if part))
    quote = " | ".join(c.text for c in row)
    source = FinancialSource(
        chunk_id=chunk.chunk_id, sheet=chunk.sheet, cell=cell.address, bbox=cell.bbox,
        kind="table",
        row_label_bbox=metric_cell.bbox,
        period_label_bbox=period_bbox,
        row_label=metric_cell.text, period_label=period_label, context=context,
    )
    return cell.text, period, quote, source


def _text_source(proposal: ProposedFigure, chunk: DocChunk) -> tuple[str, str, str, FinancialSource]:
    lines = chunk.text.split("\n")
    index = proposal.row - 1
    if not 0 <= index < len(lines):
        raise ValueError("The proposed source line is outside the supplied text.")
    # Confirm a contiguous quote and examine the whole sentence for competing periods or values.
    target = _compact(proposal.quote)
    joined: list[str] = []
    for line in lines[index:]:
        joined.append(line)
        if target and target in _compact(" ".join(joined)):
            break
        if len(joined) >= 8:
            break
    source_lines = " ".join(joined) if joined else " ".join(lines[index:index + 3])
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", source_lines)
    candidates = [sentence for sentence in sentences if target and target in _compact(sentence)]
    if len(candidates) != 1:
        raise ValueError("The proposed quote could not be uniquely anchored at that source line.")
    sentence = candidates[0].strip()
    if target not in _compact(lines[index]) and not _compact(sentence).startswith(_compact(lines[index])):
        raise ValueError("The proposed quote starts on a different source line.")
    periods = list(_PERIOD.finditer(sentence))
    amounts = [
        match for match in _NUMBER.finditer(sentence)
        if all(match.end() <= period.start() or match.start() >= period.end() for period in periods)
    ]
    label = re.search(rf"(?<!\w){re.escape(proposal.metric_name.strip())}(?!\w)", sentence, re.I)
    if label is None or not proposal.metric_name.strip():
        raise ValueError("The proposed metric is absent from the passage.")
    matching_amounts = [
        match for match in amounts if _canonical_value(match[0]) == _canonical_value(proposal.value)
    ]
    matching_periods = [
        match for match in periods if _period_key(match[0]) == _period_key(proposal.fiscal_year)
    ]
    if len(matching_amounts) != 1 or len(matching_periods) != 1:
        raise ValueError("The passage must unambiguously associate one amount with one period.")
    amount = matching_amounts[0]
    period = matching_periods[0]
    start, end = sorted((amount.span(), period.span()))
    gap = sentence[start[1]:end[0]]
    for other in (*amounts, *periods, label):
        if other is amount or other is period:
            continue
        if start[1] <= other.start() < end[0]:
            gap = gap.replace(other[0], "", 1)
    if _CONNECTORS.sub("", gap):
        raise ValueError("The quote does not directly associate the proposed period and amount.")
    if len(amounts) == 1:
        start, end = sorted((label.span(), amount.span()))
        between = sentence[start[1]:end[0]]
        if start[1] <= period.start() < end[0]:
            between = between.replace(period[0], "", 1)
        if _CONNECTORS.sub("", between):
            raise ValueError("The quote does not directly associate the proposed metric and amount.")
    bbox = None
    if chunk.line_boxes:
        boxes = chunk.line_boxes[index:index + max(len(joined), 1)]
        if sentence in lines[index]:
            boxes = boxes[:1]
        if boxes:
            bbox = (
                min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes),
            )
    return amount[0].strip(), period[0], sentence, FinancialSource(
        chunk_id=chunk.chunk_id, line=chunk.first_line + index, bbox=bbox,
        row_label=label[0], period_label=period[0], context=sentence, kind="prose",
    )


def _compact(text: str) -> str:
    return " ".join(text.split()).casefold()


def _same_label(label: str, proposed: str) -> bool:
    # Trailing footnote calls are metadata, not part of the financial label.
    cleaned = re.sub(r"\s*(?:\(\d+\)|\[\d+\]|\*)+$", "", label)
    return _compact(label) == _compact(proposed) or _compact(cleaned) == _compact(proposed)


def _period_key(text: str) -> str:
    match = _PERIOD.fullmatch(text.strip())
    return canonical_period(match[0]) if match else ""


def _canonical_value(value: str) -> str:
    return re.sub(r"\s+", "", value).replace("−", "-").casefold()


def _scale(value: str, context: str) -> int | None:
    unit = _SUFFIX.search(value)
    if unit:
        return _SCALE_WORDS[unit[1].lower()]
    if "%" in value:
        return None
    scales = {_SCALE_WORDS[unit.lower()[:-1]] for unit in _CONTEXT_SCALE.findall(context)}
    if len(scales) > 1:
        raise ValueError("The table contains conflicting unit scales.")
    return next(iter(scales), None)


def normalized_figure(evidence: FinancialEvidence) -> float | None:
    value = str(evidence.value).replace("−", "-")
    value = _CURRENCY_CODE.sub("", value)
    suffix = _SUFFIX.search(value)
    if suffix:
        value = value[:suffix.start()] + (")" if value.rstrip().endswith(")") else "")
    number = parse_numeric_value(value)
    if number is None or not isfinite(number):
        return None
    return number * (evidence.scale or 1)


def exact_normalized_value(value: str, scale: int | None = None) -> Decimal | None:
    """Normalize a printed decimal without rounding through binary floats."""
    text = _CURRENCY_CODE.sub("", value).replace("−", "-")
    text = _SYMBOL.sub("", text).strip()
    suffix = _SUFFIX.search(text)
    if suffix:
        scale = _SCALE_WORDS[suffix[1].lower()]
        text = text[:suffix.start()] + (")" if text.endswith(")") else "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1].strip()
    text = text.removesuffix("%").strip().replace(",", "")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        return None
    try:
        number = Decimal(text) * (scale or 1)
    except InvalidOperation:
        return None
    return -number if negative else number


def local_financial_figures(chunk: DocChunk) -> list[FinancialEvidence]:
    """Use the same deterministic rules for the worker and the evaluator."""
    figures = structured_pdf_figures(chunk)
    if chunk.annual_statement:
        return figures
    if chunk.rows:
        # The existing verifier remains responsible for tying each value to its column.
        for index, heading in enumerate(chunk.rows):
            years = [
                (column, match[0]) for column, cell in enumerate(heading[1:], 2)
                if (match := _PERIOD.fullmatch(cell.text.strip()))
            ]
            if len(years) < 2:
                continue
            for row_number in range(index + 1, len(chunk.rows)):
                row = chunk.rows[row_number]
                if sum(bool(_PERIOD.fullmatch(cell.text.strip())) for cell in row[1:]) >= 2:
                    break
                for column, year in years:
                    if len(row) < column or not row[0].text or not _NUMBER.fullmatch(row[column - 1].text):
                        continue
                    proposal = ProposedFigure(
                        chunk_id=chunk.chunk_id, row=row_number + 1, column=column,
                        metric_name=row[0].text, fiscal_year=year, value=row[column - 1].text,
                    )
                    try:
                        raw, period, quote, source = _check_source(proposal, chunk)
                        figure = _build_evidence(chunk, raw, period, quote, source)
                    except ValueError:
                        continue
                    # A usable value still needs an explicit unit or currency in this path.
                    if figure.currency or figure.unit:
                        figures.append(figure)
        figures.extend(_metric_column_figures(chunk))
        return figures
    figures.extend(dated_prose_figures(chunk))
    for start_line, sentence in _joined_sentences(chunk.text):
        periods = list(_PERIOD.finditer(sentence))
        labeled_amounts = [
            match for match in _NUMBER.finditer(sentence)
            if _SYMBOL.search(match[0]) or _CURRENCY_CODE.search(match[0]) or "%" in match[0]
        ]
        labels = list(_STANDALONE_METRIC.finditer(sentence))
        if not periods or not labeled_amounts or len(labels) != 1:
            continue
        if len(periods) == 1 and len(labeled_amounts) == 1:
            pairs = [(labeled_amounts[0], periods[0])]
        elif len(periods) == len(labeled_amounts):
            pairs = list(zip(labeled_amounts, periods))
        else:
            continue
        for amount, period in pairs:
            proposal = ProposedFigure(
                chunk_id=chunk.chunk_id, row=start_line, metric_name=labels[0][0],
                fiscal_year=period[0], value=amount[0].strip(), quote=sentence.strip(),
            )
            try:
                figures.append(verify_figure(proposal, chunk))
            except ValueError:
                continue
    return figures


def _joined_sentences(text: str) -> list[tuple[int, str]]:
    """Yield (1-based starting line, sentence) after joining wrapped lines."""
    sentences: list[tuple[int, str]] = []
    current: list[str] = []
    start = 1
    for index, line in enumerate(text.splitlines(), 1):
        if not current:
            start = index
        stripped = line.strip()
        if not stripped:
            if current:
                sentences.extend(_split_sentences(start, " ".join(current)))
                current = []
            continue
        current.append(stripped)
        if re.search(r"[.!?]$", stripped):
            sentences.extend(_split_sentences(start, " ".join(current)))
            current = []
    if current:
        sentences.extend(_split_sentences(start, " ".join(current)))
    return sentences


def _split_sentences(start: int, text: str) -> list[tuple[int, str]]:
    return [(start, sentence.strip()) for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if sentence.strip()]


def _metric_column_figures(chunk: DocChunk) -> list[FinancialEvidence]:
    """Read tables whose column headers are metrics and whose first column is an entity or period."""
    figures: list[FinancialEvidence] = []
    for index, heading in enumerate(chunk.rows):
        metric_cols = [
            (column, cell.text) for column, cell in enumerate(heading[1:], 2)
            if cell.text and not _PERIOD.search(cell.text) and not _NUMBER.fullmatch(cell.text)
            and not _TABLE_QUALIFIER.fullmatch(cell.text) and len(cell.text) < 40
        ]
        if len(metric_cols) < 2:
            continue
        for row_number in range(index + 1, len(chunk.rows)):
            row = chunk.rows[row_number]
            if sum(bool(_PERIOD.fullmatch(cell.text.strip())) for cell in row[1:]) >= 2:
                break
            if not row or not row[0].text:
                continue
            for column, metric in metric_cols:
                if len(row) < column or not _NUMBER.fullmatch(row[column - 1].text):
                    continue
                try:
                    period, _, _ = _unique_period_from_headers_and_context(chunk, row_number, column - 1)
                except ValueError:
                    continue
                proposal = ProposedFigure(
                    chunk_id=chunk.chunk_id, row=row_number + 1, column=column,
                    metric_name=metric, fiscal_year=period, value=row[column - 1].text,
                )
                try:
                    raw, label, quote, source = _check_source(proposal, chunk)
                    figure = _build_evidence(chunk, raw, label, quote, source)
                except ValueError:
                    continue
                if figure.currency or figure.unit:
                    figures.append(figure)
        if figures:
            break
    return figures
