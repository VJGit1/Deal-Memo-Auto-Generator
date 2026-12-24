# DMAG — Deal Memo Auto Generator

> **A due diligence prototype that drafts investment memos and links evidence to uploaded source documents.**

[![Python](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg?logo=fastapi&logoColor=white)](backend/api/)
[![React](https://img.shields.io/badge/react-18.3+-61dafb.svg?logo=react&logoColor=black)](frontend/)
[![Vite](https://img.shields.io/badge/vite-5.4+-646cff.svg?logo=vite&logoColor=white)](frontend/)
[![Queue](https://img.shields.io/badge/queue-Redis%20%7C%20RQ-red.svg?logo=redis&logoColor=white)](backend/api/worker.py)
[![Model](https://img.shields.io/badge/model-Gemini%20Flash-4285F4.svg?logo=google&logoColor=white)](backend/dmag/gemini_client.py)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

DMAG parses diligence PDFs, spreadsheets, and notes, drafts a six-section memo, and presents claims and financial figures for source review. Cross-document checks run when the job has comparable figures from multiple sources. Reviewers can inspect citations before exporting the memo.

---

## Diligence Console Workflow

```
┌───────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                     DMAG OPERATOR CONSOLE                                                 │
├─────────────────────────────────────┬─────────────────────────────────────┬───────────────────────────────┤
│          1. DEAL ROOM               │          2. HITL REVIEW             │         3. EXPORT GATE        │
│                                     │                                     │                               │
│  [+] CIM_AcmeCorp.pdf               │  Section: Key Financial Metrics     │  Status: Gated (Score ≥ 0.70)  │
│  [+] Financial_Model_FY24.xlsx      │  Confidence Score: 0.88 [VERIFIED]  │                               │
│  [+] Tax_Return_2024.txt            │                                     │  [✓] All 6 sections approved   │
│                                     │  "Revenue reached $52.9M in FY24."  │  [✓] 1 Discrepancy flagged    │
│  Template: Institutional PE Memo    │  └─ [SUPPORTED] ─ CIM.pdf p.12      │                               │
│  Processing: Semantic Chunking      │                                     │  Exports:                     │
│  Chroma Dense + BM25 Sparse Index   │  "Tax return reported $48.4M."      │  • final_memo_v1.docx         │
│  Status: Enqueued via Redis/RQ      │  └─ [FLAG] 8.51% discrepancy        │  • audit_appendix.json        │
└─────────────────────────────────────┴─────────────────────────────────────┴───────────────────────────────┘
```

*The 3-stage operator journey: Multi-format dropzone → Human-in-the-loop review with claim chips and numeric tolerance flags → Confidence-gated versioned Word `.docx` export.*
---

## AI Engineering Architecture

See [`docs/DEMO.md`](docs/DEMO.md) for a walkthrough of the architecture.

```mermaid
flowchart TD
    User([PE Associate / Analyst]) --> WebUI[React 18 + Vite Review Console]
    WebUI -->|REST / SSE Events| FastAPI[FastAPI Async API Gateway]

    subgraph Ingestion ["1. Multi-Format Ingestion & Hybrid Indexing"]
        Parser[Doc Parsers<br/>pdfplumber · pandas · docx]
        SemanticChunk[Semantic Chunking Engine<br/>Atomic Table Rows & Paragraphs]
        ChromaDB[(Chroma Vector Store<br/>Dense Embeddings)]
        BM25[BM25 Sparse Inverted Index<br/>Financial Lexical Matching]
        RRF[Reciprocal Rank Fusion<br/>Score Normalization & Merging]
    end

    subgraph AgentLoop ["2. Grounded Agentic Synthesis Loop"]
        TemplateMap[6-Section Institutional Map<br/>Query Expansion & Prompt Routing]
        DraftGen[Structured Section Generator<br/>Claims + Citation ID Extraction]
        Verifier[Closed-Book LLM-as-Judge<br/>Supported · Unsupported · Contradicted]
        RepairLoop{Coverage Gap or<br/>Unsupported Claims?}
        ReRetrieve[Targeted Re-retrieval<br/>Gap Query Formulation]
    end

    subgraph Reconciliation ["3. Numeric Tolerance & Reconciliation Engine"]
        FinanceExtract[Pydantic Metric Extractor<br/>Revenue · EBITDA · Margins]
        Normalizer[Numeric & Entity Normalizer<br/>Multipliers M/B · FY24→FY2024]
        ToleranceEngine[Relative Tolerance Matcher<br/>Cross-Doc Discrepancy Flagger]
    end

    subgraph Governance ["4. Human-in-the-Loop Gate & Versioned Delivery"]
        ReviewState[(Review State Store<br/>Confidence Score Calibration)]
        GateCheck{Confidence ≥ 0.70<br/>& Sections Approved?}
        DocxGen[docxtpl Word Template Renderer<br/>Institutional Typography & Styles]
        AuditTrail[Verbatim Citation Appendix<br/>Exact Quote & Page Mapping]
        Output[Versioned Package<br/>final_memo_v{n}.docx + CRM JSON]
    end

    FastAPI -->|Enqueue Task| RedisQueue[(Redis + RQ Job Queue)]
    RedisQueue --> RQWorker[RQ Worker / SimpleWorker]
    RQWorker --> Parser
    Parser --> SemanticChunk
    SemanticChunk --> ChromaDB & BM25
    ChromaDB & BM25 --> RRF
    RRF --> TemplateMap
    TemplateMap --> DraftGen
    DraftGen --> Verifier
    Verifier --> RepairLoop
    RepairLoop -->|Yes: ≤2 rounds| ReRetrieve --> DraftGen
    RepairLoop -->|No: Verified| FinanceExtract
    FinanceExtract --> Normalizer --> ToleranceEngine
    ToleranceEngine --> ReviewState
    ReviewState --> WebUI
    WebUI -->|Section Edits / Approval| ReviewState
    ReviewState --> GateCheck
    GateCheck -->|Blocked| WebUI
    GateCheck -->|Unlocked| DocxGen & AuditTrail --> Output
```

---

## 6-Section Institutional Template

DMAG maps extracted evidence into the standard institutional Private Equity investment memo template ([`backend/templates/memo_template.docx`](backend/templates/memo_template.docx)):

| Section | Diligence Scope & Core Headings | Target Documents | Primary Extracted Entities |
| :--- | :--- | :--- | :--- |
| **1. Executive Summary** | Deal background, transaction structure, enterprise valuation, revenue overview | CIM, Pitch Deck | Valuation multiples, transaction overview, company description |
| **2. Market & Industry** | TAM/SAM sizing, sector CAGRs, tailwinds, competitive positioning | Industry Reports, CIM | Market sizing, growth rates, barrier to entry, key competitors |
| **3. Business & Product** | Business model, revenue streams, core IP, customer retention | Product Briefs, CIM | Monetization model, gross retention, SKU breakdown |
| **4. Key Financial Metrics** | Historical and projected P&L tables, EBITDA adjustments, margins | Financial Model, Tax Filings | Revenue, EBITDA, CapEx, gross margins, growth CAGRs |
| **5. Management & Team** | Executive leadership, key roles, prior operational backgrounds | Bio Sheets, LinkedIn exports | C-suite tenure, prior exits, organizational depth |
| **6. Risks & Diligence** | Customer concentration, supplier dependency, regulatory scrutiny | Diligence Q&A, Contracts | Top-5 customer share, churn risk, legal disclosures |
| **Appendix: Audit Trail** | Verbatim quote mapping for every single asserted claim | Complete packet | Exact doc name, page number, verbatim supporting quote |

---

## Quickstart

### Prerequisites
* Python 3.11 or newer
* Node.js 18 or newer
* Docker Desktop, to run Redis (any Redis reachable at `REDIS_URL` also works)
* A Google Gemini API key ([get one](https://aistudio.google.com/apikey))
* Optional: [Tesseract OCR](https://github.com/tesseract-ocr/tesseract), only for scanned PDFs in local extraction mode

### Install and run (Windows, macOS, Linux)

```bash
git clone <this repository> && cd DMAG
python scripts/setup.py      # creates ./venv, installs backend + frontend, creates .env
# edit .env and set GEMINI_API_KEY
python scripts/start.py      # Redis (Docker), worker, API, frontend; Ctrl+C stops all
```

`setup.py` reports anything missing. `start.py` checks the API key, frontend dependencies and Redis before launching, and prints what to fix if one is missing. Open the URL Vite prints (normally `http://localhost:5173`). `GET http://localhost:8000/api/health` shows Redis and API-key status.

On Windows, `.\run_demo.ps1` still works as an alternative launcher.

### Manual startup

```bash
docker compose up -d                       # 1. Redis
cd backend
python -m venv ../venv                     # 2. backend (activate the venv first)
pip install -e ".[dev]"                    #    same as: pip install -r requirements.txt
python -m api.worker                       # 3. worker, terminal 1 (uses the right worker class per OS)
uvicorn api.main:app --reload --port 8000  # 4. API, terminal 2
cd ../frontend && npm install && npm run dev   # 5. frontend, terminal 3
```

### Troubleshooting
| Symptom | Fix |
| --- | --- |
| `GEMINI_API_KEY not set` | Copy `.env.example` to `.env` at the repository root and set the key. |
| Upload returns "Redis unavailable" | Start Docker Desktop and run `docker compose up -d`, or set `REDIS_URL` to a running Redis. |
| Job stays queued | The worker is not running. Use `scripts/start.py`, or start `python -m api.worker`. |
| Scanned PDFs yield no figures | Install Tesseract and set `DMAG_TESSERACT` if it is not on PATH. |

---

### Option C: Headless Batch Mode (CLI)

Process diligence packets locally without the web interface:
```bash
cd backend
# Windows: ..\venv\Scripts\python.exe -m dmag.app
# macOS/Linux: python -m dmag.app
```
Reads source documents from `backend/data/raw/` and outputs the compiled document to `backend/output/final_memo.docx`.

---

## DMAG Memo Evidence MCP

Ask an MCP client to find claims marked for review, trace a claim to its source
quote, or show where conflicting financial figures came from. In live mode, the
server reads the current result for the job ID you give it from the Review screen.
The same connection works for every job in your local DMAG app.

From the repository root on Windows, using the repo's `venv` and the Codex CLI:

```powershell
$dmagPython = (Resolve-Path .\venv\Scripts\python.exe).Path
& $dmagPython -m pip install -e '.\backend[mcp]'
codex mcp add dmag-evidence -- $dmagPython -m dmag.mcp_server --api-url http://127.0.0.1:8000
```

Start DMAG, upload a deal, and copy its Job ID from the Review screen. Open a new
Codex session and ask, “Use `dmag-evidence` for job `<job-id>` to show the source
quotes for the flagged figures.” Use another job ID to switch deals. The MCP client
receives the returned excerpts, so use deals you can share with that client.

To inspect a saved memo while DMAG is stopped, pass its exported JSON path in place
of `--api-url http://127.0.0.1:8000` when registering the server.

With the MCP and dev extras installed, `python -m pytest tests/eval/test_memo_mcp.py`
from `backend/` checks the connection against a DMAG export and the live result route.

## Testing & Evals

### 1. Pytest Unit & Integration Suite
Run the tests covering schema validation, numeric normalization, cross-document reconciliation, and docx generation:
```bash
cd backend
python -m pytest tests/ -q
```

### 2. Deterministic Gold-Deal Cassette Evaluation
Run the offline evaluation harness against the gold deal fixture at **zero token cost**:
```bash
cd backend
python -m evals.run_eval
```

### 3. Live Gemini Model Evaluation
Run live verification and extraction against Google Gemini:
```bash
cd backend
RUN_LIVE_EVAL=1 python -m evals.run_eval
```

---

## API Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service health, Redis connection status, and Gemini API key check |
| `POST` | `/api/upload` | Ingests multipart files (PDF, CSV, Excel, TXT) into raw job storage |
| `POST` | `/api/generate` | Enqueues grounded synthesis pipeline with selected template |
| `GET` | `/api/jobs/{job_id}/stream` | Server-Sent Events (SSE) channel for real-time synthesis progress |
| `GET` | `/api/review/{job_id}` | Retrieves memo sections, claim statuses, and reconciliation flags |
| `PATCH`| `/api/review/{job_id}/sections/{key}` | Edits section narrative and updates claim status annotations |
| `POST` | `/api/review/{job_id}/sections/{key}/reverify` | Re-runs closed-book LLM verification for modified section text |
| `POST` | `/api/review/{job_id}/approve` | Records human review approval or override justification |
| `POST` | `/api/export/{job_id}` | Compiles versioned `final_memo_v{n}.docx` and audit manifest |
| `GET` | `/api/export/{job_id}/download` | Downloads finalized Word document (locked if confidence $< 0.70$) |

---

## Honest Limits

* **Diligence Assistant, Not Investment Advisor**: DMAG extracts, organizes, and verifies factual statements from source files. It does **not** make investment recommendations, assess market attractiveness, or calculate subjective risk scores.
* **Strict Closed-Book Boundary**: Extraction is strictly bound to the uploaded due diligence documents. Web crawling or third-party company enrichment is deliberately excluded to maintain verifiable provenance.
* **LLM Judgment Fallibility**: Model-as-judge claim verification is an automated safety filter, not an absolute guarantee. The human-in-the-loop review interface is mandatory for final institutional sign-off.
* **Local Demo Infrastructure**: Redis + RQ is designed for clean, reproducible local and interview demos; enterprise multi-tenant IAM, SAML/SSO, and SOC2 compliance are out of scope.

---

## Repository Layout

```
├── LICENSE                         # MIT License
├── Plan.md                         # Phased engineering upgrade roadmap
├── README.md                       # Repository documentation & reference
├── .env.example                    # Copy to .env and add GEMINI_API_KEY
├── scripts/                        # setup.py and start.py (cross-platform)
├── docker-compose.yml              # Local Redis service definition
├── run_demo.ps1                    # 1-Click Windows orchestrator (Docker, Worker, API, Vite)
├── backend/
│   ├── pyproject.toml              # Installable package metadata & dependency definitions
│   ├── pytest.ini                  # Pytest configuration
│   ├── api/
│   │   ├── main.py                 # FastAPI application & REST endpoint routers
│   │   ├── jobs.py                 # Redis + RQ job store & SSE event publisher
│   │   ├── worker.py               # Cross-platform RQ worker (Windows SimpleWorker support)
│   │   └── review.py               # HITL review state machine & confidence gate
│   ├── dmag/
│   │   ├── app.py                  # Headless batch CLI entrypoint
│   │   ├── ingest.py               # Multi-format document parser (PDF, XLSX, CSV, TXT)
│   │   ├── chunker.py              # Semantic chunking, ChromaDB, BM25, & RRF
│   │   ├── synthesis.py            # 6-Section template coordinator
│   │   ├── agent_loop.py           # Grounded loop (retrieve → draft → verify → repair)
│   │   ├── grounding.py            # Atomic claim extraction & LLM-as-judge verifier
│   │   ├── financial.py            # Pydantic financial metric extractor & reconciler
│   │   ├── normalize.py            # Metric, period and numeric normalization
│   │   ├── exporter.py             # docxtpl Word renderer & citation appendix builder
│   │   └── gemini_client.py        # Retries, exponential backoff, & optional DNS fallback
│   ├── evals/
│   │   ├── run_eval.py             # Offline cassette & live evaluation runner
│   │   ├── metrics.py              # Support rate, precision, recall, and cost counters
│   │   └── fixtures/gold_deal/     # Gold-standard cassette files & expected discrepancy flags
│   ├── templates/
│   │   └── memo_template.docx      # 6-Section institutional Private Equity Word template
│   └── tests/
│       ├── unit/                   # Schema, normalization, reconciler, and template tests
│       └── eval/                   # Evaluation fixture smoke tests
├── docs/
│   └── DEMO.md                     # Step-by-step presentation & architecture guide
└── frontend/
    ├── package.json                # React 18, Vite, TypeScript, Framer Motion
    ├── vite.config.ts              # Vite dev server configuration
    └── src/
        ├── App.tsx                 # Application router & navigation
        ├── types.ts                # TypeScript schemas (Claims, Sections, Review State)
        └── pages/
            ├── DealRoom.tsx        # File upload dropzone & template configuration
            ├── ReviewPage.tsx      # HITL review console, claim chips, & reverify controls
            └── ExportPage.tsx      # Versioned export manager (locked below 0.70 confidence)
```

---

## Repository Tags & Topics

### Git Release Tags
This repository includes semantic release tags marking evaluation and feature milestones:
* `v1.0.0` — Initial production-shaped release with 6-section institutional template, Redis+RQ, and HITL gate.
* `grounded-eval-release` — Recorded gold-deal regression fixture for claim support and numeric reconciliation.

To push these tags to GitHub:
```bash
git push origin --tags
```

### GitHub Topics
Add the following topics to your GitHub repository settings (*About* $\rightarrow$ *Topics*) to maximize discovery:
`private-equity` · `venture-capital` · `due-diligence` · `investment-memo` · `rag` · `fastapi` · `react` · `redis` · `pydantic` · `gemini` · `human-in-the-loop` · `evaluation` · `bm25` · `chromadb` · `python`
