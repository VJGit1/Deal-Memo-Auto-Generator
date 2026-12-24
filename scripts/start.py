"""Start Redis (if needed), the RQ worker, the API, and the frontend: python scripts/start.py"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time

from common import (
    BACKEND, FRONTEND, IS_WINDOWS, NPM, ROOT, VENV_PYTHON,
    docker_compose_command, has_api_key, redis_address, redis_reachable,
)


def fail(message: str) -> int:
    print(f"\nCannot start DMAG: {message}")
    return 1


def main() -> int:
    python = str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable
    if not VENV_PYTHON.is_file():
        print("Warning: ./venv not found; using the current Python. Run scripts/setup.py first.")
    if not (FRONTEND / "node_modules").is_dir():
        return fail("frontend dependencies are missing. Run: python scripts/setup.py")
    if not has_api_key():
        return fail("no Gemini API key. Copy .env.example to .env and set GEMINI_API_KEY.")

    if not redis_reachable():
        compose = docker_compose_command()
        if compose:
            print("Starting Redis with Docker Compose...")
            subprocess.run([*compose, "up", "-d"], cwd=ROOT, check=False)
            for _ in range(20):
                if redis_reachable():
                    break
                time.sleep(1)
        if not redis_reachable():
            host, port = redis_address()
            return fail(
                f"Redis is not reachable at {host}:{port}. Start Docker Desktop, or run a local Redis "
                "and set REDIS_URL in .env."
            )

    processes = [
        ("worker", subprocess.Popen([python, "-m", "api.worker"], cwd=BACKEND)),
        ("api", subprocess.Popen([python, "-m", "uvicorn", "api.main:app", "--port", "8000"], cwd=BACKEND)),
        ("frontend", subprocess.Popen([shutil.which(NPM) or NPM, "run", "dev"], cwd=FRONTEND)),
    ]
    print("\nDMAG is starting. API health: http://localhost:8000/api/health")
    print("Open the URL Vite prints (normally http://localhost:5173). Ctrl+C stops everything.\n")
    try:
        while True:
            for name, process in processes:
                if process.poll() is not None:
                    print(f"\n{name} exited with code {process.returncode}; stopping.")
                    return process.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        for _, process in processes:
            if process.poll() is None:
                process.terminate()
        for _, process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
