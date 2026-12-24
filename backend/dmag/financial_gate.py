"""Verify numeric memo assertions against the financial evidence ledger."""

import re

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


def _period_key(value: str) -> str:
    return canonical_period(re.sub(r"(?<=\d)\s*A$", "", value.strip(), flags=re.I))


def _mentions_metric(text: str, figure: FinancialEvidence) -> bool:
    if re.search(rf"(?<!\w){re.escape(figure.metric_name)}(?!\w)", text, re.I):
        return True
    return any(canonical_metric(match[0]) == canonical_metric(figure.metric_name)
               for match in _STANDALONE_METRIC.finditer(text))


def _supported(statement: str, quantities: list, periods: list, figures: list[FinancialEvidence]) -> bool:
    if len(quantities) != 1 or len(periods) != 1:
        return False
    quantity = quantities[0]
    period = _period_key(periods[0][0])
    amount = exact_normalized_value(quantity[0].strip())
    currency = quantity["currency"]
    percentage = quantity["unit"] == "%"
    for figure in figures:
        if figure.validation_status != "verified" or figure.source is None:
            continue
        if not _mentions_metric(statement, figure) or _period_key(figure.fiscal_year) != period:
            continue
        if figure.entity and figure.entity.casefold() not in statement.casefold():
            continue
        if figure.basis and any(term.strip() not in statement.casefold() for term in figure.basis.casefold().split(",")):
            continue
        if (figure.unit == "percentage") != percentage:
            continue
        if figure.unit == "per_share" and not re.search(r"\bper (?:common )?share\b|\bEPS\b", statement, re.I):
            continue
        if currency and currency.upper() != figure.currency:
            continue
        observed = exact_normalized_value(str(figure.value), figure.scale)
        if amount is not None and observed == amount:
            return True
    return False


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


def financial_blockers(memo: MemoOutput) -> dict[str, list[str]]:
    if not memo.strict_financial_validation:
        return {}
    figures = [figure for section in memo.sections for figure in section.financial_evidence]
    return {
        section.title: statements for section in memo.sections
        if (statements := _blocked_statements(section, figures))
    }


def financial_status(memo: MemoOutput) -> dict:
    """Single source of truth for financial evidence counts shown in the UI and used by the export gate.

    ``open_items`` are things a reviewer has not resolved: figures whose status is
    ``unresolved`` plus source regions/proposals that never became verified figures.
    """
    figures = [figure for section in memo.sections for figure in section.financial_evidence]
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
        # Changes whenever the open set changes, so an acknowledgment cannot outlive it.
        "signature": f"{verified}:{unresolved_figures}:{rejected}:{source_issues}",
        "level": level,
    }
