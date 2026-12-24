"""
Shared Gemini helpers: retries with exponential backoff + structured logging.

All generate_content / embed_content call sites should go through this module
so rate limits and transient errors are handled consistently.
"""

from __future__ import annotations

import json
import os
import random
import socket
import time
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

import structlog
from google import genai

from .config import EMBED_MAX_RETRIES, GEMINI_MAX_RETRIES, GEMINI_MODEL
from contextlib import contextmanager
from contextvars import ContextVar

_usage: ContextVar[dict | None] = ContextVar("gemini_usage", default=None)


@contextmanager
def capture_api_usage():
    readings: dict[str, dict] = {}
    token = _usage.set(readings)
    try:
        yield readings
    finally:
        _usage.reset(token)

logger = structlog.get_logger(__name__)

T = TypeVar("T")

# ---------------------------------------------------------------------------
# DNS Fallback (fixes networks like campus Wi-Fi blocking generativelanguage.googleapis.com)
# ---------------------------------------------------------------------------
_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_DNS_CACHE: dict[str, list[str]] = {}


def _resolve_doh(hostname: str) -> list[str]:
    if hostname in _DNS_CACHE:
        return _DNS_CACHE[hostname]
    fallback_ips = {
        "generativelanguage.googleapis.com": [
            "172.217.116.4",
            "172.217.115.4",
            "172.217.114.4",
            "172.217.113.4",
            "172.217.119.4",
        ]
    }
    try:
        url = f"https://cloudflare-dns.com/dns-query?name={hostname}&type=A"
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/dns-json", "User-Agent": "curl/8.0"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode())
            ips = [ans["data"] for ans in data.get("Answer", []) if ans.get("type") == 1]
            if ips:
                _DNS_CACHE[hostname] = ips
                return ips
    except Exception:
        pass
    return fallback_ips.get(hostname, [])


def _custom_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _ORIGINAL_GETADDRINFO(host, port, family, type, proto, flags)
    except socket.gaierror:
        ips = _resolve_doh(str(host))
        if ips:
            for ip in ips:
                try:
                    return _ORIGINAL_GETADDRINFO(ip, port, family, type, proto, flags)
                except Exception:
                    continue
        raise


# Opt-in only: for networks that block Google DNS (set DMAG_DNS_FALLBACK=1).
if os.getenv("DMAG_DNS_FALLBACK") == "1" and socket.getaddrinfo is not _custom_getaddrinfo:
    socket.getaddrinfo = _custom_getaddrinfo



def is_retryable(exc: BaseException) -> bool:
    """True for rate limits and transient Gemini/API failures."""
    msg = str(exc).lower()
    if "429" in msg or "resource_exhausted" in msg:
        return True
    if "rate" in msg and "limit" in msg:
        return True
    if "503" in msg or "unavailable" in msg or "timeout" in msg:
        return True
    if "500" in msg or "internal" in msg:
        return True
    if "11001" in msg or "getaddrinfo" in msg or "connection" in msg or "network" in msg:
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    return code in {408, 429, 500, 502, 503, 504}


def retry_call(
    fn: Callable[[], T],
    *,
    max_retries: int = GEMINI_MAX_RETRIES,
    model: str | None = None,
    job_id: str | None = None,
    step: str | None = None,
    op: str = "gemini_call",
) -> T:
    """
    Run ``fn`` with exponential backoff on retryable errors.

    Delay = min(2**attempt, 30) + jitter. Non-retryable errors raise immediately.
    """
    last_err: BaseException | None = None
    t0 = time.perf_counter()
    for attempt in range(max_retries):
        readings = _usage.get()
        counts = readings.setdefault(step or op, {
            "attempts": 0, "successful": 0, "responses_without_usage": 0,
            "input_tokens": 0, "output_tokens": 0, "reported_total_tokens": 0,
        }) if readings is not None else None
        if counts is not None:
            counts["attempts"] += 1
        try:
            result = fn()
            if counts is not None:
                counts["successful"] += 1
                usage = getattr(result, "usage_metadata", None)
                reported = getattr(usage, "total_token_count", None)
                if isinstance(reported, int):
                    counts["reported_total_tokens"] += reported
                    for target, field in (("input_tokens", "prompt_token_count"), ("output_tokens", "candidates_token_count")):
                        value = getattr(usage, field, None)
                        if isinstance(value, int):
                            counts[target] += value
                else:
                    counts["responses_without_usage"] += 1
            latency_ms = int((time.perf_counter() - t0) * 1000)
            logger.info(
                op,
                job_id=job_id,
                step=step,
                model=model,
                latency_ms=latency_ms,
                attempt=attempt + 1,
            )
            return result
        except Exception as exc:
            last_err = exc
            if not is_retryable(exc) or attempt >= max_retries - 1:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                logger.error(
                    f"{op}_failed",
                    job_id=job_id,
                    step=step,
                    model=model,
                    latency_ms=latency_ms,
                    attempt=attempt + 1,
                    error=str(exc),
                    retryable=is_retryable(exc),
                )
                raise
            delay = min(2**attempt, 30) + random.uniform(0, 0.5)
            logger.warning(
                f"{op}_retry",
                job_id=job_id,
                step=step,
                model=model,
                attempt=attempt + 1,
                delay_sec=round(delay, 2),
                error=str(exc),
            )
            time.sleep(delay)
    assert last_err is not None
    raise last_err


def gemini_api_key() -> str | None:
    """The configured key. GEMINI_API_KEY wins; GOOGLE_API_KEY is accepted as an alias."""
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip() or None


def get_client(api_key: str | None = None) -> genai.Client:
    key = api_key or gemini_api_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY not set. Copy .env.example to .env and add your key.")
    return genai.Client(api_key=key)


def generate_content(
    client: Any,
    *,
    model: str = GEMINI_MODEL,
    contents: Any,
    config: dict[str, Any] | None = None,
    max_retries: int = GEMINI_MAX_RETRIES,
    job_id: str | None = None,
    step: str | None = None,
) -> Any:
    """``client.models.generate_content`` with exponential backoff."""

    def _call():
        kwargs: dict[str, Any] = {"model": model, "contents": contents}
        if config is not None:
            kwargs["config"] = config
        return client.models.generate_content(**kwargs)

    return retry_call(
        _call,
        max_retries=max_retries,
        model=model,
        job_id=job_id,
        step=step,
        op="generate_content",
    )


def embed_content(
    client: Any,
    *,
    model: str,
    contents: Any,
    max_retries: int = EMBED_MAX_RETRIES,
    job_id: str | None = None,
    step: str | None = None,
) -> Any:
    """``client.models.embed_content`` with exponential backoff."""

    def _call():
        return client.models.embed_content(model=model, contents=contents)

    return retry_call(
        _call,
        max_retries=max_retries,
        model=model,
        job_id=job_id,
        step=step,
        op="embed_content",
    )


def configure_logging() -> None:
    """Configure structlog for JSON stdout (idempotent-ish)."""
    import logging
    import sys

    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
