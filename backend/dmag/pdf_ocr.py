"""Targeted offline OCR. Text recognition never assigns a chart value to a series."""

import csv
import io
import os
from collections import defaultdict
from pathlib import Path
import shutil
import subprocess

from .config import TESSERACT_COMMAND
from .financial_cache import cache_key, cached_json

_MAX_PIXELS = 3_000_000
_MIN_CONFIDENCE = 85


def raster_regions(page, native_lines: list[dict]):
    left, top, right, bottom = page.bbox
    area = (right - left) * (bottom - top)
    regions = []
    for image in page.images:
        box = (
            max(left, image["x0"]), max(top, image["top"]),
            min(right, image["x1"]), min(bottom, image["bottom"]),
        )
        width, height = box[2] - box[0], box[3] - box[1]
        if min(width, height) < 45 or width * height < area * 0.03:
            continue
        visible_text = sum(
            1 for line in native_lines
            if box[0] <= (line["x0"] + line["x1"]) / 2 <= box[2] and box[1] <= line["top"] <= box[3]
        )
        if visible_text < 3:
            regions.append(box)
    if not native_lines and not regions:
        regions = [page.bbox]
    selected = []
    for box in sorted(set(regions), key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True):
        if not any(b[0] <= box[0] and b[1] <= box[1] and b[2] >= box[2] and b[3] >= box[3] for b in selected):
            selected.append(box)
    return selected


def _tesseract():
    configured = TESSERACT_COMMAND or shutil.which("tesseract")
    if configured:
        return configured
    program_files = os.getenv("ProgramFiles")
    if program_files:
        default = Path(program_files) / "Tesseract-OCR" / "tesseract.exe"
        if default.is_file():
            return str(default)
    return None


def _words_from_tsv(tsv: str, bbox, width: int, height: int):
    lines = defaultdict(list)
    left, top, right, bottom = bbox
    dx, dy = (right - left) / width, (bottom - top) / height
    for word in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
        value = (word.get("text") or "").strip()
        if word.get("level") != "5" or not value:
            continue
        group = tuple(word[key] for key in ("block_num", "par_num", "line_num"))
        x, y, w, h = (int(word[key]) for key in ("left", "top", "width", "height"))
        lines[group].append({
            "text": value, "x0": left + x * dx, "x1": left + (x + w) * dx,
            "top": top + y * dy, "bottom": top + (y + h) * dy,
            "confidence": float(word["conf"]),
        })
    # Discard the whole line when a token is uncertain, including signs and separators.
    good_words = [word for line in lines.values() if all(w["confidence"] >= _MIN_CONFIDENCE for w in line) for word in line]
    physical_rows: list[list[dict]] = []
    for word in sorted(good_words, key=lambda word: ((word["top"] + word["bottom"]) / 2, word["x0"])):
        center = (word["top"] + word["bottom"]) / 2
        if physical_rows and abs(center - (physical_rows[-1][0]["top"] + physical_rows[-1][0]["bottom"]) / 2) <= 3:
            physical_rows[-1].append(word)
        else:
            physical_rows.append([word])
    for row in physical_rows:
        row.sort(key=lambda word: word["x0"])
    return {
        "words": [word for row in physical_rows for word in row],
        "lines": [{
            "text": " ".join(word["text"] for word in row),
            "x0": row[0]["x0"], "x1": max(word["x1"] for word in row),
            "top": min(word["top"] for word in row), "bottom": max(word["bottom"] for word in row),
        } for row in physical_rows],
    }


def recognize_region(page, bbox, document_digest: str, page_number: int):
    command = _tesseract()
    if not command:
        return None
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    dpi = min(250, 72 * (_MAX_PIXELS / (width * height)) ** 0.5)
    # The file fingerprint invalidates results when the configured binary changes.
    binary = Path(shutil.which(command) or command)
    try:
        version = binary.stat().st_mtime_ns
    except OSError:
        return None
    key = cache_key("ocr-v2", document_digest, page_number, bbox, dpi, _MIN_CONFIDENCE, str(binary), version, "eng")

    def produce():
        crop = page.crop(bbox)
        try:
            image = crop.to_image(resolution=dpi, antialias=True).original
            stream = io.BytesIO()
            image.save(stream, format="PNG")
            image_bytes = stream.getvalue()
            # Try sparse text segmentation when treating the crop as a single block yields no readable lines.
            for mode in ("6", "11"):
                try:
                    result = subprocess.run(
                        [str(binary), "stdin", "stdout", "-l", "eng", "--psm", mode, "tsv"],
                        input=image_bytes, capture_output=True, check=True, timeout=7,
                    )
                except subprocess.TimeoutExpired:
                    continue
                recognized = _words_from_tsv(result.stdout.decode("utf-8"), bbox, image.width, image.height)
                if recognized["lines"]:
                    return recognized
            return None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        finally:
            crop.close()

    return cached_json(key, produce)
