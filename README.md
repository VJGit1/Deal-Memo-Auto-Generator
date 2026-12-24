# DMAG — Deal Memo Auto Generator

**DMAG turns a due diligence packet into a cited, reviewable investment memo draft.** It parses PDFs, spreadsheets and notes, drafts each memo section with a grounded retrieve–draft–verify loop, ties every financial figure to a specific source cell or sentence, and blocks export until a reviewer has resolved what the system could not verify.

[![Python](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg?logo=fastapi&logoColor=white)](backend/api/)
[![React](https://img.shields.io/badge/react-18.3-61dafb.svg?logo=react&logoColor=black)](frontend/)
[![Queue](https://img.shields.io/badge/queue-Redis%20%7C%20RQ-red.svg?logo=redis&logoColor=white)](backend/api/worker.py)
[![Model](https://img.shields.io/badge/model-Gemini-4285F4.svg?logo=google&logoColor=white)](backend/dmag/gemini_client.py)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

## The problem

Analysts spend hours converting CIMs, financial statements, tax returns and meeting notes into a structured memo. A useful draft has to be auditable: every material claim must trace to a quote, and every number to the exact cell or sentence it came from. Fluent text generated from retrieved passages is not enough, because unsupported claims and mismatched figures look as convincing as correct ones.

DMAG automates the drafting and the evidence trail. It does not make investment recommendations or assign risk ratings.

## Capabilities

- **Multi-format ingestion.** PDF (native text and tables, with optional local OCR for image regions), Excel, CSV, Word and plain text, with per-page and per-sheet readability tracking.
- **Hybrid retrieval.** Dense embeddings in Chroma and BM25 over the same chunks, fused with Reciprocal Rank Fusion.
- **Grounded section drafting.** Each claim is checked against only the excerpts it cites. Unsupported claims trigger targeted re-retrieval and are bracketed if they remain unsupported.
- **Financial verification.** A figure enters the evidence ledger only when its metric, period and amount match the source table cell or sentence. Unverified figures are routed to a review queue and kept out of the export.
- **Cross-document reconciliation.** Comparable figures from different documents are normalized (units, scale, period labels) and flagged when they disagree beyond a 1% tolerance.
- **Review console and export gate.** Edit, re-verify, approve or override sections, correct figures with a reason, then export a versioned Word memo with a citation appendix and JSON metadata.
- **Evidence over MCP.** A read-only MCP server exposes sections, claims, citations and financial evidence to MCP-compatible clients.

## Architecture

```mermaid
flowchart TD
    User([Analyst]) --> Console["React review console"]
    Console -->|"REST + SSE"| API["FastAPI"]
    API -->|enqueue| Queue[("Redis + RQ")]
    Queue --> Worker["Pipeline worker"]

    subgraph Pipeline["Job pipeline"]
        Ingest["Ingest and parse<br/>PDF · XLSX · CSV · DOCX · TXT"] --> Index["Chunk and index<br/>Chroma + BM25, fused with RRF"]
        Index --> Template["Read section headings<br/>from memo template"]
        Template --> Agent["Per-section agent loop<br/>retrieve → draft → verify → repair"]
        Agent --> Finance["Financial extraction<br/>and source verification"]
        Finance --> Reconcile["Cross-document reconciliation"]
    end

    Worker --> Ingest
    Reconcile --> Store[("Job result and review state")]
    Store --> Console
    Console -->|"edit · reverify · approve · correct"| API
    API --> Gate{"Export gate"}
    Gate --> Export["Versioned DOCX + JSON + citation appendix"]
```

### Execution workflow

Each upload becomes a job processed by an RQ worker, with progress streamed to the console over Server-Sent Events. The pipeline is a fixed sequence of stages:

1. **Ingest** every supported file and record which pages and sheets were readable.
2. **Index** text and table chunks for hybrid retrieval.
3. **Map the template**: section headings are read from the memo template.
4. **Draft each section** with the agent loop described below.
5. **Extract and verify financial figures** against their source.
6. **Reconcile** comparable figures across documents.
7. **Build the evidence appendix** and write a draft export.

### Section agent loop

For each section, the loop retrieves the most relevant chunks, asks the model for a structured draft with claims and citation IDs, and has a closed-book judge label each claim `supported`, `unsupported`, `contradicted` or `insufficient` using only its cited excerpts. If any claim is not supported, the loop writes a follow-up query, re-retrieves and drafts again, for a bounded number of rounds. Section confidence is the share of supported claims, and any section with an unsupported claim falls below the review threshold.

## Document intelligence and financial verification

Financial figures follow a stricter path than narrative text:

- **Local extraction first.** Native PDF tables, whitespace-aligned statements and spreadsheet cells are read deterministically. Model extraction is limited to excerpts that remain unresolved, within a per-job call budget (configurable, including a fully local mode).
- **Source checks for every figure.** Whether a figure was found locally or proposed by a model, it must match the row label, the period header and the printed amount in the same source cell or sentence. Scale and currency come from the table context, and conflicting scales or currencies are rejected.
- **Charts and scanned regions.** A vision step may propose values for chart or image regions, but a proposal survives only if the printed amount, period label and metric words are found on the page. Even then, it remains unresolved until a reviewer confirms it. Values are never estimated from bar heights.
- **Memo-level gate.** Sentences in the memo that state financial amounts without matching verified evidence are blocked from export.

## Human-in-the-loop review

The review console keeps the memo central and treats evidence as supporting material:

- Per-section editing, re-verification and approval, with a required written reason for overriding a low-confidence section.
- Claim-level source traceability with the cited excerpt for each claim.
- A financial evidence table with links to the highlighted source region on the rendered PDF page.
- A review queue of figures that failed source checks, with the reason for each.
- Figure corrections recorded with a reason. A corrected value stays unresolved until it is independently grounded, and section approval cannot release it.

Export is blocked while a financial statement lacks verified evidence, while unresolved financial items have not been acknowledged with a reason, or while a low-confidence section has not been approved. Each export writes `final_memo_v{n}.docx` and matching metadata that records reviewer decisions.

## Evaluation

Results below were measured on the current code. Each check answers a different question, so the results should not be combined into one score.

| Check | What it measures | Result |
| --- | --- | --- |
| Offline test suite | Schema, normalization, ingestion, source checks, review and export rules, MCP server | 100 passed, 1 skipped (the live-API test) |
| Gold-deal regression (replayed model responses) | Pipeline behavior on a fixed small packet | Passes: claim support 0.75, the planted revenue discrepancy flagged with no false flags |
| CIM development fixture (offline extractor) | Correctly cited figures in labeled regions of a parser-development PDF | 41 of 67 labeled figures; 85 additional figures in the scored region have no label |
| Public held-out pages (earlier local-extractor pilot) | Correctly cited figures on frozen pages from public filings | 6 of 47 labeled native values; precision 50%, recall 12.8% |

The development fixture is not held out. The held-out result comes from an earlier pilot of the local extractor. The current extractor has not been re-measured on those pages, and the model-assisted and vision paths have not been evaluated on held-out data. Per-case results: [docs/CIM_BENCHMARK.md](docs/CIM_BENCHMARK.md) and [docs/FINANCIAL_LOCAL.md](docs/FINANCIAL_LOCAL.md).

## Technology stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+, FastAPI, Pydantic, Server-Sent Events |
| Jobs | Redis, RQ |
| Models | Google Gemini (generation, claim verification, embeddings) |
| Retrieval | ChromaDB, rank-bm25, Reciprocal Rank Fusion |
| Documents | pdfplumber, openpyxl, pandas, python-docx, docxtpl, optional Tesseract OCR |
| Frontend | React 18, TypeScript, Vite |
| Interop | Model Context Protocol (read-only evidence server) |

## Quick start

**Prerequisites:** Python 3.11+, Node.js 18+, Docker Desktop (for Redis, or any Redis reachable at `REDIS_URL`), and a [Gemini API key](https://aistudio.google.com/apikey). Tesseract is optional and is only used for image-only PDF regions.

```bash
git clone https://github.com/VJGit1/Deal-Memo-Auto-Generator.git
cd Deal-Memo-Auto-Generator
python scripts/setup.py    # creates ./venv, installs backend and frontend, creates .env
# set GEMINI_API_KEY in .env
python scripts/start.py    # starts Redis, the worker, the API and the frontend
```

Open the URL printed by Vite (normally `http://localhost:5173`), upload documents in the Deal Room and, optionally, a `.docx` memo template.

To run the offline checks (no API key or Redis required):

```bash
cd backend
../venv/bin/python -m pytest tests -q          # Windows: ..\venv\Scripts\python.exe
../venv/bin/python -m evals.run_eval
```

Configuration options are listed in [`.env.example`](.env.example). A guided walkthrough is in [docs/DEMO.md](docs/DEMO.md).

## Limitations

- **Single model provider.** Generation, verification and embeddings use Gemini. There is no provider abstraction.
- **Fixed pipeline.** Orchestration is a fixed stage sequence with a bounded per-section repair loop, not an autonomous planner.
- **Template handling is heading-based.** Short paragraphs in an uploaded template become sections, but generated content appears only where the template contains matching placeholders such as `{{ SECTIONS_CONTENT }}`.
- **Financial recall is limited on complex layouts.** Charts, merged headers and tables whose metric names sit in column headers often end up in the review queue rather than the verified ledger.
- **The claim verifier is a model.** Its verdicts are a filter, not proof. The review step is required.
- **Local deployment only.** There is no authentication, multi-tenancy or hosted deployment.

## License

[MIT](LICENSE)
