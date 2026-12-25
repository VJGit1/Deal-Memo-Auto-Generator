"""Verify numeric memo assertions against the financial evidence ledger."""

import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .financial_source import _PERIOD, _STANDALONE_METRIC, exact_normalized_value
from .normalize import canonical_metric, canonical_period
from .schema import FinancialEvidence, MemoOutput, MemoSection

_MONEY = re.compile(
    r"(?<![\w.])(?:\(\s*)?[+−-]?\s*(?:(?P<currency>USD|EUR|CAD|AUD|GBP|JPY|CHF|[$€£¥])\s*)?"
    r"\d[\d,]*(?:\.\d+)?\s*(?P<unit>%|thousand|million|billion|[KMBT]|MM|BN)?\s*\)?(?!\w|[.,]\d)", re.I,
)
_FINANCIAL_TERM = re.compile(
    r"\b(?:revenue|earnings|EBITDA|cash flows?|income|capex|expenditures?|margin|expenses?|debt|profit|"
    r"valuation|assets?|liabilit(?:y|ies)|sales|net loss|balance sheet)\b", re.I,
)
_GROWTH = re.compile(
    r"\b(?:CAGR|compound(?:ed)? annual|growth rate|grew|increased|decreased|declined|rose|fell)\b", re.I,
)


def _period_key(value: str) -> str:
    return canonical_period(re.sub(r"(?<=\d)\s*A$", "", value.strip(), flags=re.I))


def _mentions_metric(text: str, figure: FinancialEvidence) -> bool:
    if re.search(rf"(?<!\w){re.escape(figure.metric_name)}(?!\w)", text, re.I):
        return True
    return any(canonical_metric(match[0]) == canonical_metric(figure.metric_name)
               for match in _STANDALONE_METRIC.finditer(text))


def _nearest(span: tuple[int, int], matches: list):
    start, end = span
    best = None
    best_dist = None
    for match in matches:
        if match.end() <= start:
            dist = start - match.end()
        elif match.start() >= end:
            dist = match.start() - end
        else:
            dist = 0
        if best_dist is None or dist < best_dist:
            best, best_dist = match, dist
    return best


def _calendar_year(value: str) -> int | None:
    match = re.search(r"(?:19|20)\d{2}", value)
    return int(match[0]) if match else None


def _percent_matches(printed: Decimal, computed: Decimal) -> bool:
    text = format(printed, "f")
    decimals = len(text.split(".")[1].rstrip("0")) if "." in text else 0
    if decimals == 0 and "." in text:
        decimals = 0
    quant = Decimal("1").scaleb(-decimals) if decimals else Decimal("1")
    try:
        return computed.quantize(quant, rounding=ROUND_HALF_UP) == printed
    except InvalidOperation:
        return False


def _figure_matches_amount(
    statement: str, figure: FinancialEvidence, amount: Decimal | None,
    period: str, currency: str | None, percentage: bool,
) -> bool:
    if figure.validation_status != "verified" or figure.source is None:
        return False
    if not _mentions_metric(statement, figure) or _period_key(figure.fiscal_year) != period:
        return False
    if figure.entity and figure.entity.casefold() not in statement.casefold():
        return False
    if figure.basis and any(term.strip() not in statement.casefold() for term in figure.basis.casefold().split(",")):
        return False
    if (figure.unit == "percentage") != percentage:
        return False
    if figure.unit == "per_share" and not re.search(r"\bper (?:common )?share\b|\bEPS\b", statement, re.I):
        return False
    if currency and currency.upper() != figure.currency:
        return False
    observed = exact_normalized_value(str(figure.value), figure.scale)
    return amount is not None and observed == amount


def _derived_growth(statement: str, quantity, periods: list, figures: list[FinancialEvidence]) -> bool:
    if quantity["unit"] != "%" or not _GROWTH.search(statement) or len(periods) < 2:
        return False
    years = sorted({year for period in periods if (year := _calendar_year(period[0]))})
    if len(years) < 2:
        return False
    start_year, end_year = years[0], years[-1]
    span = end_year - start_year
    if span <= 0:
        return False
    printed = exact_normalized_value(quantity[0].strip())
    if printed is None:
        return False
    labeled = list(_STANDALONE_METRIC.finditer(statement))
    candidates = [
        figure for figure in figures
        if figure.validation_status == "verified" and figure.source is not None
        and figure.unit != "percentage"
        and (not labeled or _mentions_metric(statement, figure))
    ]
    by_year: dict[int, list[FinancialEvidence]] = {}
    for figure in candidates:
        year = _calendar_year(figure.fiscal_year)
        if year in (start_year, end_year):
            by_year.setdefault(year, []).append(figure)
    for start in by_year.get(start_year, []):
        start_amount = exact_normalized_value(str(start.value), start.scale)
        if not start_amount:
            continue
        for end in by_year.get(end_year, []):
            if canonical_metric(start.metric_name) != canonical_metric(end.metric_name):
                continue
            end_amount = exact_normalized_value(str(end.value), end.scale)
            if not end_amount:
                continue
            try:
                simple = (end_amount - start_amount) / start_amount * 100
                cagr = ((end_amount / start_amount) ** (Decimal(1) / span) - 1) * 100
            except (InvalidOperation, ZeroDivisionError):
                continue
            if _percent_matches(printed, simple) or _percent_matches(printed, cagr):
                return True
    return False


