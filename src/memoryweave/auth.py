"""
Authentication helpers and middleware for MemoryWeave.

Two layers:
  1. Env-var master keys (MEMORYWEAVE_AUTH__API_KEYS) — bootstrap / admin access.
  2. DB-stored keys (api_keys table) — per-user keys generated from the dashboard.

When auth.mode == "none", all requests pass through.
"""
from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

if TYPE_CHECKING:
    from memoryweave.storage.postgres import PostgresStore

# Paths that are always public (no auth required)
_PUBLIC_PREFIXES = (
    "/health",
    "/ready",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/ui",
    "/api/v1/auth",
)


def generate_api_key() -> tuple[str, str]:
    """Return (plaintext_key, sha256_hash). Plaintext is shown once and never stored."""
    key = "mw-" + secrets.token_urlsafe(40)
    return key, _hash_key(key)


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _extract_token(request: Request) -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip() or None
    x_api_key = request.headers.get("X-Api-Key", "").strip()
    return x_api_key or None


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Validates API keys for all /api/v1/* and /mcp/* paths.
    Skips validation when auth.mode == "none".
    Checks env-var master keys first, then DB-stored keys.
    """

    def __init__(
        self,
        app: ASGIApp,
        get_postgres: Callable[[], PostgresStore | None],
    ) -> None:
        super().__init__(app)
        self._get_postgres = get_postgres

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        from memoryweave.config import get_settings

        # Always public
        path = request.url.path
        for prefix in _PUBLIC_PREFIXES:
            if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
                return await call_next(request)

        settings = get_settings()
        if settings.auth.mode == "none":
            return await call_next(request)

        token = _extract_token(request)
        if token is None:
            return JSONResponse({"detail": "Missing API key"}, status_code=401)

        # Check env-var master keys (fast path — no DB)
        if token in settings.auth.api_keys:
            return await call_next(request)

        # Check DB-stored keys
        postgres = self._get_postgres()
        if postgres is not None:
            key_hash = _hash_key(token)
            record = await postgres.validate_api_key(key_hash)
            if record is not None:
                return await call_next(request)

        return JSONResponse({"detail": "Invalid API key"}, status_code=401)
