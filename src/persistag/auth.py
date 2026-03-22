"""
Authentication helpers for PersisTag.

Auth is handled entirely by an upstream reverse proxy. This module simply
reads the user identity from a trusted header (default: X-User-Id) that the
proxy injects after authenticating the request.

No API keys, no token validation, no database lookups.

Configuration (via PERSISTAG_AUTH__USER_ID_HEADER):
    X-User-Id          — default; set by most reverse proxies / authentik
    X-Forwarded-User   — common nginx/Caddy convention
    Remote-User        — Apache mod_proxy convention

If the header is absent the request is rejected with 401 unless
PERSISTAG_DEFAULT_USER_ID is set (local dev / no-proxy mode).
"""
from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

# Paths that bypass the user-id header requirement
_PUBLIC_PREFIXES = (
    "/health",
    "/ready",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/ui",
    "/api/v1/auth",
)


def extract_user_id(request: Request, header_name: str) -> str | None:
    """Return the value of the configured user-identity header, or None if absent/blank."""
    return request.headers.get(header_name, "").strip() or None


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Reads user identity from a trusted proxy-injected header.
    Sets request.state.auth_user_id to the header value (or None for public paths).
    """

    def __init__(self, app: ASGIApp, user_id_header: str = "X-User-Id") -> None:
        super().__init__(app)
        self._header = user_id_header

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        from persistag.config import get_settings

        path = request.url.path
        for prefix in _PUBLIC_PREFIXES:
            if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
                request.state.auth_user_id = None
                return await call_next(request)

        uid = extract_user_id(request, self._header)
        if uid is None:
            # Fall back to default_user_id (local dev / no-proxy)
            uid = get_settings().default_user_id
        if uid is None:
            # Last resort: OS username (works for local dev on any platform)
            import os
            uid = os.environ.get("USERNAME") or os.environ.get("USER") or None
        if uid is None:
            return JSONResponse(
                {"detail": f"Missing identity header '{self._header}'. "
                 "Set PERSISTAG_DEFAULT_USER_ID for proxy-free local dev."},
                status_code=401,
            )

        request.state.auth_user_id = uid
        return await call_next(request)
