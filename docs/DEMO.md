# DMAG Demo Guide

This guide is for a live or recorded walkthrough of **DMAG (Deal Memo Auto Generator)**. It explains the problem, the failure modes this design is meant to address, how the current pipeline works, and several scenarios to show.

**One-liner:** DMAG turns a due diligence packet into a cited, reviewable investment memo draft. It drafts and checks facts against the uploaded documents. It does **not** give buy/sell judgment or risk ratings.

Before presenting, read the README sections **Status** and **Limits**. They list what has and has not been verified.

---

## Who this is for

| Audience | What they care about |
|----------|----------------------|
| **Analysts / associates** | Less time on memo drafting; claims traceable to source; export only after review |
| **Engineering reviewers** | Agent loop, hybrid retrieval, reconciliation, job queue, review gate, tests |
| **Demo hosts** | A repeatable local setup; clear limits; what not to promise |

---

## The problem

Analysts spend hours turning CIM PDFs, financial spreadsheets, tax returns, and meeting notes into a structured memo with citations. A usable draft has to be:

1. **Auditable.** Each material claim maps to a quote or cell in the packet.
2. **Safe.** No invented facts, and no numeric contradictions that go unflagged.
3. **Accelerating.** It automates drafting. People keep the investment judgment.

Fluent prose without evidence is a liability in diligence.

---

## Why this design, compared with a basic RAG draft

A basic approach is: chunk → retrieve → ask the model to write each section. It reads well, but the sources and numbers are hard to check.

| Failure mode | What goes wrong | What DMAG does | Demo moment |
|--------------|-----------------|----------------|-------------|
| **Ungrounded prose** | Sentences with no claim-to-quote trail. A retrieval score is shown as "confidence." | Extracts claims, judges each one against only its cited chunks, and computes confidence as supported claims / total claims. Sections with unsupported, contradicted or insufficient claims are capped below 0.70. | Open a section; show its claims, statuses and confidence |
| **Brittle retrieval** | Dense-only search misses exact terms and account names. | Chroma dense search and BM25, fused with Reciprocal Rank Fusion. | Compare an exact-term query with a paraphrase query |
| **False numeric flags** | `$52.9M` vs `52900000` or `FY24` vs `FY2024` look like conflicts. | Normalizes metrics, periods and numbers, then compares with a 1% relative tolerance. | Show a formatting difference that is not flagged, next to a real difference that is |
| **Unverified figures** | A number appears in the memo without a source. | Each financial figure must match its metric, period and amount in the source text or table cell. Chart figures stay unresolved until a reviewer confirms them. | Open a financial figure and jump to its source page |
| **Export without review** | A "needs review" banner, and export still works. | Export is blocked while statements lack evidence, financial items are unacknowledged, or low-confidence sections are not approved or overridden. | Try export before approval; then approve and export |
| **Fragile job handling** | Work runs in a plain thread with little status. | Redis + RQ queue, Server-Sent Events progress, error codes, and a `/api/health` check. | Show the health endpoint; stop Redis and show the error |

**Talking point:** *We did not optimize for prettier prose. We check whether claims are supported, whether numeric flags are real, and whether a person can block a bad export.*

---

## Architecture walkthrough

```mermaid
flowchart TD
  ingest[1. Ingest & parse] --> chunk[2. Chunk + Chroma dense + BM25]
  chunk --> template[3. Template mapping]
  template --> agent[4. Agent loop per section]
  agent --> claims[retrieve → draft → verify claims]
  claims -->|unsupported claims, up to 2 repair rounds| agent
  claims --> finance[5. Financial extraction + source checks]
  finance --> reconcile[6. Cross-document reconcile]
  reconcile --> review[Review API and console]
  review --> export[Export gate → versioned final_memo_v n]
```

| Layer | How to explain it |
|-------|-------------------|
| **Grounded synthesis** | Per section: draft → judge each claim against its cited chunks → re-retrieve for unsupported claims (at most 2 repair rounds) |
| **Hybrid retrieval** | Dense and BM25 search over the same chunks, fused with RRF. If Gemini embeddings fail, the run falls back to deterministic local vectors and logs a warning. Retrieval is weaker in that case. |
| **Financial checks** | Local extraction first. Unresolved excerpts can go to Gemini in `hybrid` mode, within a per-job limit. Every figure is checked against its source text or cell. |
| **Reconcile** | Compares comparable figures after normalization, with a 1% relative tolerance |
| **Jobs** | Redis + RQ queue; progress over SSE; error codes; `/api/health` |
| **Review and export** | Edit, re-verify, approve or override, acknowledge financial items, then a versioned export |

