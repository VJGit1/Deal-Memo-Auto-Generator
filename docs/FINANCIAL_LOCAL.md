# Local financial extraction pilot

Extraction is local-first. `DMAG_FINANCIAL_MODE` selects the mode:

| Mode | Behavior |
| --- | --- |
| `hybrid` (default) | Read native PDF text and tables, then local Tesseract OCR on image-only pages. Excerpts that still have unresolved regions are sent to Gemini, at most `DMAG_ESCALATION_MAX_CALLS` requests (default 5) per job. Responses are cached by excerpt content, and cache hits do not use the budget. |
| `local` | The same local read with no Gemini extraction calls. `DMAG_LOCAL_FINANCIAL_EXTRACTION=1` is the legacy name for this mode. |
| `gemini` | Legacy: every excerpt goes to Gemini. |

Escalation sends text and table excerpts, never whole PDFs. Every proposal must pass the same source checks as a locally read figure (the cell or sentence must contain the metric, period and amount). A proposal that fails stays an unresolved region. Charts and scanned regions are handled by a separate image step (`DMAG_VISION`, at most `DMAG_VISION_MAX_CALLS` = 6 requests per job). It crops the unresolved region, sends only that crop, and asks for printed amounts with their metric and period. A proposal is kept only if the exact amount, the period label, and the metric's words are all found as text on the page (native text, or OCR for image regions), and the amount is in line with its period label. That gives each figure a real citation box. It does not prove which series a bar belongs to, so these figures stay `unresolved` until a reviewer confirms them in Review, and they stay out of the export and the cross-document checks until then. A region with no readable printed text (no native text and no OCR) cannot be anchored, so it stays unresolved. Amounts that exist only as bar heights are never read. The local pass caches results by document and region. Gemini is still used for retrieval embeddings, reasoning, and memo generation. OCR reads printed labels. It does not establish how those labels map to chart series.

## Run the app

Hybrid is the default, so `python scripts/start.py` already uses it. To avoid all Gemini extraction calls, set `DMAG_FINANCIAL_MODE=local` in `.env` first.

Open Review after starting a new job. Figures link to their source boxes. Review lists unresolved regions and why they need attention. A reviewer can record a correction with a reason. A changed value remains unresolved until independently grounded, and approval alone cannot release an unresolved figure. Set `DMAG_TESSERACT` to the executable path if it is outside PATH. Set `DMAG_FINANCIAL_CACHE_DIR` to override the local cache location.

## Historical held-out results

These results cover frozen, hand-labeled regions on selected pages. The measurements are from the earlier pilot before removal of its merged-header and vector-bar rules. A fresh held-out evaluation is needed for the current extractor. The live Gemini-backed workflow was outside this experiment.

| Case | Labeled figures | Baseline cited hits | Pilot cited hits | Pilot false positives | Cold extraction, baseline → pilot |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Alphabet income statement, PDF page 58](https://s206.q4cdn.com/479360582/files/doc_financials/2025/q4/2024-annual-report.pdf#page=58) | 39 | 0 | 6 | 6 | 0.521 → 5.502 s |
| [DCM printed chart labels, PDF page 17](https://ir.datacm.com/wp-content/uploads/2025/09/Q2-2025-DCM-Investor-Presentation_vF-1.pdf#page=17) | 8 | 0 | 0 | 0 | 0.191 → 3.042 s |
| [Walmart unlabeled bars, PDF page 99](https://corporate.walmart.com/content/dam/corporate/documents/newsroom/2024/04/25/walmart-releases-2024-annual-report-and-proxy-statement/walmart-inc-2024-annual-report.pdf#page=99) | 0 | 0 | 0 | 0 | 0.339 → 4.833 s |
| Rasterized copy of Alphabet page 58 | 39 | 0 | 0 | 0 | 0.040 → 5.388 s |

On the native positive cases, the pilot had **50% precision, 12.8% recall, and 20.3% F1**. All six numerically correct hits also passed citation checks. The pilot read the rasterized page through OCR and verified none of its figures. Neither path asserted exact amounts for the 18 unlabeled Walmart bars. Page coverage, exact value matching, and citation correctness are tracked separately. Every run used zero API calls and tokens. Empty prediction sets have undefined precision. The rasterized case is a control derived from Alphabet and excluded from the native totals.

Cold Python-worker peak RSS was 62–73 MiB for the baseline and 128–165 MiB for the pilot. This excludes the child OCR process. The results JSON records CPU, peak RSS, wall time including startup, and warm runs. The pilot missed the release bar. The next engineering comparison should use development documents to test better table layout and chart label-to-series association. Freeze a fresh company-level set before promoting a revised extractor. PyMuPDF, Docling, and chart-to-table models remain candidates for that comparison.

### Reproduce

Use the exact PDFs in the [frozen manifest](../backend/evals/fixtures/financial_holdout/manifest.json). The runner checks their hashes. The pre-change `dmag` snapshot was captured in the local ignored `output/financial-eval/baseline` directory because the original working tree had uncommitted parser changes. The runner expects that directory to contain `dmag/`.

```powershell
Set-Location backend
..\venv\Scripts\python.exe -m evals.heldout_financial `
    --pdf-dir ../output/financial-eval `
    --baseline-backend ../output/financial-eval/baseline
```

This run used manifest SHA-256 `ed48220d6f589181bce5345108d7b3404b7926ea92fa35440dbe389123050863` and baseline Python tree SHA-256 `fa2e1fb02ff6dc4688690dad7fa87e63f80c517a6c83a6bac63c45f644384260`. Machine-readable results are in the local ignored file `output/financial-eval/results.json`.

The supplied CIM remains a [development fixture](CIM_BENCHMARK.md). After removing the layout-specific rules, its current offline run hit 41 of 67 labeled observations. Rejection flags are tracked separately.
