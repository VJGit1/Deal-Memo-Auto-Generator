"""Compare local financial extractors on frozen public hold-out regions.

No PDF is sent to any external model. The baseline is a frozen copy of backend/dmag.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

MANIFEST = Path(__file__).parent / "fixtures" / "financial_holdout" / "manifest.json"


def _peak_rss_mib() -> float | None:
    if sys.platform == "win32":
        import ctypes as c
        from ctypes import wintypes as w

        class ProcessMemoryCounters(c.Structure):
            _fields_ = [("size", w.DWORD), ("faults", w.DWORD)] + [
                (name, c.c_size_t) for name in (
                    "peak", "working", "peak_paged", "paged", "peak_nonpaged",
                    "nonpaged", "pagefile", "peak_pagefile",
                )
            ]

        counters = ProcessMemoryCounters()
        counters.size = c.sizeof(counters)
        read = c.windll.psapi.GetProcessMemoryInfo
        read.argtypes = (w.HANDLE, c.POINTER(ProcessMemoryCounters), w.DWORD)
        if read(w.HANDLE(-1), c.byref(counters), counters.size):
            return round(counters.peak / 2**20, 1)
        return None
    import resource

    scale = 2**20 if sys.platform == "darwin" else 2**10
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale, 1)


def _worker() -> None:
    spec = json.load(sys.stdin)
    sys.path.insert(0, spec["backend"])
    from dmag.ingest import Ingestor, _pdf_page
    from dmag.schema import DocumentCoverage

    path = Path(spec["pdf"])
    pages = spec["pages"]
    coverage = DocumentCoverage(document=path.name, unit="page", available=[str(p) for p in pages])
    wall, cpu = perf_counter(), process_time()
    if spec["candidate"]:
        from dmag.financial import FinancialExtractor

        ingestor = Ingestor(local_finance=True)
        chunks = ingestor._parse_pdf(path, coverage, page_numbers=pages)
        extractor = FinancialExtractor(None, local_only=True)
        evidence = extractor.extract(chunks)
        issues = ingestor.financial_review + extractor.review
    else:
        import pdfplumber
        from dmag.financial_source import dated_prose_figures, structured_pdf_figures

        evidence, issues = [], []
        with pdfplumber.open(path) as pdf:
            for number in pages:
                chunks = _pdf_page(path.name, number, pdf.pages[number - 1], coverage)
                (coverage.read if chunks else coverage.unreadable).append(str(number))
                for chunk in chunks:
                    evidence.extend(structured_pdf_figures(chunk))
                    evidence.extend(dated_prose_figures(chunk))
    print(json.dumps({
        "evidence": [row.model_dump(mode="json") for row in evidence],
        "issues": [issue.model_dump(mode="json") for issue in issues],
        "coverage": coverage.model_dump(mode="json"),
        "extraction_seconds": round(perf_counter() - wall, 3),
        "worker_cpu_seconds": round(process_time() - cpu, 3),
        "worker_peak_rss_mib": _peak_rss_mib(),
        "api_attempts": 0,
        "api_tokens": 0,
    }))


def _run_worker(path, pages, backend, candidate, cache):
    env = {**os.environ, "DMAG_FINANCIAL_CACHE_DIR": str(cache), "PYTHONDONTWRITEBYTECODE": "1"}
    start = perf_counter()
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--worker"],
        input=json.dumps({"pdf": str(path), "pages": pages, "backend": str(backend), "candidate": candidate}),
        text=True, capture_output=True, env=env, check=True, timeout=120,
    )
    result = json.loads(process.stdout)
    result["wall_seconds_including_startup"] = round(perf_counter() - start, 3)
    return result


def _rasterize(original: Path, page_number: int, dest: Path) -> None:
    import pdfplumber

    with pdfplumber.open(original) as pdf:
        image = pdf.pages[page_number - 1].to_image(resolution=216, antialias=True).original
        image.convert("RGB").save(dest, format="PDF", resolution=216)


def run(pdf_dir: Path, baseline: Path) -> dict:
    from dataclasses import replace

    from dmag.schema import FinancialEvidence
    from evals.cim_pdf_benchmark import _labels, _read_json, score

    candidate = Path(__file__).resolve().parent.parent
    runs = []
    with TemporaryDirectory(prefix="dmag-heldout-") as temporary:
        scratch = Path(temporary)
        for document in _read_json(MANIFEST)["documents"]:
            path = pdf_dir / document["file"]
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != document["sha256"]:
                    raise ValueError(f"{path.name} differs from the frozen evaluation source.")
            labels = _labels(document)
            cases = [(path, labels, "native")]
            if raster_page := document.get("raster_page"):
                raster = scratch / f"raster-{path.name}"
                _rasterize(path, raster_page, raster)
                cases.append((raster, [replace(label, page=1) for label in labels if label.page == raster_page],
                              "rasterized-control"))
            for source, case_labels, representation in cases:
                pages = sorted({label.page for label in case_labels})
                cache = scratch / f"cache-{source.stem}"
                measurements = {}
                for mode, backend, is_candidate in (("frozen_native", baseline, False), ("local_first", candidate, True)):
                    for temperature in ("cold", "warm"):
                        result = _run_worker(source, pages, backend, is_candidate, cache)
                        figures = [FinancialEvidence.model_validate(row) for row in result.pop("evidence")]
                        result["scores"] = score(case_labels, figures, document.get("metric_aliases", {}))
                        result["issues"] = len(result["issues"])
                        measurements[f"{mode}_{temperature}"] = result
                runs.append({"document": document["file"], "representation": representation,
                             "source_url": document["url"], "measurements": measurements})
    return {"manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(), "runs": runs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--baseline-backend", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        _worker()
        return
    if args.pdf_dir is None or args.baseline_backend is None:
        parser.error("--pdf-dir and --baseline-backend are required")
    print(json.dumps(run(args.pdf_dir.resolve(), args.baseline_backend.resolve()), indent=2))


if __name__ == "__main__":
    main()
