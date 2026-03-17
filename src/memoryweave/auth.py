"""
Authentication helpers and middleware for MemoryWeave.

Two layers:
  1. Env-var master keys (MEMORYWEAVE_AUTH__API_KEYS) — bootstrap / admin access.
  2. DB-stored keys (api_keys table) — per-user keys generated from the dashboard.

When auth.mode == "none", all requests pass through.

After successful validation the middleware sets two attributes on request.state:
  - auth_user_id (str | None)  — the user_id bound to the key, or None for master keys
  - auth_scope   (str)         — "admin" for master keys and admin-scoped DB keys, else "user"

Route handlers that operate on user data MUST call require_own_user() to enforce
ownership. Admin-only endpoints MUST call require_admin().
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import HTTPException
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
    """Return (plaintext_key, blake2b_hash). Plaintext is shown once and never stored."""
    key = "mw-" + secrets.token_urlsafe(40)
    return key, hash_key(key)


def hash_key(key: str) -> str:
    """Return a blake2b hex digest of key. Public so tests can verify hashing behaviour."""
    return hashlib.blake2b(key.encode(), digest_size=32).hexdigest()


def extract_token(request: Request) -> str | None:
    """Extract the bearer token or X-Api-Key value from a request. Public for testability."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip() or None
    x_api_key = request.headers.get("X-Api-Key", "").strip()
    return x_api_key or None


def require_own_user(request: Request, user_id: str) -> None:
    """Raise 403 if the authenticated caller does not own user_id (admin scope bypasses)."""
    if getattr(request.state, "auth_scope", "user") == "admin":
        return
    auth_user_id: str | None = getattr(request.state, "auth_user_id", None)
    if auth_user_id is None or auth_user_id != user_id:
        raise HTTPException(status_code=403, detail="Access denied")


def require_admin(request: Request) -> None:
    """Raise 403 if the authenticated caller does not have admin scope."""
    if getattr(request.state, "auth_scope", "user") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Validates API keys for all /api/v1/* and /mcp/* paths.
    Skips validation when auth.mode == "none".
    Checks env-var master keys first (always admin scope), then DB-stored keys.
    Sets request.state.auth_user_id and request.state.auth_scope.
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
                request.state.auth_user_id = None
                request.state.auth_scope = "none"
                return await call_next(request)

        settings = get_settings()
        if settings.auth.mode == "none":
            request.state.auth_user_id = None
            request.state.auth_scope = "admin"  # no-auth mode: full access
            return await call_next(request)

        token = extract_token(request)
        if token is None:
            return JSONResponse({"detail": "Invalid API key"}, status_code=401)

        # Check env-var master keys (fast path — no DB). Always admin scope.
        for master_key in settings.auth.api_keys:
            if hmac.compare_digest(token, master_key):
                request.state.auth_user_id = None
                request.state.auth_scope = "admin"
                return await call_next(request)

        # Check DB-stored keys
        postgres = self._get_postgres()
        if postgres is not None:
            key_hash = hash_key(token)
            record = await postgres.validate_api_key(key_hash)
            if record is not None:
                request.state.auth_user_id = record.user_id
                request.state.auth_scope = record.scope
                return await call_next(request)

        return JSONResponse({"detail": "Invalid API key"}, status_code=401)
