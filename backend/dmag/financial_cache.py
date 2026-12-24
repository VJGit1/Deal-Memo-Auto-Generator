"""Bounded local cache for content-addressed extraction artifacts."""

from hashlib import sha256
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from .config import FINANCIAL_CACHE_DIR

logger = logging.getLogger(__name__)
_MAX_ENTRY_BYTES = 512 * 1024
_MAX_ENTRIES = 256
_TTL_SECONDS = 7 * 24 * 60 * 60


def cache_key(*parts) -> str:
    return sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cached_json(key: str, produce):
    import time

    path = FINANCIAL_CACHE_DIR / f"{key}.json"
    try:
        stat = path.stat()
        if stat.st_size <= _MAX_ENTRY_BYTES and time.time() - stat.st_mtime <= _TTL_SECONDS:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    result = produce()
    if result is None:
        return None  # Transient failures can be retried.
    payload = json.dumps(result, ensure_ascii=False).encode()
    if len(payload) > _MAX_ENTRY_BYTES:
        return result
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(payload)
        temp.replace(path)
        entries = sorted(
            path.parent.glob("*.json"),
            key=lambda entry: entry.stat().st_mtime,
            reverse=True,
        )
        for entry in entries[_MAX_ENTRIES:]:
            entry.unlink(missing_ok=True)
    except OSError:
        logger.debug("Financial cache unavailable", exc_info=True)
    finally:
        if temp:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                logger.debug("Unable to clear financial cache temporary file", exc_info=True)
    return result
