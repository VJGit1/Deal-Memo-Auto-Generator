from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from fastapi.testclient import TestClient

from api import jobs, main, review
from dmag import pipeline
from dmag.exporter import Exporter
from dmag.schema import Citation, Claim, FinancialEvidence, FinancialSource, MemoOutput, MemoSection


@pytest.fixture
def completed_job(tmp_path, monkeypatch):
    job = jobs.JobRecord("review-job", tmp_path / "raw", tmp_path / "out", None, status="complete")
    memo = MemoOutput(
        company_name="Acme Robotics",
        sections=[
            MemoSection(
                title="Executive Summary",
                content="Acme makes robots.",
                confidence_score=1.0,
                claims=[Claim(id="c1", text="Acme makes robots.", status="supported")],
            )
        ],
    )
    paths = Exporter(output_dir=job.output_dir).export(memo)
    job.result = {
        "memo": memo.model_dump(),
        "stats": {"supported_claim_rate": 1.0},
        "output_docx": str(paths["docx"]),
        "output_json": str(paths["json"]),
    }
    monkeypatch.setattr(main, "get_job", lambda _: job)
    monkeypatch.setattr(review, "get_job", lambda _: job)
    monkeypatch.setattr(review, "save_result", lambda *_: None)
    return job


@pytest.fixture
def review_api(completed_job):
    return TestClient(main.app), f"/api/pipeline/{completed_job.job_id}"


def test_proposed_correction_preserves_printed_value_and_blocks_release(review_api, completed_job):
    client, url = review_api
    memo = review.get_memo(completed_job)
    memo.strict_financial_validation = True
    section = memo.sections[0]
    section.content = "Revenue was $5 million in 2024."
    section.citations = [Citation(doc="document.pdf", page=1)]
    section.financial_evidence = [FinancialEvidence(
        metric_name="Revenue", value="$5 million", fiscal_year="2024", doc_name="document.pdf",
        page_number=1, source_quote=section.content, currency="$", scale=1_000_000,
        source=FinancialSource(chunk_id="source", period_label="2024", bbox=(10, 10, 20, 20)),
        observation_id="revenue-2024", validation_status="verified",
    )]
    review.set_memo(completed_job, memo)
    endpoint = f"{url}/financial-evidence/revenue-2024"
    correction = client.patch(endpoint, json={"action": "correct", "value": "$6M", "reason": "Check the amount."})
    assert correction.status_code == 200
    assert correction.json()["financial_blockers"] == {section.title: [section.content]}
    assert client.post(f"{url}/export").status_code == 403
    updated = review.get_memo(completed_job)
    assert updated.sections[0].financial_evidence[0].value == "$5 million"
    assert updated.financial_review_history[-1]["proposed_value"] == "$6M"
    restored = client.patch(endpoint, json={"action": "restore", "reason": "The PDF shows $5M."})
    assert restored.json()["export_allowed"] is True
    assert client.post(f"{url}/export").status_code == 200


def test_figure_edit_clears_only_sections_that_use_the_figure(review_api, completed_job):
    client, url = review_api
    memo = review.get_memo(completed_job)
    memo.strict_financial_validation = True
    financial = memo.sections[0]
    financial.content = "Revenue was $5 million in 2024."
    financial.citations = [Citation(doc="document.pdf", page=1)]
    financial.financial_evidence = [FinancialEvidence(
        metric_name="Revenue", value="$5 million", fiscal_year="2024", doc_name="document.pdf",
        page_number=1, source_quote=financial.content, currency="$", scale=1_000_000,
        source=FinancialSource(chunk_id="source", period_label="2024", bbox=(10, 10, 20, 20)),
        observation_id="revenue-2024", validation_status="verified",
    )]
    memo.sections.append(MemoSection(title="Market", content="The market is fragmented.", confidence_score=1.0))
    review.set_memo(completed_job, memo)
    approvals = {"approvals": [{"title": financial.title}, {"title": "Market"}]}
    assert client.post(f"{url}/approve", json=approvals).status_code == 200

    edited = client.patch(
        f"{url}/financial-evidence/revenue-2024",
        json={"action": "reject", "reason": "Printed total is a subtotal."},
    )
    assert edited.status_code == 200
    sections = edited.json()["review_state"]["sections"]
    assert sections[financial.title]["approved"] is False
    assert sections["Market"]["approved"] is True


