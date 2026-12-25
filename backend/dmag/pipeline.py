"""
DMAG pipeline orchestrator.

Shared by CLI (app.py) and FastAPI backend.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import (
    API_DELAY_SEC,
    CONFIDENCE_THRESHOLD,
    FINANCIAL_ESCALATION,
    GEMINI_MODEL,
    LOCAL_FINANCIAL_EXTRACTION,
    OUTPUT_DIR,
    RAW_DIR,
    TEMPLATE_PATH,
    TOP_K,
)
from .gemini_client import generate_content, get_client
from .schema import MemoOutput, MemoSection
from .ingest import Ingestor
from .chunker import Chunker
from .agent_loop import AgentLoop
from .synthesis import TemplateMapper
from .financial import FinancialExtractor, Reconciler
from .exporter import Exporter
from .financial_gate import financial_blockers

ProgressCallback = Callable[[int, int, str], None]

STEP_LABELS = [
    "Ingest & Parse",
    "Semantic Chunking",
    "Template Mapping",
    "Grounded Synthesis",
    "Financial Auto-Fill",
    "Fact-Check & Reconcile",
    "Evidence Appendix",
    "Export",
]


@dataclass
class PipelineResult:
    """Pipeline output with paths and run statistics."""

    memo: MemoOutput
    output_docx: Path
    output_json: Path
    doc_count: int = 0
    chunk_count: int = 0
    section_count: int = 0
    flag_count: int = 0
    supported_claim_rate: float = 0.0
    log: list[str] = field(default_factory=list)


def _notify(on_progress: ProgressCallback | None, step: int, message: str) -> None:
    if on_progress:
        on_progress(step, len(STEP_LABELS), message)


def run_pipeline(
    raw_dir: Path | None = None,
    template_path: Path | None = None,
    output_dir: Path | None = None,
    on_progress: ProgressCallback | None = None,
    company_name_override: str | None = None,
    confidence_threshold: float | None = None,
    job_id: str | None = None,
    local_finance: bool = LOCAL_FINANCIAL_EXTRACTION,
    escalate: bool = FINANCIAL_ESCALATION,
) -> PipelineResult:
    """
    Run the full 8-step DMAG pipeline.

    Returns PipelineResult with memo, export paths, and stats.
    """
    raw_dir = raw_dir or RAW_DIR
    template_path = template_path or TEMPLATE_PATH
    output_dir = output_dir or OUTPUT_DIR
    threshold = confidence_threshold if confidence_threshold is not None else CONFIDENCE_THRESHOLD
    log: list[str] = []

    client = get_client()

    # Step 1: Ingest & Parse
    _notify(on_progress, 1, "Ingesting due diligence documents...")
    ingestor = Ingestor(raw_dir=raw_dir, local_finance=local_finance)
    chunks = ingestor.ingest()
    doc_count = sum(bool(source.read) for source in ingestor.coverage)
    msg = f"Ingested {len(chunks)} chunks from {doc_count} document(s)"
    log.append(msg)
    _notify(on_progress, 1, msg)
    for source in ingestor.coverage:
        msg = (
            f"{source.document}: read {len(source.read)}/{len(source.available)} "
            f"({source.unit}), {len(source.unreadable)} unreadable, {len(source.skipped)} skipped"
        )
        log.append(msg)
        _notify(on_progress, 1, msg)
    extractor = FinancialExtractor(
        client, job_id=job_id, local_only=local_finance, escalate=escalate, pdf_dir=raw_dir,
    )
    all_evidence = extractor.extract(chunks, ingestor.financial_review) if local_finance else None

    # Step 2: Semantic Chunking + hybrid index (Chroma dense + BM25)
    _notify(on_progress, 2, "Building hybrid embedding index for RAG retrieval...")
    chroma_dir = Path(output_dir) / "chroma"
    chunker = Chunker(client, persist_dir=chroma_dir)
    index = chunker.build_index(chunks)
    chunk_count = len(index)
    msg = f"Indexed {chunk_count} chunks"
    log.append(msg)
    _notify(on_progress, 2, msg)

    # Step 3: Template Mapping
    _notify(on_progress, 3, "Parsing memo template for section headers...")
    mapper = TemplateMapper(template_path=template_path)
    headers = mapper.get_headers()
    msg = f"Template sections: {', '.join(headers)}"
    log.append(msg)
    _notify(on_progress, 3, msg)

    # Step 4: Grounded Synthesis (retrieve → generate → verify → re-retrieve)
    _notify(on_progress, 4, "Grounded synthesis: retrieve, generate, verify claims...")
    agent = AgentLoop(client, chunker, strict_financial=True) if local_finance else AgentLoop(client, chunker)
    sections: list[MemoSection] = []
    for i, title in enumerate(headers):
        _notify(on_progress, 4, f"Grounding section {i + 1}/{len(headers)}: {title}")
        sec = agent.run_section(title, top_k=TOP_K)
        sections.append(sec)
    supported_claim_rate = _aggregate_supported_claim_rate(sections)
    msg = (
        f"Generated {len(sections)} memo sections "
        f"(supported claim rate: {supported_claim_rate:.0%})"
    )
    log.append(msg)
    _notify(on_progress, 4, msg)

    # Step 5: Financial Auto-Fill
    _notify(on_progress, 5, "Checking proposed financial figures against source text and tables...")
    if all_evidence is None:
        all_evidence = extractor.extract(chunks)

    _attach_financial_evidence(sections, all_evidence)

    if extractor.escalation["calls"]:
        esc = extractor.escalation
        note = (
            f"Model escalation: {esc['calls']} request(s) for {esc['excerpts']} unresolved excerpt(s); "
            f"{esc['resolved']} figure(s) passed source checks"
        )
        if esc["deferred"]:
            note += f"; {esc['deferred']} excerpt(s) left unresolved (budget or error)"
        log.append(note)
        _notify(on_progress, 5, note)
    vis = extractor.vision_stats
    if vis["regions"]:
        note = (
            f"Image reading: {vis['calls']} request(s) for {vis['regions']} unresolved region(s); "
            f"{vis['located']} of {vis['proposed']} proposed figure(s) located in printed text and awaiting confirmation"
        )
        if vis["deferred"]:
            note += f"; {vis['deferred']} region(s) left unresolved (budget or error)"
        log.append(note)
        _notify(on_progress, 5, note)
    msg = f"Verified {sum(f.validation_status == 'verified' for f in all_evidence)} financial figure(s); "\
          f"{sum(f.validation_status == 'unresolved' for f in all_evidence)} awaiting confirmation; "\
          f"{len(extractor.review)} item(s) require review"
    log.append(msg)
    _notify(on_progress, 5, msg)

    # Company name
    company_name = company_name_override or getattr(extractor, "company_name", "") or getattr(agent, "company_name", "") or "Unknown"
    if not local_finance and company_name in ("Unknown", "", "...") and not company_name_override:
        checked = 0
        for dc, _ in index:
            if len(dc.text) > 300:
                checked += 1
                try:
                    time.sleep(API_DELAY_SEC)
                    r = generate_content(
                        client,
                        model=GEMINI_MODEL,
                        contents=(
                            f'Extract company name only. JSON: {{"company_name": "..."}}\n\n'
                            f"{dc.text[:3000]}"
                        ),
                        config={"temperature": 0, "response_mime_type": "application/json"},
                        job_id=job_id,
                        step="company_name",
                    )
                    data = json.loads(r.text or "{}")
                    extracted = (data.get("company_name") or "").strip()
                    if extracted and extracted.lower() not in ("...", "unknown", "none"):
                        company_name = extracted
                        break
                except Exception:
                    pass
                if checked >= 2:
                    break

    # Step 6: Fact-Check & Reconcile
    _notify(on_progress, 6, "Reconciling metrics across source documents...")
    reconciler = Reconciler()
    _, flags = reconciler.reconcile(all_evidence)
    flag_count = len(flags)
    if flags:
        for f in flags:
            log.append(f"FLAG: {f}")
        _notify(on_progress, 6, f"Found {flag_count} reconciliation flag(s)")
    else:
        msg = "No discrepancies flagged among comparable verified figures"
        log.append(msg)
        _notify(on_progress, 6, msg)

    # Step 7: Evidence Appendix
    _notify(on_progress, 7, "Building evidence appendix with verbatim quotes...")
    exporter = Exporter(
        template_path=template_path,
        output_dir=output_dir,
        confidence_threshold=threshold,
    )
    appendix = exporter.build_appendix(sections)
    msg = f"Appendix contains {len(appendix)} citation(s)"
    log.append(msg)
    _notify(on_progress, 7, msg)

    memo = MemoOutput(
        output_type="memo",
        company_name=company_name,
        strict_financial_validation=local_finance,
        document_coverage=ingestor.coverage,
        financial_comparison_pairs=reconciler.comparable_pairs,
        financial_review=extractor.review if local_finance else ingestor.financial_review + extractor.review,
        sections=sections,
        flags=flags,
        evidence_appendix=appendix,
    )

    # Step 8: Export
    _notify(on_progress, 8, "Exporting memo to DOCX and CRM JSON...")
    # The editable result retains the original draft and flags. An on-disk draft
    # must not publish unsupported financial statements through the CLI.
    draft = memo.model_copy(deep=True)
    blocked = financial_blockers(draft)
    for section in draft.sections:
        for statement in blocked.get(section.title, []):
            section.content = section.content.replace(statement, "[Financial statement requires source verification.]")
    exporter.export(draft)
    msg = f"Exported to {exporter.output_docx.name} and {exporter.output_json.name}"
    log.append(msg)
    _notify(on_progress, 8, msg)

    low = [s.title for s in sections if s.confidence_score < threshold]
    if low:
        review_msg = f"Human-in-the-Loop: review required for {', '.join(low)}"
        log.append(review_msg)
        _notify(on_progress, 8, review_msg)

    return PipelineResult(
        memo=memo,
        output_docx=exporter.output_docx,
        output_json=exporter.output_json,
        doc_count=doc_count,
        chunk_count=chunk_count,
        section_count=len(sections),
        flag_count=flag_count,
        supported_claim_rate=supported_claim_rate,
        log=log,
    )


def _attach_financial_evidence(sections: list[MemoSection], all_evidence) -> None:
    """Copy each figure onto every section that cites its source page.

    Uncited figures stay on the first financially titled section, or the first
    section, so the review ledger remains complete without dropping evidence.
    """
    if not sections:
        return
    by_page: dict[tuple[str, int], list] = {}
    for figure in all_evidence:
        by_page.setdefault((figure.doc_name, figure.page_number), []).append(figure)

    assigned: set[tuple[str, int]] = set()
    for section in sections:
        cited = {(citation.doc, citation.page) for citation in section.citations}
        matched = [figure for key, figures in by_page.items() if key in cited for figure in figures]
        if matched:
            assigned.update((figure.doc_name, figure.page_number) for figure in matched)
        section.financial_evidence = matched

    leftover = [figure for key, figures in by_page.items() if key not in assigned for figure in figures]
    if leftover:
        keywords = ("financial", "metric", "kpi", "figure", "performance", "historical", "accounting")
        target = next((section for section in sections if section.financial_evidence), None)
        if target is None:
            target = next(
                (section for section in sections if any(keyword in section.title.lower() for keyword in keywords)),
                sections[0],
            )
        target.financial_evidence = list(target.financial_evidence) + leftover


def _aggregate_supported_claim_rate(sections: list[MemoSection]) -> float:
    supported = 0
    total = 0
    for sec in sections:
        if sec.verification_summary:
            supported += sec.verification_summary.supported
            total += sec.verification_summary.total_claims
        else:
            for c in sec.claims:
                total += 1
                if c.status == "supported":
                    supported += 1
    return supported / max(total, 1)
