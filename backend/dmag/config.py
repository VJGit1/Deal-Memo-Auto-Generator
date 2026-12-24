"""
DMAG Configuration.

Centralizes paths, constants, and settings.
Primary User: Associate / Analyst
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Paths (backend/ directory) — package lives at backend/dmag/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PROJECT_ROOT.parent

load_dotenv(REPO_ROOT / ".env")
load_dotenv(PROJECT_ROOT / ".env")

RAW_DIR = PROJECT_ROOT / "data" / "raw"
TEMPLATE_PATH = PROJECT_ROOT / "templates" / "memo_template.docx"
OUTPUT_DIR = PROJECT_ROOT / "output"

# Output files (in output/ folder)
OUTPUT_DOCX = OUTPUT_DIR / "final_memo.docx"
OUTPUT_JSON = OUTPUT_DIR / "final_memo_metadata.json"

# LLM
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_DELAY_SEC = 2
EMBED_MODELS = ["gemini-embedding-001", "text-embedding-004"]
GEMINI_MAX_RETRIES = int(os.getenv("GEMINI_MAX_RETRIES", "5"))

# RAG & Chunking
CHUNK_SIZE = 800
CHUNK_OVERLAP = 120
TOP_K = 5
TOP_K_CHUNKS = TOP_K  # alias kept for existing call sites
RERANK_CANDIDATES = 20  # hybrid candidate pool before cutting to TOP_K
EMBED_BATCH_SIZE = 16
EMBED_MAX_RETRIES = 5
RRF_K = 60  # Reciprocal Rank Fusion constant

# Quality & Safety (Human-in-the-Loop)
CONFIDENCE_THRESHOLD = 0.7  # Below this → mandatory manual review
MAX_AGENT_ROUNDS = 2  # generate → verify → re-retrieve repair rounds

# Financial reconciliation: relative tolerance on normalized magnitudes
# e.g. 0.01 → flag when |a-b| / max(|a|,|b|) > 1%
RECONCILE_RELATIVE_TOLERANCE = 0.01
# Financial extraction mode (DMAG_FINANCIAL_MODE):
#   hybrid (default) - read documents locally; ask Gemini only about excerpts that stay unresolved
#   local            - never call Gemini for figures
#   gemini           - legacy: send every excerpt to Gemini
# The old DMAG_LOCAL_FINANCIAL_EXTRACTION=1 flag still means "local".
FINANCIAL_MODE = os.getenv("DMAG_FINANCIAL_MODE") or (
    "local" if os.getenv("DMAG_LOCAL_FINANCIAL_EXTRACTION") == "1" else "hybrid"
)
if FINANCIAL_MODE not in {"hybrid", "local", "gemini"}:
    raise ValueError("DMAG_FINANCIAL_MODE must be hybrid, local, or gemini")
LOCAL_FINANCIAL_EXTRACTION = FINANCIAL_MODE != "gemini"
FINANCIAL_ESCALATION = FINANCIAL_MODE == "hybrid"
ESCALATION_MAX_CALLS = int(os.getenv("DMAG_ESCALATION_MAX_CALLS", "5"))  # model requests per job
# Hybrid mode also asks a vision model about chart/scanned regions that stay unresolved.
VISION_ENABLED = os.getenv("DMAG_VISION", "1") != "0"
VISION_MAX_CALLS = int(os.getenv("DMAG_VISION_MAX_CALLS", "6"))  # image requests per job
FINANCIAL_CACHE_DIR = Path(os.getenv("DMAG_FINANCIAL_CACHE_DIR", str(OUTPUT_DIR / ".financial-cache")))
TESSERACT_COMMAND = os.getenv("DMAG_TESSERACT")

# Jobs (Redis + RQ)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
RQ_QUEUE_NAME = os.getenv("RQ_QUEUE_NAME", "dmag")
JOB_TTL_SEC = int(os.getenv("JOB_TTL_SEC", "86400"))  # Redis key + artifact TTL
JOB_TIMEOUT_SEC = int(os.getenv("JOB_TIMEOUT_SEC", "1800"))  # RQ worker timeout
