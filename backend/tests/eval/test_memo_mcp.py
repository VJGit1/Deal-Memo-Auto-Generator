from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from dmag.config import TEMPLATE_PATH
from dmag.exporter import Exporter
from dmag.schema import MemoOutput


@pytest.mark.asyncio
async def test_mcp_reads_a_real_export_over_stdio(tmp_path, expected_json):
    mcp = pytest.importorskip("mcp", reason="Install the optional MCP extra")
    from mcp.client.stdio import stdio_client

    memo = MemoOutput.model_validate(
        {
            "company_name": "Sample Deal",
            "sections": [
                {
                    "title": "Revenue",
                    "content": "Review the reported FY2024 revenue figures.",
                    "confidence_score": 0.75,
                    "claims": expected_json["claims"],
                    "evidence_chunks": expected_json["evidence_chunks"],
                    "financial_evidence": expected_json["financial_evidence"],
                },
                {
                    "title": "Source gap",
                    "content": "This section has an unverified claim.",
                    "confidence_score": 0,
                    "claims": [
                        {"id": "c1", "text": "Unknown sales", "citation_ids": ["e1"]}
                    ],
                },
            ],
            "flags": expected_json["reconciliation_flags"],
        }
    )
    export = Exporter(template_path=TEMPLATE_PATH, output_dir=tmp_path).export(memo)["json"]
    original_bytes = export.read_bytes()
    launch = mcp.StdioServerParameters(
        command=sys.executable,
        args=["-m", "dmag.mcp_server", str(export)],
        cwd=Path(__file__).resolve().parents[2],
    )

    async with stdio_client(launch) as (reader, writer), mcp.ClientSession(reader, writer) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        assert len(tools) == 5 and all(tool.annotations.readOnlyHint for tool in tools)

        async def call(name, arguments=None):
            result = await client.call_tool(name, arguments)
            assert not result.isError, result.content
            return result.structuredContent

        sections = await call("list_sections")
        assert sections["company_name"] == "Sample Deal"
        assert [section["section_number"] for section in sections["sections"]] == [1, 2]

        claims = await call("list_claims", {"section_number": 1, "status": "supported"})
        assert claims["claims"] and all(claim["status"] == "supported" for claim in claims["claims"])

        evidence = await call("get_claim_evidence", {"section_number": 1, "claim_id": "c1"})
        assert evidence["evidence"][0] == expected_json["evidence_chunks"][0]

        missing = await call("get_claim_evidence", {"section_number": 2, "claim_id": "c1"})
        assert missing["evidence"] == []
        assert missing["unresolved_citation_ids"] == ["e1"]

        flags = await call("list_financial_flags")
        assert flags["flags"] == expected_json["reconciliation_flags"]

        financials = await call("list_financial_evidence", {"section_number": 1})
        assert [item["value"] for item in financials["financial_evidence"]] == [
            item["value"] for item in expected_json["financial_evidence"]
        ]

        invalid = await client.call_tool("list_claims", {"section_number": 0})
        assert invalid.isError

    assert export.read_bytes() == original_bytes


@pytest.mark.asyncio
async def test_mcp_reads_two_live_jobs_through_the_dmag_api(tmp_path, monkeypatch):
    mcp = pytest.importorskip("mcp", reason="Install the optional MCP extra")
    import uvicorn
    from mcp.client.stdio import stdio_client

    from api import main
    from api.jobs import JobRecord

    jobs = {}
    for company, status in [("Deal A", "complete"), ("Deal B", "complete"), ("Deal C", "pending")]:
        job_id = str(uuid4())
        output_dir = tmp_path / job_id
        jobs[job_id] = JobRecord(
            job_id=job_id,
            raw_dir=output_dir / "raw",
            output_dir=output_dir,
            template_path=None,
            status=status,
            result={
                "memo": MemoOutput(company_name=company, sections=[], flags=[company]).model_dump(),
                "stats": {},
            },
        )
    monkeypatch.setattr(main, "get_job", jobs.get)

    server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", log_level="error"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        api_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        serve = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serve.done():
                        await serve
                    await asyncio.sleep(0.01)

            launch = mcp.StdioServerParameters(
                command=sys.executable,
                args=["-m", "dmag.mcp_server", "--api-url", api_url],
                cwd=Path(__file__).resolve().parents[2],
            )
            async with stdio_client(launch) as (reader, writer), mcp.ClientSession(reader, writer) as client:
                await client.initialize()
                first, second, pending = jobs
                for job_id, flag in [(first, "Deal A"), (second, "Deal B"), (first, "Deal A")]:
                    result = await client.call_tool("list_financial_flags", {"job_id": job_id})
                    assert not result.isError, result.content
                    assert result.structuredContent["flags"] == [flag]

                for job_id, error in [(pending, "still running"), (str(uuid4()), "not found")]:
                    result = await client.call_tool("list_sections", {"job_id": job_id})
                    assert result.isError and error in result.content[0].text

                missing_id = await client.call_tool("list_sections")
                assert missing_id.isError and "pass it as job_id" in missing_id.content[0].text
        finally:
            server.should_exit = True
            await serve
