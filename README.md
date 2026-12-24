# DMAG — Deal Memo Auto Generator

> **A local due diligence prototype that drafts a six-section investment memo from uploaded source documents and links each claim and financial figure to its source for human review.**

[![Python](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg?logo=fastapi&logoColor=white)](backend/api/)
[![React](https://img.shields.io/badge/react-18.3+-61dafb.svg?logo=react&logoColor=black)](frontend/)
[![Vite](https://img.shields.io/badge/vite-5.4+-646cff.svg?logo=vite&logoColor=white)](frontend/)
[![Queue](https://img.shields.io/badge/queue-Redis%20%7C%20RQ-red.svg?logo=redis&logoColor=white)](backend/api/worker.py)
[![Model](https://img.shields.io/badge/model-Gemini-4285F4.svg?logo=google&logoColor=white)](backend/dmag/gemini_client.py)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

DMAG takes a folder of diligence materials (PDFs, spreadsheets, Word and text files), parses them, indexes them, drafts a six-section memo with an agent loop, checks the memo's claims and financial figures against the source text, and lets a reviewer approve or correct sections before exporting a versioned Word file.

DMAG extracts and organizes facts from the uploaded files. It does not make investment recommendations or assign risk ratings.

---

## Status

This is a working prototype run locally. It is not a hosted service. The API has no authentication, the job store is a local Redis instance, and the review state is stored per job on disk.

What has been verified on the current branch:

- Frontend production build (`npm run build`, which runs `tsc` and `vite build`) succeeds.
- Backend offline test suite (`python -m pytest tests -q` from `backend/`): **100 passed, 1 skipped**.

What has not been verified in this README:

- A live end-to-end run against the Gemini API. Live evaluation (`RUN_LIVE_EVAL=1`) is opt-in and its results are not recorded here.
- Accuracy on new deals. The committed benchmark figures are described in [`docs/CIM_BENCHMARK.md`](docs/CIM_BENCHMARK.md) and [`docs/FINANCIAL_LOCAL.md`](docs/FINANCIAL_LOCAL.md) and apply only to the fixtures they name.

---

## How a job runs

Each upload becomes one job. A job runs eight steps in an RQ worker, and the React console shows progress over Server-Sent Events.

| # | Step (as shown in the console) | What it does | Main code |
| :-: | :--- | :--- | :--- |
| 1 | Ingest & Parse | Reads each file and records which pages, sheets and sections were readable. | [`dmag/ingest.py`](backend/dmag/ingest.py), [`dmag/pdf_ocr.py`](backend/dmag/pdf_ocr.py) |
| 2 | Semantic Chunking | Splits text into chunks (about 800 characters, 120 overlap) and keeps table rows whole. Builds a Chroma dense index and a BM25 index. | [`dmag/chunker.py`](backend/dmag/chunker.py) |
| 3 | Template Mapping | Reads the six section headings from the memo template. | [`dmag/synthesis.py`](backend/dmag/synthesis.py) |
| 4 | Grounded Synthesis | Runs the agent loop for each section: retrieve, draft, verify, and repair (see below). | [`dmag/agent_loop.py`](backend/dmag/agent_loop.py), [`dmag/grounding.py`](backend/dmag/grounding.py) |
| 5 | Financial Auto-Fill | Extracts financial figures locally, optionally escalates unresolved excerpts to Gemini, and checks every proposed figure against the source text or table cells. | [`dmag/financial.py`](backend/dmag/financial.py), [`dmag/financial_source.py`](backend/dmag/financial_source.py), [`dmag/financial_vision.py`](backend/dmag/financial_vision.py) |
| 6 | Fact-Check & Reconcile | Compares comparable figures across documents with a 1% relative tolerance and records flags. | [`dmag/financial.py`](backend/dmag/financial.py), [`dmag/normalize.py`](backend/dmag/normalize.py) |
| 7 | Evidence Appendix | Builds the citation appendix from the stored quotes and page references. | [`dmag/exporter.py`](backend/dmag/exporter.py) |
| 8 | Export | Writes the draft `.docx` and JSON metadata. Versioned exports are produced later from the review screen. | [`dmag/exporter.py`](backend/dmag/exporter.py) |

The same pipeline runs from the command line (`python -m dmag.app`), which reads `backend/data/raw/` and writes to `backend/output/`.

```mermaid
flowchart TD
    User([Analyst]) --> Console[React console<br/>Deal Room · Pipeline · Review · Export]
    Console -->|REST + SSE| API[FastAPI<br/>api/main.py]
    API -->|enqueue| Redis[(Redis + RQ queue)]
    Redis --> Worker[RQ worker<br/>api/worker.py]

    Worker --> Ingest[1. Ingest & parse]
    Ingest --> Index[2. Chunk + Chroma dense<br/>+ BM25, fused with RRF]
    Index --> Loop[4. Agent loop per section<br/>retrieve → draft → verify → repair]
    Loop --> Fin[5. Financial extraction<br/>+ source checks]
    Fin --> Recon[6. Cross-document reconcile]
    Recon --> Store[(Job result + review state)]

    Store --> Console
    Console -->|edits, reverify, approve,<br/>financial corrections| API
    API -->|export gate| Export[Versioned final_memo_v{n}.docx<br/>+ metadata JSON]
```

---

## Agent loop and claim verification

For each memo section, [`AgentLoop`](backend/dmag/agent_loop.py) does the following:

1. **Retrieve.** Runs a hybrid search. Dense vectors come from Chroma using Gemini embeddings. BM25 runs over the same chunks. The two rankings are fused with Reciprocal Rank Fusion (`RRF_K = 60`). The candidate pool is 20 and the top 5 chunks are used.
2. **Draft.** Asks Gemini for a structured section: narrative, claims, and the chunk IDs that support each claim.
3. **Verify.** [`GroundingService`](backend/dmag/grounding.py) judges each claim against only the text of the cited chunks. Each claim gets one status: `supported`, `unsupported`, `contradicted`, or `insufficient`. Claims that are not supported are bracketed in the narrative.
4. **Repair.** If any claim is not supported, the loop formulates follow-up queries, re-retrieves, and drafts again. It does this at most `MAX_AGENT_ROUNDS = 2` times.

The section confidence score is `supported claims / total claims`. A section with any unsupported, contradicted or insufficient claim is capped below the 0.70 threshold (`CONFIDENCE_THRESHOLD`), so it needs a reviewer decision before export. The LLM judge is an automated filter, not a guarantee, so the review step is required.

---

## Document processing

| Input | How it is read |
| :--- | :--- |
| PDF (`.pdf`) | `pdfplumber` extracts native text and tables per page. Pages or regions with no native text can be read by local Tesseract OCR when Tesseract is installed (`DMAG_TESSERACT` sets the path if it is not on PATH). |
| Spreadsheet (`.xlsx`) | `openpyxl` and `pandas`, one sheet at a time. |
| CSV (`.csv`) | Parsed as table rows. |
| Word (`.docx`) | Paragraph text. The template file (`memo_template.docx`) is excluded from ingestion. |
| Text (`.txt`) | Read as text. |

The upload endpoint accepts only `.pdf`, `.csv`, `.xlsx`, `.docx` and `.txt`.

### Financial figures

The financial path is designed so that a figure appears in the memo only after it has been tied to source text. The modes are set by `DMAG_FINANCIAL_MODE`:

| Mode | Behavior |
| --- | --- |
| `hybrid` (default) | Extracts figures locally first. Excerpts that remain unresolved go to Gemini, at most `DMAG_ESCALATION_MAX_CALLS` (default 5) requests per job. Responses are cached by content. |
| `local` | Local extraction only. No Gemini extraction calls. Set `DMAG_LOCAL_FINANCIAL_EXTRACTION=1` for the older name of this mode. |
| `gemini` | Legacy. Every excerpt goes to Gemini. |

Every proposed figure, whether found locally or proposed by Gemini, must match the metric, the period and the amount in the source text or table cell. Charts and scanned regions go through a separate image step (`DMAG_VISION`, at most `DMAG_VISION_MAX_CALLS` = 6 requests per job). That step keeps a proposal only if the printed amount, the period label and the metric words are all found on the page. Even then, a chart figure stays `unresolved` until a reviewer confirms which series it belongs to. Bar heights are never read as values.

[`dmag/financial_gate.py`](backend/dmag/financial_gate.py) blocks memo sentences that state financial figures without verified evidence.

---

## Human review and export gate

The Review page lets an analyst:

- edit section narrative,
- re-run verification for one section (`reverify`),
- approve a low-confidence section or override it with a written reason,
- correct a financial figure with a reason. A corrected value stays unresolved until it is grounded again, and approving a section cannot release an unresolved figure,
- acknowledge open financial items with a reason.

Export is blocked while any of these are true, and the API returns the reasons in plain language:

- a financial statement has no verified evidence,
- there are unresolved financial items that have not been acknowledged,
- a section below the 0.70 threshold has not been approved or overridden.

Each successful export writes `final_memo_v{n}.docx` and `final_memo_v{n}_metadata.json`, where `n` increases with each export. The metadata records reviewer decisions. Each export also includes the citation appendix.

---

## Memo template

The memo follows [`backend/templates/memo_template.docx`](backend/templates/memo_template.docx), which has these six section headings:

1. Executive Summary
2. Market & Industry Overview
3. Business & Product Overview
4. Key Financial Metrics
5. Management & Organization
6. Key Risks & Diligence Findings

An evidence appendix with quotes and page references follows the six sections.

---

## DMAG Memo Evidence MCP

[`dmag/mcp_server.py`](backend/dmag/mcp_server.py) exposes a read-only MCP server with these tools: `list_sections`, `list_claims`, `get_claim_evidence`, `list_financial_flags`, and `list_financial_evidence`. It reads either a live job from the API (`--api-url`) or a saved memo JSON file.

```powershell
$dmagPython = (Resolve-Path .\venv\Scripts\python.exe).Path
& $dmagPython -m pip install -e '.\backend[mcp]'
codex mcp add dmag-evidence -- $dmagPython -m dmag.mcp_server --api-url http://127.0.0.1:8000
```

The `codex mcp add` line is the registration step as written for the Codex CLI. It has not been run as part of this README update. Any MCP client that can launch a stdio server can use the same `python -m dmag.mcp_server` command. The MCP client receives the excerpts it requests, so only connect it to deals you are allowed to share with it.

`backend/tests/eval/test_memo_mcp.py` checks the server against a DMAG export and the live result route. It runs only with the `mcp` and `dev` extras installed.

---

## Setup and run

### Prerequisites

- Python 3.11 or newer
- Node.js 18 or newer with npm
- Docker Desktop, to run Redis from `docker-compose.yml`. Any Redis reachable at `REDIS_URL` also works.
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey)
- Optional: [Tesseract OCR](https://github.com/tesseract-ocr/tesseract), for OCR of image-only PDF pages

### Recommended: setup script, then start script

```bash
git clone <this repository> && cd DMAG
python scripts/setup.py     # creates ./venv, installs backend (pip install -e ".[dev]") and frontend (npm install), creates .env from .env.example
# edit .env and set GEMINI_API_KEY
python scripts/start.py     # starts Redis (Docker), the RQ worker, the API and the Vite dev server; Ctrl+C stops them
```

`setup.py` reports anything missing (API key, Redis, Tesseract). `start.py` checks the API key, the frontend dependencies and Redis before it starts the services. Open the URL that Vite prints (normally `http://localhost:5173`). `GET http://localhost:8000/api/health` reports Redis and API-key status.

On Windows, `run_demo.ps1` is an alternative launcher. It starts Docker Compose, the worker, the API and Vite.

### Manual startup

```bash
docker compose up -d                           # 1. Redis
cd backend
python -m venv ../venv                         # 2. activate the venv first
pip install -e ".[dev]"                        #    or: pip install -r requirements.txt
python -m api.worker                           # 3. worker, terminal 1 (rq.SimpleWorker on Windows, rq.Worker elsewhere)
uvicorn api.main:app --reload --port 8000      # 4. API, terminal 2
cd ../frontend && npm install && npm run dev   # 5. frontend, terminal 3
```

### Configuration

Copy `.env.example` to `.env` at the repository root. The main settings are:

| Variable | Default | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | none | Required for drafting, verification and embeddings. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` (in `backend/dmag/config.py`) | Generation model. |
| `REDIS_URL` | `redis://localhost:6379/0` | Job queue and job store. |
| `DMAG_FINANCIAL_MODE` | `hybrid` | `hybrid`, `local` or `gemini`. See above. |
| `DMAG_ESCALATION_MAX_CALLS` | `5` | Gemini extraction requests per job in hybrid mode. |
| `DMAG_VISION` / `DMAG_VISION_MAX_CALLS` | `1` / `6` | Chart and scanned-region image step. |
| `DMAG_TESSERACT` | from PATH | Path to the Tesseract executable. |
| `DMAG_DNS_FALLBACK` | off | Set to `1` if the network blocks Google DNS. |
| `JOB_TTL_SEC` | `86400` | How long job records and artifacts are kept. |

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| `GEMINI_API_KEY` missing | Copy `.env.example` to `.env` and set the key. |
| Upload returns "Redis unavailable" | Start Docker Desktop and run `docker compose up -d`, or set `REDIS_URL` to a running Redis. |
| Job stays queued | The worker is not running. Use `scripts/start.py`, or run `python -m api.worker`. |
| Scanned PDF pages yield no figures | Install Tesseract and set `DMAG_TESSERACT` if it is not on PATH. |

---

## API

All job routes are under `/api/pipeline`. The review routes are on the same prefix.

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Redis and API-key status. |
| `POST` | `/api/pipeline/run` | Uploads files and enqueues a job. |
| `GET` | `/api/pipeline/{job_id}/events` | Server-Sent Events progress stream. |
| `GET` | `/api/pipeline/{job_id}/result` | Job result, including the memo. |
| `GET` | `/api/pipeline/{job_id}/source-page/{page_id}` | Rendered source page used for citation previews. |
| `GET` | `/api/pipeline/{job_id}/review` | Review state for the job. |
| `PATCH` | `/api/pipeline/{job_id}/sections/{title}` | Edit a section narrative. |
| `POST` | `/api/pipeline/{job_id}/sections/{title}/reverify` | Re-run verification for one section. |
| `POST` | `/api/pipeline/{job_id}/approve` | Approve or override sections. |
| `PATCH` | `/api/pipeline/{job_id}/financial-evidence/{observation_id}` | Record a financial correction with a reason. |
| `POST` | `/api/pipeline/{job_id}/acknowledge-financial` | Acknowledge open financial items with a reason. |
| `POST` | `/api/pipeline/{job_id}/export` | Write a versioned export if the gate allows it. |
| `GET` | `/api/pipeline/{job_id}/download/docx` | Download the Word file. |
| `GET` | `/api/pipeline/{job_id}/download/json` | Download the metadata JSON. |

CORS allows the local Vite dev origins on ports 5173 and 5174. There is no authentication.

---

## Evaluation and tests

There are three kinds of checks. They answer different questions and should not be read as one score.

### 1. Automated tests (offline)

```bash
cd backend
python -m pytest tests -q
```

The suite covers schema validation, numeric normalization, reconciliation, ingestion, chunking and embedding fallbacks, financial source checks, vision proposal checks, source previews, review and export rules, the template mapper and the MCP server. Result on this branch: 100 passed, 1 skipped.

### 2. Gold-deal regression fixture (offline)

```bash
cd backend
python -m evals.run_eval                    # offline, uses recorded Gemini responses from evals/fixtures/gold_deal/
```

The fixture contains a small set of text documents, expected values and a recorded model response file (`gemini_cassette.json`). This checks that the pipeline still behaves the same on known inputs. It is a regression check, not a measure of accuracy on real deals.

### 3. Live model evaluation (opt-in)

```bash
cd backend
RUN_LIVE_EVAL=1 python -m evals.run_eval    # calls Gemini; requires GEMINI_API_KEY
```

This makes live API calls and may incur cost. Results are not recorded in this README.

### Development and held-out benchmarks

- **CIM development fixture.** [`evals/cim_pdf_benchmark.py`](backend/evals/cim_pdf_benchmark.py) scores the extractor against hand-labeled regions of one PDF used during parser development. Run it with `--pdf <path to the labeled PDF>`. The results and their limits are in [`docs/CIM_BENCHMARK.md`](docs/CIM_BENCHMARK.md).
- **Frozen public held-out regions.** [`evals/heldout_financial.py`](backend/evals/heldout_financial.py) compares local extractors on frozen, hand-labeled regions from public PDFs. No PDF is sent to an external model. The earlier local pilot results and what they do not show are in [`docs/FINANCIAL_LOCAL.md`](docs/FINANCIAL_LOCAL.md). That document states that a fresh held-out evaluation of the current extractor is still needed.

---

## Repository layout

```
DMAG/
├── README.md, LICENSE, Plan.md, AGENTS.md
├── .env.example                  # copy to .env and set GEMINI_API_KEY
├── docker-compose.yml            # Redis service
├── run_demo.ps1                  # Windows launcher
├── scripts/
│   ├── setup.py                  # creates venv, installs dependencies, creates .env
│   ├── start.py                  # starts Redis, worker, API and frontend
│   └── common.py                 # shared helpers for the two scripts
├── backend/
│   ├── pyproject.toml            # package metadata; extras: [mcp], [dev]
│   ├── requirements.txt
│   ├── api/
│   │   ├── main.py               # FastAPI app and pipeline routes
│   │   ├── review.py             # review, approval, financial correction and export gate
│   │   ├── jobs.py               # Redis/RQ job store, events, artifacts
│   │   └── worker.py             # RQ worker (SimpleWorker on Windows)
│   ├── dmag/
│   │   ├── pipeline.py           # the eight-step job
│   │   ├── app.py                # command-line batch entry point
│   │   ├── config.py             # models, thresholds and environment settings
│   │   ├── ingest.py             # PDF, XLSX, CSV, DOCX, TXT parsing
│   │   ├── pdf_ocr.py            # local Tesseract OCR for image regions
│   │   ├── chunker.py            # chunking, Chroma, BM25, RRF, embedding fallback
│   │   ├── synthesis.py          # template mapping and synthesizer
│   │   ├── agent_loop.py         # retrieve → draft → verify → repair
│   │   ├── grounding.py          # claim extraction and closed-book verification
│   │   ├── financial.py          # financial extractor and reconciler
│   │   ├── financial_source.py   # checks proposed figures against source text and cells
│   │   ├── financial_vision.py   # chart and scanned-region proposals, checked against the page
│   │   ├── financial_gate.py     # blocks unsupported financial statements
│   │   ├── financial_cache.py    # content-addressed cache for model responses
│   │   ├── normalize.py          # metric, period and number normalization
│   │   ├── source_preview.py     # cited page rendering for the review screen
│   │   ├── exporter.py           # Word rendering, appendix, versioned export
│   │   ├── mcp_server.py         # read-only evidence MCP server
│   │   ├── gemini_client.py      # retries, backoff, optional DNS fallback
│   │   └── web_enrichment.py     # NOT SHIPPED: placeholder stub, not imported by the pipeline
│   ├── evals/                    # run_eval, metrics, CIM benchmark, held-out comparison, fixtures
│   ├── templates/memo_template.docx
│   └── tests/                    # unit/ and eval/ suites
├── docs/
│   ├── DEMO.md
│   ├── CIM_BENCHMARK.md
│   └── FINANCIAL_LOCAL.md
└── frontend/
    ├── package.json              # React 18, Vite 5, TypeScript, framer-motion
    └── src/
        ├── App.tsx               # page switch (deal-room, pipeline, review, export)
        ├── context/PipelineContext.tsx
        ├── api.ts, types.ts
        ├── pages/                # DealRoom, PipelinePage, ReviewPage, ExportPage
        └── components/           # PdfSourceViewer, MetricCards, Stepper, Nav
```

---

## Limits

- **Not an investment advisor.** DMAG extracts, organizes and checks factual statements from the uploaded files. It does not assess market attractiveness or give recommendations.
- **Closed to outside sources.** Extraction uses only the uploaded documents. Web enrichment is not shipped.
- **The verifier is an LLM judge.** Its verdicts are a filter, not proof. Reviewers must check the cited sources before sign-off.
- **Embedding fallback reduces retrieval quality.** If the Gemini embedding calls fail after retries, the chunker logs a warning and uses a deterministic local embedding for that run. Retrieval quality is lower in that case.
- **Chart values need a reviewer.** Figures read from charts or scanned regions stay unresolved until a reviewer confirms them.
- **Local prototype only.** There is no authentication, multi-tenant isolation, SSO or compliance tooling.

---

## Repository tags

- `v1.0.0`: first tagged release.
- `grounded-eval-release`: tag for the recorded gold-deal regression fixture.

To push tags to GitHub: `git push origin --tags`.
