"""
Human-in-the-loop review API.

Edit sections, re-verify claims via grounding, approve/override low-confidence
sections, and produce versioned exports after the approval gate clears.

Works with Redis-backed ``JobRecord`` from ``api.jobs`` (memo stored as JSON dict).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException
from google import genai
from pydantic import BaseModel, Field

from dmag.config import CONFIDENCE_THRESHOLD, TEMPLATE_PATH
from dmag.exporter import Exporter
from dmag.financial import Reconciler
from dmag.financial_gate import financial_blockers, financial_status
from dmag.financial_source import exact_normalized_value
from dmag.grounding import GroundingService
from dmag.pipeline import _aggregate_supported_claim_rate
from dmag.schema import MemoOutput, MemoSection

from api.jobs import JOB_TEMPLATE_FILENAME, JobRecord, get_job, save_result

router = APIRouter(prefix="/api/pipeline", tags=["review"])

REVIEW_STATE_FILE = "review_state.json"


# --- Request / response models ---


class ClaimEdit(BaseModel):
    id: str
    text: str
    citation_ids: list[str] = Field(default_factory=list)


class SectionPatch(BaseModel):
    content: str | None = None
    claims: list[ClaimEdit] | None = None


class SectionApproval(BaseModel):
    title: str
    override_reason: str | None = None


class ApproveRequest(BaseModel):
    approvals: list[SectionApproval]


class FinancialAcknowledgment(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


class FinancialEvidenceEdit(BaseModel):
    action: Literal["correct", "reject", "restore"]
    reason: str = Field(min_length=1, max_length=1000)
    value: str | None = Field(default=None, max_length=100)


# --- Job / memo helpers (Redis result is a dict) ---


def _require_job(job_id: str) -> JobRecord:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status in ("pending", "running"):
        raise HTTPException(status_code=409, detail="Pipeline still running")
    if job.status == "error":
        raise HTTPException(status_code=500, detail=job.error or "Pipeline failed")
    if not job.result or "memo" not in job.result:
        raise HTTPException(status_code=500, detail="No result available")
    return job


def get_memo(job: JobRecord) -> MemoOutput:
    assert job.result is not None
    return MemoOutput.model_validate(job.result["memo"])


def set_memo(job: JobRecord, memo: MemoOutput, *, supported_claim_rate: float | None = None) -> None:
    """Persist memo (and optional claim-rate) back into Redis result payload."""
    assert job.result is not None
    job.result["memo"] = memo.model_dump()
    if supported_claim_rate is not None:
        stats = job.result.setdefault("stats", {})
        stats["supported_claim_rate"] = supported_claim_rate
    save_result(job.job_id, job.result)


def _review_path(job: JobRecord) -> Path:
    return Path(job.output_dir) / REVIEW_STATE_FILE


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_section_state() -> dict[str, Any]:
    return {
        "approved": False,
        "override_reason": None,
        "approved_at": None,
    }


def _build_initial_state(job: JobRecord) -> dict[str, Any]:
    memo = get_memo(job)
    return {
        "export_version": 0,
        "sections": {sec.title: _default_section_state() for sec in memo.sections},
        "export_history": [],
        "updated_at": _utc_now(),
    }


def load_review_state(job: JobRecord) -> dict[str, Any]:
    path = _review_path(job)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = _build_initial_state(job)

    memo_titles = {sec.title for sec in get_memo(job).sections}
    sections = data.setdefault("sections", {})
    for title in memo_titles:
        if title not in sections:
            sections[title] = _default_section_state()
    for orphan in list(sections.keys()):
        if orphan not in memo_titles:
            del sections[orphan]

    data.setdefault("export_version", 0)
    data.setdefault("export_history", [])
    return data


def save_review_state(job: JobRecord, state: dict[str, Any]) -> None:
    state["updated_at"] = _utc_now()
    path = _review_path(job)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


def seed_review_state(job_id: str) -> None:
    """Create review_state.json after pipeline complete (called from RQ worker)."""
    job = get_job(job_id)
    if not job or not job.result:
        return
    state = load_review_state(job)
    save_review_state(job, state)


def _find_section(job: JobRecord, title: str) -> tuple[int, MemoSection, MemoOutput]:
    decoded = unquote(title)
    memo = get_memo(job)
    for i, sec in enumerate(memo.sections):
        if sec.title == decoded or sec.title == title:
            return i, sec, memo
    raise HTTPException(status_code=404, detail=f"Section not found: {decoded}")


def section_needs_review(sec: MemoSection, threshold: float = CONFIDENCE_THRESHOLD) -> bool:
    return sec.confidence_score < threshold


def pending_review_titles(job: JobRecord, state: dict[str, Any] | None = None) -> list[str]:
    state = state or load_review_state(job)
    pending: list[str] = []
    for sec in get_memo(job).sections:
        if not section_needs_review(sec):
            continue
        st = state.get("sections", {}).get(sec.title) or _default_section_state()
        if st.get("approved") or st.get("override_reason"):
            continue
        pending.append(sec.title)
    return pending


def financial_acknowledged(job: JobRecord, state: dict[str, Any], status: dict[str, Any] | None = None) -> bool:
    """True when open financial items are absent or a reviewer acknowledged this exact set."""
    status = status or financial_status(get_memo(job))
    if not status["open_items"]:
        return True
    ack = state.get("financial_acknowledgment") or {}
    return bool(ack.get("reason")) and ack.get("signature") == status["signature"]


def export_blockers(job: JobRecord, state: dict[str, Any] | None = None) -> list[str]:
    """Plain-language reasons export is blocked; empty when export is allowed."""
    state = state if state is not None else load_review_state(job)
    memo = get_memo(job)
    status = financial_status(memo)
    reasons = []
    unsupported = financial_blockers(memo)
    if unsupported:
        reasons.append(
            f"Financial statements without verified evidence in {', '.join(unsupported)}."
        )
    if not financial_acknowledged(job, state, status):
        reasons.append(
            f"{status['open_items']} unresolved financial item(s). Resolve them or acknowledge them with a reason."
        )
    pending = pending_review_titles(job, state)
    if pending:
        reasons.append(f"Low-confidence sections need approval: {', '.join(pending)}.")
    return reasons


def export_allowed(job: JobRecord, state: dict[str, Any] | None = None) -> bool:
    return not export_blockers(job, state)


def assert_export_allowed(job: JobRecord, state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state or load_review_state(job)
    memo = get_memo(job)
    financial = financial_blockers(memo)
    if financial:
        raise HTTPException(status_code=403, detail={
            "message": "Export blocked by financial statements that lack verified evidence.",
            "pending_sections": list(financial),
        })
    if not financial_acknowledged(job, state):
        raise HTTPException(status_code=403, detail={
            "message": "Export blocked until unresolved financial items are resolved or acknowledged with a reason.",
            "pending_sections": [],
        })
    pending = pending_review_titles(job, state)
    if pending:
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Export blocked until low-confidence sections are approved or overridden",
                "pending_sections": pending,
            },
        )
    return state


def review_payload(job: JobRecord, state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state or load_review_state(job)
    memo = get_memo(job)
    pending = pending_review_titles(job, state)
    financial = financial_blockers(memo)
    summary = financial_status(memo)
    blockers = export_blockers(job, state)
    return {
        "review_state": state,
        "pending_sections": pending,
        "export_allowed": not blockers,
        "export_blockers": blockers,
        "financial_blockers": financial,
        "financial_summary": {
            **summary,
            "acknowledged": bool(summary["open_items"]) and financial_acknowledged(job, state, summary),
            "acknowledgment": state.get("financial_acknowledgment"),
        },
        "export_version": state.get("export_version", 0),
        "confidence_threshold": CONFIDENCE_THRESHOLD,
    }


def _persist_memo(job: JobRecord, memo: MemoOutput) -> float:
    """Update the editable draft and its claim rate."""
    exporter = Exporter(
        template_path=_template_for(job),
        output_dir=job.output_dir,
        confidence_threshold=CONFIDENCE_THRESHOLD,
    )
    memo.evidence_appendix = exporter.build_appendix(list(memo.sections))
    supported_claim_rate = _aggregate_supported_claim_rate(memo.sections)

    meta_path = exporter.output_json
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(memo.model_dump(), indent=2, default=str), encoding="utf-8")
    set_memo(job, memo, supported_claim_rate=supported_claim_rate)
    return supported_claim_rate


def _template_for(job: JobRecord) -> Path:
    if job.template_path:
        retained_template = job.output_dir / JOB_TEMPLATE_FILENAME
        if retained_template.is_file():
            return retained_template
        if job.template_path.is_file():
            return job.template_path
    return TEMPLATE_PATH


def _gemini_client():
    from dmag.gemini_client import gemini_api_key

    key = gemini_api_key()
    if not key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY not set")
    return genai.Client(api_key=key)


# --- Endpoints ---


@router.get("/{job_id}/review")
async def get_review(job_id: str) -> dict[str, Any]:
    job = _require_job(job_id)
    state = load_review_state(job)
    save_review_state(job, state)
    return review_payload(job, state)


@router.patch("/{job_id}/financial-evidence/{observation_id}")
async def edit_financial_evidence(job_id: str, observation_id: str, body: FinancialEvidenceEdit):
    job = _require_job(job_id)
    memo = get_memo(job)
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Explain the evidence correction.")
    evidence = [figure for section in memo.sections for figure in section.financial_evidence]
    figure = next((item for item in evidence if item.observation_id == observation_id), None)
    if figure is None:
        raise HTTPException(status_code=404, detail="Financial observation not found")
    if body.action == "correct" and not (body.value and body.value.strip()):
        raise HTTPException(status_code=400, detail="Enter the proposed figure.")
    old_status = figure.validation_status
    if body.action == "correct":
        # Retain the exact printed value. A materially different proposed value
        # must acquire an independent source anchor before it can be exported.
        proposed = exact_normalized_value(body.value, figure.scale)
        original = exact_normalized_value(str(figure.value), figure.scale)
        figure.validation_status = "verified" if proposed is not None and proposed == original else "unresolved"
    else:
        figure.validation_status = "rejected" if body.action == "reject" else "verified"
    memo.financial_review_history.append({
        "observation_id": observation_id, "action": body.action, "previous_status": old_status,
        "status": figure.validation_status, "proposed_value": body.value, "reason": reason, "reviewed_at": _utc_now(),
        "previous_reconciliation_flags": list(memo.flags),
    })
    reconciler = Reconciler()
    _, memo.flags = reconciler.reconcile(evidence)
    memo.financial_comparison_pairs = reconciler.comparable_pairs
    state = load_review_state(job)
    for title, section_state in state["sections"].items():
        if _section_uses_figure(memo, title, figure):
            section_state.update(_default_section_state())
    _persist_memo(job, memo)
    save_review_state(job, state)
    return review_payload(job, state)


@router.patch("/{job_id}/sections/{title}")
async def patch_section(job_id: str, title: str, body: SectionPatch) -> dict[str, Any]:
    """Edit section content and/or claims. Clears approval for that section."""
    job = _require_job(job_id)
    idx, sec, memo = _find_section(job, title)

    if body.content is None and body.claims is None:
        raise HTTPException(status_code=400, detail="Provide content and/or claims to update")

    data = sec.model_dump()
    content_changed = body.content is not None and body.content != sec.content
    claim_inputs = [claim.model_dump(exclude={"status"}) for claim in sec.claims]
    submitted_claims = (
        [claim.model_dump() for claim in body.claims] if body.claims is not None else claim_inputs
    )
    state = load_review_state(job)
    if not content_changed and submitted_claims == claim_inputs:
        return {
            "section": sec.model_dump(),
            "supported_claim_rate": _aggregate_supported_claim_rate(memo.sections),
            **review_payload(job, state),
        }

    if body.content is not None:
        data["content"] = body.content
    data["claims"] = submitted_claims
    data["verification_summary"] = None
    data["confidence_score"] = 0.0

    updated = MemoSection.model_validate(data)
    sections = list(memo.sections)
    sections[idx] = updated
    memo.sections = sections

    st = state["sections"].setdefault(updated.title, _default_section_state())
    st.update(_default_section_state())
    if content_changed:
        st["needs_claim_extraction"] = True
    save_review_state(job, state)
    rate = _persist_memo(job, memo)

    return {
        "section": updated.model_dump(),
        "supported_claim_rate": rate,
        **review_payload(job, state),
    }


@router.post("/{job_id}/sections/{title}/reverify")
async def reverify_section(job_id: str, title: str) -> dict[str, Any]:
    """Re-run claim grounding only (extract if needed + verify against evidence quotes)."""
    job = _require_job(job_id)
    idx, sec, memo = _find_section(job, title)

    client = _gemini_client()
    grounding = GroundingService(client)

    state = load_review_state(job)
    st = state["sections"].setdefault(sec.title, _default_section_state())
    existing = None if st.get("needs_claim_extraction") else sec.claims
    claims = grounding.extract_claims(sec.content, sec.evidence_chunks, existing=existing)
    claims = grounding.verify_claims(claims, sec.evidence_chunks)
    summary = grounding.build_summary(claims)
    confidence = grounding.confidence_from_claims(claims)
    content = grounding.bracket_unsupported(sec.content, claims)

    data = sec.model_dump()
    data["content"] = content
    data["claims"] = [c.model_dump() for c in claims]
    data["verification_summary"] = summary.model_dump()
    data["confidence_score"] = confidence
    updated = MemoSection.model_validate(data)

    sections = list(memo.sections)
    sections[idx] = updated
    memo.sections = sections
    rate = _persist_memo(job, memo)
    st.update(_default_section_state())
    st.pop("needs_claim_extraction", None)
    save_review_state(job, state)

    return {
        "section": updated.model_dump(),
        "supported_claim_rate": rate,
        **review_payload(job, state),
    }


@router.post("/{job_id}/approve")
async def approve_sections(job_id: str, body: ApproveRequest) -> dict[str, Any]:
    """
    Mark sections approved. Low-confidence sections clear the export gate when
    approved, or when overridden with a non-empty override_reason.
    """
    job = _require_job(job_id)
    if not body.approvals:
        raise HTTPException(status_code=400, detail="approvals list is required")

    state = load_review_state(job)
    memo_by_title = {sec.title: sec for sec in get_memo(job).sections}

    for item in body.approvals:
        title = item.title
        if title not in memo_by_title:
            raise HTTPException(status_code=404, detail=f"Section not found: {title}")
        reason = (item.override_reason or "").strip() or None

        st = state["sections"].setdefault(title, _default_section_state())
        st["approved"] = True
        st["override_reason"] = reason
        st["approved_at"] = _utc_now()

    save_review_state(job, state)
    return review_payload(job, state)


@router.post("/{job_id}/acknowledge-financial")
async def acknowledge_financial(job_id: str, body: FinancialAcknowledgment) -> dict[str, Any]:
    """Record that a reviewer accepts the current set of unresolved financial items.

    The acknowledgment is tied to the exact counts, so any later change to the
    financial evidence invalidates it.
    """
    job = _require_job(job_id)
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Explain why the unresolved items are acceptable.")
    status = financial_status(get_memo(job))
    if not status["open_items"]:
        raise HTTPException(status_code=400, detail="There are no unresolved financial items.")
    state = load_review_state(job)
    state["financial_acknowledgment"] = {
        "reason": reason, "signature": status["signature"],
        "open_items": status["open_items"], "acknowledged_at": _utc_now(),
    }
    save_review_state(job, state)
    return review_payload(job, state)


@router.post("/{job_id}/export")
async def export_versioned(job_id: str) -> dict[str, Any]:
    """Produce next versioned export when the approval gate is clear."""
    job = _require_job(job_id)
    state = assert_export_allowed(job)
    memo = get_memo(job)

    next_version = int(state.get("export_version", 0) or 0) + 1
    exporter = Exporter(
        template_path=_template_for(job),
        output_dir=job.output_dir,
        confidence_threshold=CONFIDENCE_THRESHOLD,
    )
    paths = exporter.export(
        memo,
        version=next_version,
        review_state=state,
    )

    state["export_version"] = next_version
    state.setdefault("export_history", []).append(
        {
            "version": next_version,
            "exported_at": _utc_now(),
            "docx": paths["docx"].name,
            "json": paths["json"].name,
            "decisions": {
                title: dict(st) for title, st in state.get("sections", {}).items()
            },
        }
    )
    save_review_state(job, state)

    return {
        "export_version": next_version,
        "docx": paths["docx"].name,
        "json": paths["json"].name,
        "download_urls": {
            "docx": f"/api/pipeline/{job.job_id}/download/docx?version={next_version}",
            "json": f"/api/pipeline/{job.job_id}/download/json?version={next_version}",
        },
        **review_payload(job, state),
    }


def _section_uses_figure(memo: MemoOutput, title: str, figure) -> bool:
    section = next((item for item in memo.sections if item.title == title), None)
    if section is None:
        return False
    if any(item.observation_id == figure.observation_id for item in section.financial_evidence
           if figure.observation_id):
        return True
    if any(citation.doc == figure.doc_name and citation.page == figure.page_number
           for citation in section.citations):
        return True
    return figure.metric_name.casefold() in section.content.casefold() and str(figure.value) in section.content


def resolve_download_path(job: JobRecord, kind: str, version: int | None = None) -> Path:
    """Resolve docx/json path for download. kind: 'docx' | 'json'.

    Already-exported versions are immutable snapshots and are served without
    re-running the current export gate. Unversioned drafts still require a clear gate.
    """
    state = load_review_state(job)
    out = Path(job.output_dir)
    recorded = int(state.get("export_version", 0) or 0)
    ver = version if version is not None else recorded

    if version is not None or recorded > 0:
        if ver < 1 or ver > recorded:
            raise HTTPException(status_code=404, detail="Export version not found")
        suffix = ".docx" if kind == "docx" else "_metadata.json"
        return out / f"final_memo_v{ver}{suffix}"

    assert_export_allowed(job, state)
    if get_memo(job).strict_financial_validation:
        raise HTTPException(status_code=404, detail="Create a versioned export first.")

    assert job.result is not None
    if kind == "docx":
        draft = out / "final_memo.docx"
        if draft.exists():
            return draft
        return Path(job.result["output_docx"])
    draft_json = out / "final_memo_metadata.json"
    if draft_json.exists():
        return draft_json
    return Path(job.result["output_json"])
