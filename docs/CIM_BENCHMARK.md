# CIM development fixture

This fixture labels selected regions in a PDF used during parser development. The fixture stores expected values and source coordinates for scoring. The production app never loads it. The document fingerprint identifies the exact bytes used for labeling and keeps page coordinates reproducible.

| Run | Correctly cited observations | Unmatched predictions |
| --- | ---: | ---: |
| Saved Gemini demo | 8/67 | 0 |
| Earlier experimental parser with layout rules | 67/67 | 85 |
| Offline parser after removal of the layout rules | 41/67 | 85 |

The current offline path matched 33 cash-flow cells and 8 prose observations. It missed the 10 cells under merged headers and all 16 chart labels. The 85 unmatched predictions fall in the scored cash-flow region, which can also contain unlabeled evidence. These counts describe this development PDF and its labels. The offline run uses zero API calls.

Run from `backend` using the labeled development PDF:

```powershell
..\venv\Scripts\python.exe -m evals.cim_pdf_benchmark --pdf "C:\path\to\sample_CIM.pdf"
```

Use `--json` for misses, unmatched counts, and per-region scores. [Local scanning and historical held-out results](FINANCIAL_LOCAL.md)