def _pair_quantities(quantities: list, periods: list) -> list[tuple]:
    unused = list(periods)
    pairs = []
    for quantity in quantities:
        match = _nearest(quantity.span(), unused) if unused else None
        if match is not None:
            unused.remove(match)
        pairs.append((quantity, match))
    return pairs


def _supported(statement: str, quantities: list, periods: list, figures: list[FinancialEvidence]) -> bool:
    if not quantities:
        return True
    for quantity, period_match in _pair_quantities(quantities, periods):
        amount = exact_normalized_value(quantity[0].strip())
        currency = quantity["currency"]
        percentage = quantity["unit"] == "%"
        if period_match is None:
            if percentage and _derived_growth(statement, quantity, periods, figures):
                continue
            return False
        period = _period_key(period_match[0])
        if any(_figure_matches_amount(statement, figure, amount, period, currency, percentage)
               for figure in figures):
            continue
        if _derived_growth(statement, quantity, periods, figures):
            continue
        return False
    return True


def _blocked_statements(section: MemoSection, figures: list[FinancialEvidence]) -> list[str]:
    cited = {(citation.doc, citation.page) for citation in section.citations}
    eligible = [figure for figure in figures if (figure.doc_name, figure.page_number) in cited]
    blocked = []
    for statement in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])|\n+", section.content):
        periods = list(_PERIOD.finditer(statement))
        quantities = [
            match for match in _MONEY.finditer(statement)
            if not any(match.start() <= period.start() < match.end() for period in periods)
            and (match["currency"] or match["unit"] or _FINANCIAL_TERM.search(statement))
        ]
        if quantities and not _supported(statement, quantities, periods, eligible):
            blocked.append(statement.strip())
    return blocked


def _ledger(memo: MemoOutput) -> list[FinancialEvidence]:
    """Unique figures across sections so a shared ledger is not counted twice."""
    figures: list[FinancialEvidence] = []
    seen: set[str] = set()
    for section in memo.sections:
        for figure in section.financial_evidence:
            key = figure.observation_id or "|".join((
                figure.doc_name, str(figure.page_number), figure.metric_name,
                str(figure.value), figure.fiscal_year, figure.entity or "",
            ))
            if key in seen:
                continue
            seen.add(key)
            figures.append(figure)
    return figures


def financial_blockers(memo: MemoOutput) -> dict[str, list[str]]:
    if not memo.strict_financial_validation:
        return {}
    figures = _ledger(memo)
    return {
        section.title: statements for section in memo.sections
        if (statements := _blocked_statements(section, figures))
    }


def _open_signature(memo: MemoOutput, figures: list[FinancialEvidence]) -> str:
    parts = []
    for figure in figures:
        if figure.validation_status != "unresolved":
            continue
        parts.append("|".join((
            "figure",
            figure.observation_id or "",
            figure.doc_name,
            str(figure.page_number),
            figure.metric_name,
            str(figure.value),
            figure.fiscal_year,
            figure.entity or "",
        )))
    for item in memo.financial_review:
        parts.append("|".join((
            "review",
            item.region_id or "",
            item.document,
            str(item.page),
            item.metric,
            item.value,
            item.reason,
        )))
    parts.sort()
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def financial_status(memo: MemoOutput) -> dict:
    """Single source of truth for financial evidence counts shown in the UI and used by the export gate.

    ``open_items`` are things a reviewer has not resolved: figures whose status is
    ``unresolved`` plus source regions/proposals that never became verified figures.
    """
    figures = _ledger(memo)
    rejected = sum(figure.validation_status == "rejected" for figure in figures)
    unresolved_figures = sum(figure.validation_status == "unresolved" for figure in figures)
    verified = len(figures) - rejected - unresolved_figures
    source_issues = len(memo.financial_review)
    open_items = unresolved_figures + source_issues
    if open_items:
        level = "attention"
    elif verified == 0:
        level = "none"
    else:
        level = "ok"
    return {
        "verified": verified,
        "unresolved_figures": unresolved_figures,
        "rejected": rejected,
        "source_issues": source_issues,
        "open_items": open_items,
        # Changes whenever the open set's identities change, so an acknowledgment
        # cannot be reused for a different unresolved figure with the same counts.
        "signature": _open_signature(memo, figures),
        "level": level,
    }
