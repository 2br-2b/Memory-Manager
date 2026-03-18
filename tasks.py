"""
MemoryWeave invoke tasks.

Usage:
    uv run inv --list                  # list all tasks
    uv run inv up                      # start full stack (auto-detects Ollama mode)
    uv run inv up --ollama-docker      # force Docker-managed Ollama
    uv run inv db                      # start Postgres + Qdrant only
    uv run inv api                     # start API service only (db must be running)
    uv run inv ui                      # start UI service only (api must be running)
    uv run inv ollama                  # start Ollama container + pull models
    uv run inv down                    # stop all services
    uv run inv logs                    # tail all logs
    uv run inv logs --service api      # tail a specific service
    uv run inv migrate                 # run DB migrations manually
    uv run inv test                    # run unit tests
    uv run inv test --integration      # run integration tests (needs db running)
    uv run inv lint                    # ruff + pyright
    uv run inv dev                     # run API locally (no Docker)
    uv run inv ps                      # show running container status
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from invoke import Collection, Context, task

ROOT = Path(__file__).parent

# ── Helpers ───────────────────────────────────────────────────────────────────

def _env_value(key: str) -> str:
    """Read a value from .env, falling back to the environment."""
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{key}="):
                return line[len(key) + 1:]
    return os.environ.get(key, "")


def _ollama_in_docker() -> bool:
    """Return True if .env says to run Ollama inside Docker Compose."""
    return _env_value("MEMORYWEAVE_OLLAMA_DOCKER").strip().lower() == "true"


def _compose(c: Context, *args: str, profiles: list[str] | None = None, **kwargs) -> None:
    """Run a docker compose command with the given profiles."""
    profile_flags = " ".join(f"--profile {p}" for p in (profiles or []))
    c.run(f"docker compose {profile_flags} {' '.join(args)}", pty=False, **kwargs)


def _default_profiles(ollama_docker: bool | None = None) -> list[str]:
    use_docker_ollama = _ollama_in_docker() if ollama_docker is None else ollama_docker
    profiles = ["db", "app"]
    if use_docker_ollama:
        profiles.append("llm")
    return profiles


# ── Infrastructure ────────────────────────────────────────────────────────────

@task(help={"detach": "Run in background (default: True)"})
def db(c, detach=True):
    """Start Postgres and Qdrant."""
    flags = "-d" if detach else ""
    _compose(c, f"up {flags}", profiles=["db"])


@task
def ollama(c):
    """Start the Ollama container and pull required models."""
    _compose(c, "up -d ollama", profiles=["llm"])
    _compose(c, "run --rm ollama-init", profiles=["llm"])


@task
def migrate(c):
    """Run database migrations (requires Postgres to be running)."""
    c.run(
        'uv run python -c "'
        "import asyncio; "
        "from memoryweave.migrations import run_migrations; "
        "from memoryweave.config import get_settings; "
        'asyncio.run(run_migrations(get_settings().storage.postgres.dsn))"',
        pty=False,
    )


# ── Application services ──────────────────────────────────────────────────────

@task(help={"detach": "Run in background (default: True)"})
def api(c, detach=True):
    """Start the MemoryWeave API container (requires db to be running)."""
    flags = "-d" if detach else ""
    _compose(c, f"up {flags} memoryweave", profiles=["app"])


@task(help={"detach": "Run in background (default: True)"})
def ui(c, detach=True):
    """Start the React UI container (requires api to be running)."""
    flags = "-d" if detach else ""
    _compose(c, f"up {flags} ui", profiles=["app"])


@task(
    help={
        "ollama-docker": "Force Docker-managed Ollama regardless of .env setting",
        "build": "Rebuild images before starting (default: True)",
        "detach": "Run in background (default: True)",
    }
)
def up(c, ollama_docker=None, build=True, detach=True):
    """Start the full stack (API + UI + DB, plus Ollama if configured)."""
    profiles = _default_profiles(ollama_docker)
    flags = []
    if detach:
        flags.append("-d")
    if build:
        flags.append("--build")
    flag_str = " ".join(flags)
    _compose(c, f"up {flag_str}", profiles=profiles)

    api_key = _env_value("MEMORYWEAVE_AUTH__API_KEYS").strip()
    print("\n  API:  http://localhost:8005")
    print("  UI:   http://localhost:5173")
    print("  Docs: http://localhost:8005/docs")
    if "llm" in profiles:
        print("  Ollama: http://localhost:11434")
    if api_key:
        print(f"\n  MCP API key: {api_key}")
    print()


@task(help={"volumes": "Also remove named volumes (wipes all data)"})
def down(c, volumes=False):
    """Stop all services."""
    flags = "-v" if volumes else ""
    _compose(c, f"down {flags}")


@task
def restart(c):
    """Restart the full stack without rebuilding."""
    profiles = _default_profiles()
    profile_flags = " ".join(f"--profile {p}" for p in profiles)
    _compose(c, "restart", profiles=profiles)


@task
def ps(c):
    """Show running container status."""
    c.run("docker compose ps")


# ── Logs ──────────────────────────────────────────────────────────────────────

SERVICE_ALIASES = {
    "api": "memoryweave",
    "app": "memoryweave",
}

@task(
    help={
        "service": "Service name: api, ui, postgres, qdrant, ollama (default: all)",
        "tail": "Number of lines to show from the end (default: 50)",
    }
)
def logs(c, service="", tail=50):
    """Tail logs for all services or a specific one."""
    svc = SERVICE_ALIASES.get(service, service)
    target = f" {svc}" if svc else ""
    c.run(f"docker compose logs -f --tail={tail}{target}", pty=False)


# ── Development (local, no Docker for the API) ────────────────────────────────

@task
def dev(c):
    """Run the API locally with hot-reload (requires db services running)."""
    c.run(
        "uv run uvicorn memoryweave.main:app "
        "--reload "
        '--reload-exclude "logs/*" '
        '--reload-exclude "scripts/*" '
        "--host 0.0.0.0 --port 8005",
        pty=False,
    )


@task
def dev_ui(c):
    """Run the UI dev server locally (proxies to localhost:8005)."""
    c.run("npm --prefix ui run dev", pty=False)


# ── Testing ───────────────────────────────────────────────────────────────────

@task(
    help={
        "integration": "Run integration tests (requires Postgres + Qdrant running)",
        "path": "Specific test file or test id (e.g. tests/unit/test_mmr.py::test_name)",
        "verbose": "Pass -v to pytest",
    }
)
def test(c, integration=False, path="", verbose=True):
    """Run unit tests (or integration tests with --integration)."""
    v_flag = "-v" if verbose else ""
    if integration:
        target = path or "tests/integration/"
        c.run(f"INTEGRATION_TESTS=1 uv run pytest {target} {v_flag}")
    else:
        target = path or "tests/unit/"
        c.run(f"uv run pytest {target} {v_flag}")


# ── Linting / type checking ───────────────────────────────────────────────────

@task
def lint(c):
    """Run ruff linter."""
    c.run("uv run ruff check src/ tests/")


@task
def typecheck(c):
    """Run pyright type checker."""
    c.run("uv run pyright")


@task(pre=[lint, typecheck])
def check(c):
    """Run all checks (lint + typecheck)."""


# ── Consolidation / admin ─────────────────────────────────────────────────────

@task(help={"user": "Run consolidation for a specific user_id only"})
def consolidate(c, user=""):
    """Trigger the nightly consolidation job via the admin API."""
    api_key = _env_value("MEMORYWEAVE_AUTH__API_KEYS").strip()
    header = f'-H "X-API-Key: {api_key}"' if api_key else ""
    body = f'{{"user_id": "{user}"}}' if user else "{}"
    c.run(
        f'curl -s -X POST http://localhost:8005/api/v1/admin/consolidate '
        f'-H "Content-Type: application/json" {header} '
        f"-d '{body}' | python -m json.tool"
    )


# ── Namespace ─────────────────────────────────────────────────────────────────

ns = Collection(
    db, ollama, migrate,
    api, ui, up, down, restart, ps, logs,
    dev, dev_ui,
    test, lint, typecheck, check,
    consolidate,
)