def test_narrative_edit_blocks_export_and_reextracts_claims(review_api, monkeypatch):
    client, url = review_api
    title = "Executive Summary"
    section_url = f"{url}/sections/{title}"
    new_fact = "Acme opened a factory."
    old_claim = {"id": "c1", "text": "Acme makes robots.", "status": "supported"}
    approval = client.post(f"{url}/approve", json={"approvals": [{"title": title}]})
    assert approval.status_code == 200

    edited = client.patch(section_url, json={"content": new_fact, "claims": [old_claim]})
    assert edited.status_code == 200
    payload = edited.json()
    assert payload["section"]["confidence_score"] == 0
    assert payload["section"]["verification_summary"] is None
    assert payload["section"]["claims"][0]["status"] == "insufficient"
    assert payload["supported_claim_rate"] == 0
    assert payload["pending_sections"] == [title]
    assert payload["review_state"]["sections"][title]["approved"] is False
    assert client.post(f"{url}/export").status_code == 403

    # Another save with unchanged text must preserve the need to extract from it.
    edited_again = client.patch(section_url, json={"content": new_fact, "claims": [old_claim]})
    assert edited_again.status_code == 200

    extraction_calls = []

    def extract(self, content, evidence, existing=None):
        extraction_calls.append((content, existing))
        return [Claim(id="c1", text=new_fact)]

    monkeypatch.setattr(review, "_gemini_client", lambda: None)
    monkeypatch.setattr(review.GroundingService, "extract_claims", extract)
    result = client.post(f"{section_url}/reverify")
    assert result.status_code == 200
    assert extraction_calls == [(new_fact, None)]
    assert result.json()["section"]["claims"][0]["text"] == new_fact
    assert result.json()["export_allowed"] is False


def test_claim_edit_invalidates_score_without_discarding_the_edit(review_api, monkeypatch):
    client, url = review_api
    section_url = f"{url}/sections/Executive Summary"
    claim_text = "Acme sells robots."
    edited = client.patch(
        section_url, json={"claims": [{"id": "c1", "text": claim_text, "status": "supported"}]}
    )
    assert edited.status_code == 200
    assert edited.json()["section"]["claims"][0]["status"] == "insufficient"
    assert edited.json()["export_allowed"] is False

    monkeypatch.setattr(review, "_gemini_client", lambda: None)
    result = client.post(f"{section_url}/reverify")
    assert result.status_code == 200
    assert result.json()["section"]["claims"][0]["text"] == claim_text


def test_review_edits_leave_published_versions_intact(review_api, completed_job):
    client, url = review_api
    title = "Executive Summary"
    approvals = {"approvals": [{"title": title, "override_reason": "Reviewed against the source"}]}
    assert client.post(f"{url}/approve", json=approvals).status_code == 200
    exported = client.post(f"{url}/export")
    assert exported.status_code == 200
    assert exported.json()["export_version"] == 1
    v1_json = exported.json()["download_urls"]["json"]
    v1_docx = exported.json()["download_urls"]["docx"]
    published_json = client.get(v1_json)
    published_docx = client.get(v1_docx)
    assert published_json.json()["review"]["sections"][title]["approved"]

    # Existing jobs can still have their latest export paths in Redis.
    completed_job.result["output_json"] = str(completed_job.output_dir / exported.json()["json"])
    completed_job.result["output_docx"] = str(completed_job.output_dir / exported.json()["docx"])
    edited = client.patch(f"{url}/sections/{title}", json={"content": "New draft text."})
    assert edited.status_code == 200
    assert client.get(v1_json).content == published_json.content
    assert client.post(f"{url}/export").status_code == 403
    assert client.post(f"{url}/approve", json=approvals).status_code == 200

    second_export = client.post(f"{url}/export")
    assert second_export.status_code == 200
    assert second_export.json()["export_version"] == 2
    assert client.get(v1_json).content == published_json.content
    assert client.get(v1_docx).content == published_docx.content
    assert client.get(second_export.json()["download_urls"]["json"]).json()["sections"][0]["content"] == "New draft text."
    assert client.get(f"{url}/download/json?version=99").status_code == 404


def test_result_returns_conflict_while_pipeline_is_running(completed_job):
    client = TestClient(main.app)
    completed_job.status = "running"
    response = client.get(f"/api/pipeline/{completed_job.job_id}/result")
    assert response.status_code == 409
    assert "still running" in response.json()["detail"]


def test_worker_retains_custom_template_for_review_export(review_api, completed_job, monkeypatch):
    client, url = review_api
    job = completed_job
    job.raw_dir.mkdir()
    job.template_path = job.raw_dir / jobs.JOB_TEMPLATE_FILENAME
    template = Document()
    template.add_paragraph("Custom template for {{ COMPANY_NAME }}")
    template.save(job.template_path)

    def run_pipeline(*, template_path, output_dir, **kwargs):
        memo = review.get_memo(job)
        paths = Exporter(template_path=template_path, output_dir=output_dir).export(memo)
        return SimpleNamespace(
            memo=memo, doc_count=1, chunk_count=1, section_count=1, flag_count=0,
            supported_claim_rate=1.0, output_docx=paths["docx"], output_json=paths["json"],
        )

    def set_complete(job_id, payload):
        job.status = "complete"
        job.result = payload

    monkeypatch.setattr(jobs, "get_job", lambda _: job)
    monkeypatch.setattr(jobs, "gemini_key_present", lambda: True)
    monkeypatch.setattr(jobs, "set_status", lambda *_: None)
    monkeypatch.setattr(jobs, "push_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, "set_complete", set_complete)
    monkeypatch.setattr(pipeline, "run_pipeline", run_pipeline)
    jobs.execute_pipeline(job.job_id)
    assert not job.raw_dir.exists()

    exported = client.post(f"{url}/export")
    assert exported.status_code == 200
    final_docx = Document(Path(job.output_dir) / exported.json()["docx"])
    assert [paragraph.text for paragraph in final_docx.paragraphs] == ["Custom template for Acme Robotics"]
