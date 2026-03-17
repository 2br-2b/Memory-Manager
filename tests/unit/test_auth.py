"""
Unit tests for authentication helpers and middleware.
No external services needed.
"""
from __future__ import annotations

import hashlib
import hmac
import unittest.mock as mock
from contextlib import AbstractContextManager
from typing import Any, Literal

import pytest
from fastapi import FastAPI
from starlette.requests import Request
from starlette.testclient import TestClient

from memoryweave.auth import (
    generate_api_key,
    require_admin,
    require_own_user,
)
import memoryweave.auth as _auth


# ─────────────────────────────────────────────────────────────
# Key generation and hashing
# ─────────────────────────────────────────────────────────────

class TestGenerateApiKey:
    def test_returns_tuple_of_two_strings(self):
        plaintext, digest = generate_api_key()
        assert isinstance(plaintext, str)
        assert isinstance(digest, str)

    def test_plaintext_has_mw_prefix(self):
        plaintext, _ = generate_api_key()
        assert plaintext.startswith("mw-")

    def test_hash_matches_plaintext(self):
        plaintext, digest = generate_api_key()
        assert _auth.hash_key(plaintext) == digest

    def test_each_call_produces_unique_key(self):
        keys = {generate_api_key()[0] for _ in range(20)}
        assert len(keys) == 20

    def test_hash_uses_blake2b_not_sha256(self):
        plaintext, digest = generate_api_key()
        sha256_digest = hashlib.sha256(plaintext.encode()).hexdigest()
        assert digest != sha256_digest

    def test_hash_is_64_hex_chars(self):
        # blake2b with digest_size=32 produces 64 hex chars
        _, digest = generate_api_key()
        assert len(digest) == 64
        assert all(c in "0123456789abcdef" for c in digest)


class TestHashKey:
    def test_same_input_same_output(self):
        assert _auth.hash_key("hello") == _auth.hash_key("hello")

    def test_different_inputs_different_outputs(self):
        assert _auth.hash_key("key-a") != _auth.hash_key("key-b")

    def test_compare_digest_safe(self):
        # Ensure the hash can be used with hmac.compare_digest
        h: str = _auth.hash_key("test-key")
        assert hmac.compare_digest(h, h)
        assert not hmac.compare_digest(h, _auth.hash_key("other"))


# ─────────────────────────────────────────────────────────────
# Token extraction
# ─────────────────────────────────────────────────────────────

def _make_request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope)


class TestExtractToken:
    def test_bearer_header(self):
        req = _make_request({"Authorization": "Bearer my-token"})
        assert _auth.extract_token(req) == "my-token"

    def test_x_api_key_header(self):
        req = _make_request({"X-Api-Key": "my-token"})
        assert _auth.extract_token(req) == "my-token"

    def test_bearer_takes_precedence_over_x_api_key(self):
        req = _make_request({"Authorization": "Bearer bearer-tok", "X-Api-Key": "xkey-tok"})
        assert _auth.extract_token(req) == "bearer-tok"

    def test_no_headers_returns_none(self):
        req = _make_request({})
        assert _auth.extract_token(req) is None

    def test_empty_bearer_returns_none(self):
        req = _make_request({"Authorization": "Bearer "})
        assert _auth.extract_token(req) is None

    def test_empty_x_api_key_returns_none(self):
        req = _make_request({"X-Api-Key": "   "})
        assert _auth.extract_token(req) is None

    def test_strips_whitespace_from_bearer(self):
        req = _make_request({"Authorization": "Bearer  spaced  "})
        assert _auth.extract_token(req) == "spaced"

    def test_non_bearer_auth_scheme_returns_none(self):
        req = _make_request({"Authorization": "Basic AAAAAAAAAAAAAAAAAA"})
        assert _auth.extract_token(req) is None


# ─────────────────────────────────────────────────────────────
# require_own_user
# ─────────────────────────────────────────────────────────────

def _make_state_request(auth_user_id: str | None, auth_scope: str) -> Request:
    req = _make_request({})
    req.state.auth_user_id = auth_user_id
    req.state.auth_scope = auth_scope
    return req


