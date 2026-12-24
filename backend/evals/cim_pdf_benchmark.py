"""Score a saved DMAG run and current offline extraction against labeled CIM pages."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import pdfplumber

from dmag.financial_source import dated_prose_figures, exact_normalized_value, structured_pdf_figures
from dmag.ingest import _pdf_page
from dmag.normalize import canonical_period
from dmag.schema import DocumentCoverage, FinancialEvidence


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "cim_pdf"


@dataclass(frozen=True)
class Label:
    case: str
    kind: str
    page: int
    region: tuple[float, float, float, float]
    metric: str
    period: str
    amount: Decimal | None
    currency: str | None
    scale: int | None
    status: str | None
    basis: str | None
    entity: str
    value_point: tuple[float, float] | None
    unit: str | None

    @property
    def description(self) -> str:
        amount = "no printed value" if self.amount is None else f"{self.amount:g}"
        return " · ".join(filter(None, (f"p{self.page}", self.entity, self.metric, self.period, amount)))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _period(text: str) -> str:
    # Compare the year separately from the explicitly scored reporting status.
    return canonical_period(re.sub(r"(?<=\d)\s*[AEFP]$", "", text.strip(), flags=re.I))


def _labels(fixture: dict) -> list[Label]:
    labels = []
    for case in fixture["cases"]:
        for page in case["pages"]:
            for series in case["series"]:
                points = series.get("value_points")
                if points is None and "anchor_y" in series:
                    points = [(x, series["anchor_y"]) for x in case["anchor_x"]]
                if points is None:
                    points = [None] * len(series["amounts"])
                scale = series.get("scale", fixture.get("scale"))
                for period, amount, point in zip(case["periods"], series["amounts"], points, strict=True):
                    labels.append(Label(
                        case=case["id"], kind=case["kind"], page=page, region=tuple(case["region"]),
                        metric=series["metric"], entity=series.get("entity", ""), period=period["label"],
                        amount=None if amount is None else Decimal(amount) * (scale or 1),
                        currency=series.get("currency", fixture.get("currency")), scale=scale,
                        status=period.get("status"), basis=period.get("basis"),
                        value_point=tuple(point) if point is not None else None,
                        unit=series.get("unit"),
                    ))
    return labels


def _source_in_region(evidence: FinancialEvidence, label: Label) -> bool:
    if not evidence.source or not evidence.source.bbox:
        return False
    left, top, right, bottom = evidence.source.bbox
    x0, y0, x1, y1 = label.region
    return x0 <= left < right <= x1 and y0 <= top < bottom <= y1


def _matches_amount(record: FinancialEvidence, label: Label) -> bool:
    amount = exact_normalized_value(str(record.value), record.scale)
    return amount is not None and label.amount is not None and amount == label.amount


def _assignment(edges: dict[int, list[int]]) -> dict[int, int]:
    assigned: dict[int, int] = {}

    def match(slot: int, visited: set[int]) -> bool:
        for index in edges[slot]:
            if index in visited:
                continue
            visited.add(index)
            if index not in assigned or match(assigned[index], visited):
                assigned[index] = slot
                return True
        return False

    for slot in edges:
        match(slot, set())
    return assigned


def _covers_value_point(record: FinancialEvidence, label: Label) -> bool:
    if label.value_point is None:
        return True
    assert record.source and record.source.bbox
    x, y = label.value_point
    left, top, right, bottom = record.source.bbox
    return left <= x <= right and top <= y <= bottom


def score(
    labels: list[Label], evidence: list[FinancialEvidence], aliases: dict[str, list[str]],
) -> dict[str, dict]:
    """Score printed fact slots and source regions, retaining misses and dash controls."""
    by_page = defaultdict(list)
    for index, record in enumerate(evidence):
        by_page[record.page_number].append(index)
    results = {}
    scoped = defaultdict(set)
    edges: dict[int, list[int]] = {}
    numeric_edges: dict[int, list[int]] = {}
    for slot, label in enumerate(labels):
        result = results.setdefault(label.case, {
            "kind": label.kind, "expected": 0, "anchored": 0, "value_only": 0,
            "dash_controls": 0, "dash_false_positives": [], "misses": [], "wrong_in_region": [],
        })
        keys = {_words(label.metric), *aliases.get(_words(label.metric), [])}
        candidates = [
            index for index in by_page[label.page]
            for record in [evidence[index]]
            if _words(record.metric_name) in keys and _period(record.fiscal_year) == _period(label.period)
            and (not label.entity or re.search(
                rf"(?:^| ){re.escape(_words(label.entity))}(?: |$)", _words(record.source_quote)
            ))
        ]
        scoped[label.case].update(
            index for index in by_page[label.page] if _source_in_region(evidence[index], label)
        )
        scoped[label.case].update(index for index in candidates if not evidence[index].source or not evidence[index].source.bbox)
        scoped[label.case].update(
            index for index in candidates if evidence[index].source and evidence[index].source.kind == label.kind
        )
        in_region = [index for index in candidates if _source_in_region(evidence[index], label)]
        if label.amount is None:
            result["dash_controls"] += 1
            if in_region:
                result["dash_false_positives"].append(label.description)
            continue
        result["expected"] += 1
        numeric_edges[slot] = [index for index in candidates if _matches_amount(evidence[index], label)
                               and evidence[index].unit == label.unit and evidence[index].currency == label.currency]
        correct = [
            index for index in in_region for record in [evidence[index]] if _matches_amount(record, label)
            and record.currency == label.currency and record.scale == label.scale and record.unit == label.unit
            and (label.status is None or record.reporting_status == label.status)
            and record.basis == label.basis and _covers_value_point(record, label)
        ]
        edges[slot] = correct
        wrong_values = sorted({str(evidence[index].value) for index in in_region if index not in correct})
        if wrong_values:
            result["wrong_in_region"].append({"slot": label.description, "values": wrong_values})
        if not correct and any(_matches_amount(evidence[index], label) for index in candidates):
            result["value_only"] += 1

    assigned = _assignment(edges)
    hits = set(assigned.values())
    numeric_hits = set(_assignment(numeric_edges).values())
    for slot in edges:
        label = labels[slot]
        if slot in hits:
            results[label.case]["anchored"] += 1
        else:
            results[label.case]["misses"].append(label.description)
    for case, result in results.items():
        matched = {index for index, slot in assigned.items() if labels[slot].case == case}
        # Shared regions can have a prediction assigned to a neighboring case.
        unmatched = scoped[case] - assigned.keys()
        result["false_positives"] = len(unmatched)
        result["false_negatives"] = result["expected"] - result["anchored"]
        result["predictions_in_scope"] = len(matched) + len(unmatched)
        result["numerically_correct"] = sum(labels[slot].case == case for slot in numeric_hits)
        result["citation_correctness"] = result["anchored"] / result["numerically_correct"] if result["numerically_correct"] else None
        tp, fp, fn = len(matched), len(unmatched), result["false_negatives"]
        result["precision"] = tp / (tp + fp) if tp + fp else None
        result["recall"] = tp / (tp + fn) if tp + fn else None
        result["f1"] = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return results


def _saved_evidence(snapshot: dict) -> list[FinancialEvidence]:
    return [
        FinancialEvidence.model_validate({
            **row, "source_quote": "",
            "source": {"chunk_id": "", "period_label": row["fiscal_year"], "bbox": row["bbox"]},
        })
        for row in snapshot["evidence"]
    ]


def run(pdf_path: Path, memo_path: Path | None = None) -> dict:
    fixture = _read_json(FIXTURE_DIR / "labels.json")
    with pdf_path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != fixture["sha256"]:
            raise ValueError("PDF does not match the labeled CIM fixture.")
    labels = _labels(fixture)
    snapshot = _read_json(FIXTURE_DIR / "saved_run.json")
    if memo_path is None:
        baseline = _saved_evidence(snapshot)
    else:
        payload = _read_json(memo_path)
        memo = payload.get("memo", payload)
        baseline = [
            FinancialEvidence.model_validate(row)
            for section in memo["sections"] for row in section["financial_evidence"]
            if row["doc_name"].casefold() == pdf_path.name.casefold()
        ]

    started = perf_counter()
    coverage = DocumentCoverage(document=pdf_path.name, unit="page")
    with pdfplumber.open(pdf_path) as pdf:
        chunks = [
            chunk for page in sorted({label.page for label in labels})
            for chunk in _pdf_page(pdf_path.name, page, pdf.pages[page - 1], coverage)
        ]
    extracted = [
        figure for chunk in chunks for figure in (*structured_pdf_figures(chunk), *dated_prose_figures(chunk))
    ]
    extraction_seconds = perf_counter() - started
    aliases = {key: [_words(alias) for alias in values] for key, values in fixture["metric_aliases"].items()}
    return {
        "saved_run": score(labels, baseline, aliases),
        "current_offline": score(labels, extracted, aliases),
        "baseline_model": snapshot["model"] if memo_path is None else None,
        "baseline_rejections": snapshot["rejection_reasons"] if memo_path is None else None,
        "offline_extraction_seconds": round(extraction_seconds, 3),
        "offline_model_calls": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", required=True, type=Path, help="Original labeled sample_CIM.pdf")
    parser.add_argument("--memo", type=Path, help="Optional DMAG result or exported memo JSON")
    parser.add_argument("--json", action="store_true", help="Include all missing and incorrect slots")
    options = parser.parse_args()
    result = run(options.pdf, options.memo)
    if options.json:
        print(json.dumps(result, indent=2))
        return
    print(f"{'Case':<28} {'Saved cited':>12} {'Offline cited':>14} {'Offline unmatched':>18}")
    for case, saved in result["saved_run"].items():
        current = result["current_offline"][case]
        expected = saved["expected"]
        saved_count = f"{saved['anchored']}/{expected}"
        current_count = f"{current['anchored']}/{expected}"
        print(f"{case:<28} {saved_count:>12} {current_count:>14} {current['false_positives']:>18}")
    print(f"Current offline extraction took {result['offline_extraction_seconds']:.2f}s with zero model calls.")


if __name__ == "__main__":
    main()
