"""Shell-free Render startup entrypoint for database migrations, seed, and Uvicorn."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping

_DEFAULT_PORT = 8000
_MIN_PORT = 1
_MAX_PORT = 65535


def resolve_port(env: Mapping[str, str] | None = None) -> int:
    """Resolve and validate the HTTP port from ``PORT`` (defaults to 8000)."""
    environ = os.environ if env is None else env
    raw_port = environ.get("PORT", "").strip()
    if not raw_port:
        return _DEFAULT_PORT
    if not (raw_port.isascii() and raw_port.isdigit()):
        raise ValueError(f"PORT must be an ASCII decimal integer, got {raw_port!r}.")

    port = int(raw_port)
    if not (_MIN_PORT <= port <= _MAX_PORT):
        raise ValueError(f"PORT must be between {_MIN_PORT} and {_MAX_PORT}, got {port}.")
    return port


def build_uvicorn_argv(port: int, python_executable: str | None = None) -> list[str]:
    """Build the argv list used to replace the process with single-worker Uvicorn."""
    executable = python_executable or sys.executable
    return [
        executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        str(port),
        "--workers",
        "1",
    ]


def main() -> None:
    """Run Alembic migrations, idempotent demo seed, and exec into Uvicorn as PID 1."""
    port = resolve_port()
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    subprocess.run([sys.executable, "-m", "app.services.seed_service"], check=True)
    argv = build_uvicorn_argv(port)
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main()