class TestRequireOwnUser:
    def test_passes_when_user_matches(self):
        req = _make_state_request("alice", "user")
        require_own_user(req, "alice")  # should not raise

    def test_raises_403_when_user_differs(self):
        from fastapi import HTTPException
        req = _make_state_request("alice", "user")
        with pytest.raises(HTTPException) as exc_info:
            require_own_user(req, "bob")
        assert exc_info.value.status_code == 403

    def test_admin_scope_bypasses_ownership_check(self):
        req = _make_state_request(None, "admin")
        require_own_user(req, "anyone")  # should not raise

    def test_raises_403_when_auth_user_id_is_none_and_scope_user(self):
        from fastapi import HTTPException
        req = _make_state_request(None, "user")
        with pytest.raises(HTTPException) as exc_info:
            require_own_user(req, "alice")
        assert exc_info.value.status_code == 403

    def test_missing_state_attributes_treated_as_user_scope(self):
        from fastapi import HTTPException
        req = _make_request({})  # no state set at all
        with pytest.raises(HTTPException):
            require_own_user(req, "alice")


# ─────────────────────────────────────────────────────────────
# require_admin
# ─────────────────────────────────────────────────────────────

class TestRequireAdmin:
    def test_passes_for_admin_scope(self):
        req = _make_state_request(None, "admin")
        require_admin(req)  # should not raise

    def test_raises_403_for_user_scope(self):
        from fastapi import HTTPException
        req = _make_state_request("alice", "user")
        with pytest.raises(HTTPException) as exc_info:
            require_admin(req)
        assert exc_info.value.status_code == 403

    def test_raises_403_when_no_state(self):
        from fastapi import HTTPException
        req = _make_request({})
        with pytest.raises(HTTPException):
            require_admin(req)


# ─────────────────────────────────────────────────────────────
# AuthMiddleware integration (no DB — mode=none and env-var keys)
# ─────────────────────────────────────────────────────────────

def _make_app_and_patch(
    mode: Literal["api_key", "none"] = "api_key",
    master_keys: list[str] | None = None,
) -> tuple[TestClient, AbstractContextManager[Any]]:
    """Return (TestClient, mock_patch) — caller must use mock_patch as a context manager."""
    from memoryweave.auth import AuthMiddleware
    from memoryweave.config import AuthSettings, Settings

    app = FastAPI()
    app.add_middleware(AuthMiddleware, get_postgres=lambda: None)

    @app.get("/api/v1/test")
    async def protected(request: Request) -> dict[str, object]:  # noqa: RUF029
        return {
            "auth_user_id": request.state.auth_user_id,
            "auth_scope": request.state.auth_scope,
        }
    _ = protected

    @app.get("/health")
    async def public() -> dict[str, object]:  # noqa: RUF029
        return {"ok": True}
    _ = public

    settings = mock.MagicMock(spec=Settings)
    settings.auth = AuthSettings(mode=mode, api_keys=master_keys or [])

    patch = mock.patch("memoryweave.config.get_settings", return_value=settings)
    return TestClient(app, raise_server_exceptions=True), patch


class TestAuthMiddleware:
    def test_public_path_bypasses_auth(self):
        client, patch = _make_app_and_patch(mode="api_key")
        with patch:
            resp = client.get("/health")
        assert resp.status_code == 200

    def test_mode_none_allows_all_requests(self):
        client, patch = _make_app_and_patch(mode="none")
        with patch:
            resp = client.get("/api/v1/test")
        assert resp.status_code == 200
        assert resp.json()["auth_scope"] == "admin"

    def test_missing_key_returns_401(self):
        client, patch = _make_app_and_patch(mode="api_key", master_keys=["valid-key"])
        with patch:
            resp = client.get("/api/v1/test")
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid API key"

    def test_invalid_key_returns_401(self):
        client, patch = _make_app_and_patch(mode="api_key", master_keys=["valid-key"])
        with patch:
            resp = client.get("/api/v1/test", headers={"X-Api-Key": "wrong-key"})
        assert resp.status_code == 401

    def test_valid_master_key_grants_admin_scope(self):
        client, patch = _make_app_and_patch(mode="api_key", master_keys=["my-master-key"])
        with patch:
            resp = client.get("/api/v1/test", headers={"X-Api-Key": "my-master-key"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["auth_scope"] == "admin"
        assert data["auth_user_id"] is None

    def test_bearer_token_accepted_for_master_key(self):
        client, patch = _make_app_and_patch(mode="api_key", master_keys=["bearer-master"])
        with patch:
            resp = client.get("/api/v1/test", headers={"Authorization": "Bearer bearer-master"})
        assert resp.status_code == 200
        assert resp.json()["auth_scope"] == "admin"
