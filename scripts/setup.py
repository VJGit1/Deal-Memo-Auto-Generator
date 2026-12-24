"""One-command setup: python scripts/setup.py

Creates ./venv, installs backend and frontend dependencies, creates .env from
.env.example, and reports anything missing (API key, Redis, Tesseract).
"""

from __future__ import annotations

import shutil
import subprocess
import sys

from common import (
    BACKEND, FRONTEND, IS_WINDOWS, NPM, ROOT, VENV, VENV_PYTHON,
    docker_compose_command, find_tesseract, has_api_key, redis_reachable,
)


def run(command: list[str], cwd=None) -> None:
    print(f"$ {' '.join(command)}")
    subprocess.run(command, cwd=cwd, check=True)


def main() -> int:
    problems: list[str] = []
    if sys.version_info < (3, 11):
        print(f"Python 3.11 or newer is required (found {sys.version.split()[0]}).")
        return 1
    if not shutil.which(NPM):
        print("Node.js 18 or newer (with npm) is required: https://nodejs.org")
        return 1

    if not VENV_PYTHON.is_file():
        print(f"Creating virtual environment at {VENV}")
        run([sys.executable, "-m", "venv", str(VENV)])
    run([str(VENV_PYTHON), "-m", "pip", "install", "--upgrade", "pip"])
    run([str(VENV_PYTHON), "-m", "pip", "install", "-e", ".[dev]"], cwd=BACKEND)
    run([NPM, "install"], cwd=FRONTEND)

    env_file, example = ROOT / ".env", ROOT / ".env.example"
    if not env_file.exists() and example.exists():
        shutil.copyfile(example, env_file)
        print("Created .env from .env.example")
    if not has_api_key():
        problems.append("Add your Gemini API key to .env (GEMINI_API_KEY=...). Get one at https://aistudio.google.com/apikey")
    if not redis_reachable():
        if docker_compose_command():
            print("Redis is not running yet; scripts/start.py will start it with Docker Compose.")
        else:
            problems.append(
                "Redis is required for the job queue. Install Docker Desktop (the start script uses it), "
                "or run your own Redis and set REDIS_URL in .env."
            )
    if not find_tesseract():
        print("Note: Tesseract OCR not found. It is only needed for scanned PDFs with DMAG_LOCAL_FINANCIAL_EXTRACTION=1.")

    print()
    if problems:
        print("Setup finished with items to fix:")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("Setup complete.")
    interpreter = "venv\\Scripts\\python" if IS_WINDOWS else "venv/bin/python"
    print(f"Start DMAG with: {interpreter} scripts/start.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
