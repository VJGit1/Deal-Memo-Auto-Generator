"""Shared helpers for the setup and start scripts (standard library only)."""

from __future__ import annotations

import os
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
IS_WINDOWS = sys.platform == "win32"
VENV = ROOT / "venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
NPM = "npm.cmd" if IS_WINDOWS else "npm"


def read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def env_value(name: str) -> str:
    return os.environ.get(name) or read_env_file().get(name, "")


def has_api_key() -> bool:
    return bool(env_value("GEMINI_API_KEY") or env_value("GOOGLE_API_KEY"))


def redis_address() -> tuple[str, int]:
    parsed = urlparse(env_value("REDIS_URL") or "redis://localhost:6379/0")
    return parsed.hostname or "localhost", parsed.port or 6379


def redis_reachable(timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection(redis_address(), timeout=timeout):
            return True
    except OSError:
        return False


def find_tesseract() -> str | None:
    configured = env_value("DMAG_TESSERACT")
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("tesseract")
    if found:
        return found
    if IS_WINDOWS:
        default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe"
        if default.is_file():
            return str(default)
    return None


def docker_compose_command() -> list[str] | None:
    if shutil.which("docker"):
        return ["docker", "compose"]
    return None
