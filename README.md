# DMAG — Deal Memo Auto Generator

> **An institutional-grade agentic pipeline turning unstructured due diligence packets into fully-cited, verifiable Private Equity investment memos.**

[![Python](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg?logo=fastapi&logoColor=white)](backend/api/)
[![React](https://img.shields.io/badge/react-18.3+-61dafb.svg?logo=react&logoColor=black)](frontend/)
[![Vite](https://img.shields.io/badge/vite-5.4+-646cff.svg?logo=vite&logoColor=white)](frontend/)
[![Queue](https://img.shields.io/badge/queue-Redis%20%7C%20RQ-red.svg?logo=redis&logoColor=white)](backend/api/worker.py)
[![Model](https://img.shields.io/badge/model-Gemini%20Flash-4285F4.svg?logo=google&logoColor=white)](backend/dmag/gemini_client.py)
[![Tests](https://img.shields.io/badge/tests-59%20passed-success.svg)](backend/tests/)
[![Evals](https://img.shields.io/badge/evals-100%25%20gold--deal-brightgreen.svg)](backend/evals/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

DMAG automates the labor-intensive due diligence synthesis process for Private Equity and Venture Capital investment professionals. It ingests messy diligence packets (Confidential Information Memorandums, historical P&L workbooks, tax returns, and management notes), cross-references factual assertions, identifies cross-document financial discrepancies, and compiles an auditable 6-section investment memo with an end-to-end citation audit trail.

**DMAG strictly extracts, cross-checks, and grounds facts directly from uploaded source materials; it does *not* provide buy/sell recommendations or subjective risk ratings.**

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

## Verification & Committed Benchmark

**59 unit/integration tests + 100% gold-deal eval cassette passes gate every push at zero API cost.** Model-backed paths fall back to deterministic cassette fixtures in CI; live Gemini-judged evaluations are explicit local opt-ins.

Independent evaluation against the committed gold-deal diligence baseline (`backend/evals/fixtures/gold_deal/`):

| Evaluation Metric | Target / Bar | Achieved | Status | Evaluation Mechanism |
| :--- | :---: | :---: | :---: | :--- |
| **Claim Support Rate** | $\ge 70.0\%$ | **75.0%** | **PASS** | LLM-as-judge closed-book verification against cited chunks |
| **Unsupported Claim Rate** | $\le 10.0\%$ | **0.0%** | **PASS** | Residual unsupported / contradicted assertion ceiling |
| **Reconcile Flag Precision** | $\ge 90.0\%$ | **100.0%** | **PASS** | Zero false-positive financial discrepancy alerts |
| **Reconcile Flag Recall** | $\ge 90.0\%$ | **100.0%** | **PASS** | True positive detection of cross-document variances |
| **Reconcile Flag F1-Score** | $\ge 90.0\%$ | **100.0%** | **PASS** | Harmonic mean of discrepancy detection accuracy |
| **Variance Detection** | Exact delta | **8.51%** | **PASS** | Flagged $52.9M (CIM) vs $48.4M (Tax Return) for FY24 |
| **Offline Eval Latency** | $< 100\text{ ms}$ | **1.6 ms** | **PASS** | Deterministic mock cassette run without token consumption |

See [`backend/evals/run_eval.py`](backend/evals/run_eval.py) and [`backend/evals/metrics.py`](backend/evals/metrics.py) for the metrics runner.

---

## AI Engineering Architecture

See [`docs/DEMO.md`](docs/DEMO.md) and [`docs/INTERVIEW.md`](docs/INTERVIEW.md) for architectural teardowns and interview narratives.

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

## Core AI Engineering Patterns

### 1. Closed-Book Atomic Claim Verification & Self-Correction ([`backend/dmag/grounding.py`](backend/dmag/grounding.py), [`backend/dmag/agent_loop.py`](backend/dmag/agent_loop.py))
- **Atomic Assertion Extraction**: Every generated memo section is parsed into discrete, single-fact propositions with assigned citation identifiers (`citation_ids`).
- **Closed-Book LLM-as-Judge**: The verifier judges assertions *strictly* against the verbatim text of cited chunks, disallowing external knowledge or ungrounded extrapolation. Each claim is classified into `supported`, `unsupported`, `contradicted`, or `insufficient`.
- **Autonomous Multi-Turn Repair Loop**: If claims are flagged as unsupported or if key diligence requirements are missed, the agent generates targeted follow-up queries, re-queries the hybrid index, and repairs the narrative (bounded to $\le 2$ repair rounds).
- **Calibrated Confidence Scoring**: Section confidence is computed deterministically as $\text{supported\_claims} / \max(\text{total\_claims}, 1)$. Any detected contradiction or unsupported claim severely caps the section confidence score below the delivery threshold.

### 2. Cross-Document Numeric Tolerance & Normalization ([`backend/dmag/financial.py`](backend/dmag/financial.py), [`backend/dmag/reconcile.py`](backend/dmag/reconcile.py), [`backend/src/normalize.py`](backend/src/normalize.py))
- **Financial Metric Normalization**: Normalizes disparate formats across workbooks and PDFs (`$52.9M` $\leftrightarrow$ `52,900,000`, `FY24` $\leftrightarrow$ `FY2024`, parenthesis negatives `(1.2M)` $\leftrightarrow$ `-1,200,000`).
- **Canonical Key Grouping**: Metrics are indexed by `(canonical_metric, normalized_period)` (e.g. `("revenue", "FY2024")`).
- **Relative Tolerance Engine**: Values across source documents (e.g. CIM vs Audited Tax Return) are evaluated with a configurable relative tolerance (default 1.0%). Real discrepancies trigger explicit divergence flags with normalized comparisons and delta percentages, while rounding artifacts are silenced.

### 3. Hybrid Dense + Sparse Retrieval with Reciprocal Rank Fusion ([`backend/dmag/chunker.py`](backend/dmag/chunker.py))
- **Structure-Preserving Chunking**: Preserves tabular row integrity during extraction from Excel sheets and financial PDF tables, preventing fragmented financial data.
- **Score Fusion (RRF)**: Combines dense semantic vector search (ChromaDB + Gemini Embeddings) with sparse inverted index lexical search (`rank_bm25`). Dense search captures high-level context, while BM25 guarantees precision for exact accounting jargon, entity names, and fiscal tickers.
- **Fail-Loud Contract**: The embedding client raises explicit errors upon API exhaustion or network failure; zero-vector fallbacks (`[0.0] * 768`) are rejected to prevent corrupted index states.

### 4. Gated Human-in-the-Loop (HITL) Review Protocol ([`backend/api/review.py`](backend/api/review.py), [`frontend/src/pages/ReviewPage.tsx`](frontend/src/pages/ReviewPage.tsx))
- **Enforced Verification Gate**: Memo exports are hard-locked if any section falls below the $0.70$ confidence bar. Analysts must either edit the narrative, trigger an isolated re-verification, or provide an explicit audit-logged override reason.
- **Audit Logging & Versioning**: Every export operation increments the package revision (`final_memo_v1.docx`, `final_memo_v2.docx`) and persists reviewer decisions in an accompanying JSON audit manifest.

### 5. Resilient Cross-Platform Job Queue & Streaming ([`backend/api/jobs.py`](backend/api/jobs.py), [`backend/api/worker.py`](backend/api/worker.py), [`backend/dmag/gemini_client.py`](backend/dmag/gemini_client.py))
- **Dual Worker Architecture**: Supports standard RQ worker on Linux/macOS and `rq.SimpleWorker` on Windows to eliminate platform-dependent `fork()` limitations.
- **Event Streaming & Resilience**: Server-Sent Events (SSE) stream real-time progress to the UI. Upstream Gemini calls incorporate exponential backoff jitter and an automatic RFC 8484 DNS-over-HTTPS fallback for restrictive enterprise firewalls.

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
* Python $\ge 3.11$
* Node.js $\ge 18$
* Docker Desktop (for Redis)
* Google Gemini API Key in `.env` at repository root:
  ```bash
  GEMINI_API_KEY=AIzaSy...
  ```

---

### Option A: 1-Click Launch on Windows (Recommended)

Run the included PowerShell launcher from the repository root:
```powershell
.\run_demo.ps1
```
This orchestrates the entire stack automatically:
1. Starts/verifies the Redis container via Docker Compose (`localhost:6379`).
2. Starts the cross-platform background worker (`rq.SimpleWorker`).
3. Launches the FastAPI backend with hot-reload (`http://localhost:8000`).
4. Starts the Vite frontend dev server (`http://localhost:5173`).
5. Handles clean teardown of all subprocesses upon `Ctrl+C`.

---

### Option B: Manual Multi-Terminal Startup

```bash
# 1. Start Redis
docker compose up -d

# 2. Set up and activate Python virtual environment
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

# 3. Start Background Worker (Terminal 1)
# Windows:
python -m api.worker
# macOS/Linux:
rq worker dmag --url redis://localhost:6379/0

# 4. Start FastAPI Gateway (Terminal 2)
uvicorn api.main:app --reload --port 8000

# 5. Start React Console (Terminal 3)
cd ../frontend
npm install
npm run dev
```

Open the operator console at **`http://localhost:5173`**.  
Verify backend health: `GET http://localhost:8000/api/health`.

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

## Testing & Evals

### 1. Pytest Unit & Integration Suite
Run 59 tests covering schema validation, numeric normalization, cross-document reconciliation, and docx generation:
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
│   │   ├── reconcile.py            # Numeric tolerance engine & discrepancy flagger
│   │   ├── exporter.py             # docxtpl Word renderer & citation appendix builder
│   │   └── gemini_client.py        # Retries, exponential backoff, & DoH DNS fallback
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
│   ├── DEMO.md                     # Step-by-step presentation & architecture guide
│   └── INTERVIEW.md                # Senior AI Engineer problem narrative & talking points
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
* `grounded-eval-release` — Full eval cassette milestone achieving 100% precision/recall on numeric reconciliation and 75% claim support rate.

To push these tags to GitHub:
```bash
git push origin --tags
```

### GitHub Topics
Add the following topics to your GitHub repository settings (*About* $\rightarrow$ *Topics*) to maximize discovery:
`private-equity` · `venture-capital` · `due-diligence` · `investment-memo` · `rag` · `fastapi` · `react` · `redis` · `pydantic` · `gemini` · `human-in-the-loop` · `evaluation` · `bm25` · `chromadb` · `python`