Package layout: installable `dmag` (`backend/dmag/`), FastAPI (`backend/api/`), React console (`frontend/`).

---

## Demo setup (local)

Prerequisites: Python 3.11 or newer, Node.js 18 or newer, Docker Desktop (for Redis), and a Gemini API key.

**Recommended:**

```bash
python scripts/setup.py     # creates ./venv, installs dependencies, creates .env
# edit .env and set GEMINI_API_KEY
python scripts/start.py     # starts Redis, worker, API and Vite; Ctrl+C stops them
```

Open the URL Vite prints (normally http://localhost:5173). Check health with `GET http://localhost:8000/api/health`.

**Manual, if the scripts do not fit your setup:**

```bash
docker compose up -d                           # Redis
cd backend
python -m venv ../venv                         # activate it first
pip install -e ".[dev]"
python -m api.worker                           # worker, separate terminal
uvicorn api.main:app --reload --port 8000      # API, separate terminal
cd ../frontend && npm install && npm run dev   # frontend, separate terminal
```

**Offline checks (no Gemini calls, no Redis needed):**

```bash
cd backend
python -m pytest tests -q
python -m evals.run_eval                       # replays recorded responses from evals/fixtures/gold_deal/
```

Do **not** set `RUN_LIVE_EVAL=1` unless you intend to make live Gemini calls. The live run is opt-in and may incur cost.

The gold-deal fixture (`backend/evals/fixtures/gold_deal/`) contains a CIM, a financials CSV, a tax return, meeting notes, expected values, and recorded model responses. Use it for a repeatable walkthrough. Use a custom packet when you want to show live model behavior.

---

## Suggested 12-minute demo script

| Minute | Scene | Say or show |
|--------|-------|-------------|
| 0–1 | Problem | A diligence packet is not a memo. Reviewers need citations, not confident wording. |
| 1–3 | Why the design | Ungrounded prose, false flags, export without review |
| 3–6 | Happy path | Upload the packet; watch SSE progress; open Review |
| 6–8 | Grounding | Pick a section; show a claim and its quote; point out brackets and low confidence |
| 8–10 | Numbers and review | One reconcile flag; edit a claim; re-verify; approve; export |
| 10–12 | Tests and limits | Show the offline test and replay results; state the limits |

---

## Use cases

Each use case is a separate scene. Use the gold-deal fixture when you want a repeatable story. Use a custom packet when you want to show live model output.

### Use case 1: First-pass CIM to structured draft

**Persona:** Analyst who has just received a new package.

**Inputs:** A CIM (PDF or text), management notes, and the built-in memo template.

**Flow:**

1. Upload the files in the Deal Room, or place them in `backend/data/raw/` and run `python -m dmag.app` for the command-line path.
2. Watch the job progress over SSE.
3. Open Review to see section drafts, confidence, and sources.

**Show:** One section with well-supported claims next to a thinner section with sparse notes. Confidence should follow the evidence.

---

### Use case 2: Financials that conflict across sources

**Persona:** Analyst reconciling a CIM revenue table, a tax return, and a spreadsheet.

**Inputs:** `financials.csv`, the tax return, and the CIM revenue text from `gold_deal`.

**Flow:**

1. Run the job through financial extraction and reconciliation.
2. Check flags. Values are compared after normalization (units, currency suffixes, period labels).
3. Open a flag. Decide whether to correct the figure, with a reason, or acknowledge it.

**Show:** A real discrepancy next to a difference that is only formatting. The formatting difference should not be flagged.

---

### Use case 3: Sparse packet and missing evidence

**Persona:** Analyst with an incomplete first drop, such as a CIM without operating data.

**Flow:**

1. Generate a section that needs operating metrics the packet does not contain.
2. The agent loop checks claims. Unsupported claims trigger re-retrieval, at most 2 times.
3. Unsupported text stays bracketed, and the section's confidence stays low.

**Talking point:** *Missing evidence is a finding for the reviewer. The system does not fill the gap with invented facts.*

---

### Use case 4: Review gate before export

**Persona:** Senior analyst who will not release an unreviewed draft.

**Flow:**

1. Try to export while a low-confidence section is unapproved. Export is **blocked**, and the response says why (the API returns a 403 with the reason).
2. Edit a claim or a figure in Review. Re-verify the section.
3. Approve the section, or override it with a written reason.
4. Export. The files are `final_memo_v{n}.docx`, `final_memo_v{n}_metadata.json`, and the citation appendix.

**Show:** The file names before and after a second export, so the version increments.

---

### Use case 5: Hybrid retrieval on exact terms

**Persona:** An engineering reviewer asking why not just use a vector database.

**Flow:**

1. Query an exact term, such as a ticker-style code or an unusual account name. BM25 is strong here.
2. Query a paraphrase, such as "why did margins expand?" Dense search is strong here.
3. Explain that both rankings are fused with RRF over the same chunks.

**Caveat to state:** If Gemini embeddings fail, dense retrieval uses deterministic local vectors for that run, and the log shows a warning. Quality drops in that case.

---

### Use case 6: Job behavior when infrastructure fails

**Persona:** An engineering reviewer asking whether this is production-shaped.

**Flow:**

1. Show `GET /api/health` while Redis is running. It reports Redis and API-key status.
2. Stop Redis, then start a new job. Show the error the API or console returns. Error codes are defined in `backend/api/jobs.py`.
3. Restart Redis and the worker, then run a job again.

**Caveat to state:** This is a local setup. There is no multi-tenant authentication, no SSO, and no Kubernetes deployment.

---

### Use case 7: Offline checks as regression evidence

**Persona:** Reviewer asking how you know a change did not break the pipeline.

**Flow:**

1. Run `python -m pytest tests -q` and show the summary line.
2. Run `python -m evals.run_eval`. It replays recorded responses for `gold_deal` and prints the metrics it computes.
3. Read the metrics from the printed output at the time of the demo. Do not quote numbers from this guide.

**Talking point:** *These checks catch regressions on known inputs. They do not show accuracy on new deals. Accuracy on new deals needs a held-out evaluation, and the README and `docs/FINANCIAL_LOCAL.md` say so.*

---

### Use case 8: Machine-readable handoff

**Persona:** Operations lead who wants the memo in a system, not only in Word.

**Flow:**

1. Complete the review.
2. Export. Download the metadata JSON next to the Word file.
3. Show one field in the JSON: a company name, a metric with its period, or a citation pointer.

The metadata is saved with the export and records the reviewer decisions. It is produced by the same gate as the Word file.

---

### Use case 9: What the system does not do

Use this when someone asks for a buy recommendation, a risk score, or web enrichment.

| Request | Answer |
|---------|--------|
| "Rate this deal from 1 to 10." | Out of scope. DMAG drafts and cites. People make the judgment. |
| "Pull in LinkedIn or G2 data." | Not shipped. `backend/dmag/web_enrichment.py` is a placeholder that the pipeline does not import. Synthesis uses only the uploaded packet. |
| "Export now and skip review." | Blocked by the gate. Override requires a written reason. |
| "The model's confidence is enough." | Verification is model-based and can be wrong. Review is required. |

Saying no to these builds more trust than adding features.

---

## Requirements alignment

| Requirement | Where to show it |
|-------------|------------------|
| Due diligence packet to grounded memo draft with citations | Review screen and the citation appendix |
| Drafting is automated; investment judgment is not | No buy/sell score in the console or the export |
| Inputs: PDF, CSV, Excel, Word, text | Upload in the Deal Room, or files in `backend/data/raw/` |
| Outputs: editable Word file, citation appendix, metadata JSON, versioned exports | Export step after approval |
| Evidence gating, numeric flags, confidence, human approval | Blocked export and reconcile flags |

---

## Limits to state in every demo

- **No investment judgment.** DMAG drafts and cites. Humans approve before export.
- **Closed to outside sources.** The packet is the only source. Web and LinkedIn/G2 enrichment is not shipped.
- **Model-based verification can be wrong.** Review is the safety net.
- **Figures from charts and scans need a person.** They stay unresolved until a reviewer confirms them.
- **Local prototype.** Redis + RQ runs on one machine. There is no authentication and no multi-tenant isolation.
- **Accuracy on new deals is not established here.** See the README's Status section and the benchmark documents.

---

## Checklist before presenting

- [ ] Redis running; worker running; `/api/health` responds
- [ ] `.env` has `GEMINI_API_KEY`, or you are using only the offline replay
- [ ] Sample packet ready (`gold_deal` or a sanitized packet)
- [ ] You know one intended numeric conflict and one formatting difference that should not be flagged
- [ ] You know how to show a blocked export, then approval, then the versioned files
- [ ] You have run the offline checks and know where the metrics appear in the output

---

## Closing line

DMAG is useful because each section's confidence comes from claim-level checks against its sources, numbers are compared after normalization, and export needs a person's approval. The job queue, health checks and offline tests make the pipeline repeatable on a local machine. They do not establish accuracy on new deals.
