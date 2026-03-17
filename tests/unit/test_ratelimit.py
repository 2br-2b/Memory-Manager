"""Unit tests for the token-bucket rate limiter middleware."""
from __future__ import annotations

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from memoryweave.ratelimit import RateLimitMiddleware, TokenBucket


# ── TokenBucket unit tests ────────────────────────────────────────────────


class TestTokenBucket:
    def test_full_bucket_allows_consume(self) -> None:
        bucket = TokenBucket(capacity=10.0, rate=1.0, tokens=10.0)
        assert bucket.consume() is True
        assert abs(bucket.tokens - 9.0) < 0.05

    def test_empty_bucket_rejects(self) -> None:
        bucket = TokenBucket(capacity=10.0, rate=1.0, tokens=0.0)
        assert bucket.consume() is False

    def test_tokens_do_not_exceed_capacity(self) -> None:
        # Simulate a large elapsed time — tokens should cap at capacity.
        bucket = TokenBucket(capacity=5.0, rate=1.0, tokens=0.0)
        # Manually wind back last_refill by 100 seconds.
        bucket.last_refill -= 100.0
        bucket.consume()
        # After consuming 1 token from the refilled (capped) bucket: tokens = 4.
        assert abs(bucket.tokens - 4.0) < 0.05

    def test_partial_refill_allows_consume(self) -> None:
        bucket = TokenBucket(capacity=10.0, rate=2.0, tokens=0.0)
        # Wind back by 0.6 seconds → 1.2 tokens added → should allow 1 consume.
        bucket.last_refill -= 0.6
        assert bucket.consume() is True

    def test_partial_refill_not_enough(self) -> None:
        bucket = TokenBucket(capacity=10.0, rate=1.0, tokens=0.0)
        # Wind back by 0.4 seconds → 0.4 tokens added → not enough.
        bucket.last_refill -= 0.4
        assert bucket.consume() is False


# ── Middleware integration tests via TestClient ────────────────────────────


def _make_app(ingest_rate: float = 100.0, retrieve_rate: float = 100.0) -> TestClient:
    """Build a minimal Starlette app wrapped with RateLimitMiddleware."""

    async def ingest(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    async def retrieve(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    async def other(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    app = Starlette(
        routes=[
            Route("/api/v1/ingest/turn", ingest, methods=["POST"]),
            Route("/api/v1/retrieve", retrieve, methods=["POST"]),
            Route("/other", other, methods=["GET"]),
        ]
    )
    app.add_middleware(
        RateLimitMiddleware,
        ingest_rate=ingest_rate,
        retrieve_rate=retrieve_rate,
        burst=1000.0,
    )
    return TestClient(app, raise_server_exceptions=True)


class TestRateLimitMiddleware:
    def test_non_rate_limited_path_always_passes(self) -> None:
        client = _make_app(ingest_rate=0.001)  # extremely low rate
        # /other is not rate-limited — should always be 200.
        for _ in range(5):
            resp = client.get("/other")
            assert resp.status_code == 200

    def test_first_request_allowed(self) -> None:
        client = _make_app()
        resp = client.post("/api/v1/ingest/turn")
        assert resp.status_code == 200

    def test_burst_exhausted_returns_429(self) -> None:
        # ingest_rate=1.0, burst=1.0 → capacity = max(1.0, 1×1) = 1 token exactly.
        async def ingest(request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        app = Starlette(routes=[Route("/api/v1/ingest/turn", ingest, methods=["POST"])])
        app.add_middleware(RateLimitMiddleware, ingest_rate=1.0, burst=1.0)
        client = TestClient(app, raise_server_exceptions=True)

        assert client.post("/api/v1/ingest/turn").status_code == 200
        assert client.post("/api/v1/ingest/turn").status_code == 429

    def test_429_includes_retry_after_header(self) -> None:
        async def ingest(request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        app = Starlette(routes=[Route("/api/v1/ingest/turn", ingest, methods=["POST"])])
        app.add_middleware(RateLimitMiddleware, ingest_rate=1.0, burst=1.0)
        client = TestClient(app, raise_server_exceptions=True)

        client.post("/api/v1/ingest/turn")  # consume the one token
        resp = client.post("/api/v1/ingest/turn")
        assert resp.status_code == 429
        assert "Retry-After" in resp.headers

    def test_retrieve_path_rate_limited_independently(self) -> None:
        # Exhaust ingest bucket (1 token) but retrieve bucket should still pass.
        async def ingest(request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        async def retrieve(request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        app = Starlette(routes=[
            Route("/api/v1/ingest/turn", ingest, methods=["POST"]),
            Route("/api/v1/retrieve", retrieve, methods=["POST"]),
        ])
        app.add_middleware(RateLimitMiddleware, ingest_rate=1.0, retrieve_rate=100.0, burst=1.0)
        client = TestClient(app, raise_server_exceptions=True)

        client.post("/api/v1/ingest/turn")  # consume ingest token
        assert client.post("/api/v1/ingest/turn").status_code == 429
        assert client.post("/api/v1/retrieve").status_code == 200

    def test_admin_scope_bypasses_rate_limit(self) -> None:
        """Admin-scoped requests must not be throttled."""

        async def ingest(request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        app = Starlette(routes=[Route("/api/v1/ingest/turn", ingest, methods=["POST"])])
        app.add_middleware(RateLimitMiddleware, ingest_rate=1.0, burst=1.0)

        # Inject admin scope into request.state via a thin middleware.
        from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

        class _InjectAdmin(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
                request.state.auth_scope = "admin"
                return await call_next(request)

        app.add_middleware(_InjectAdmin)

        client = TestClient(app, raise_server_exceptions=True)
        for _ in range(5):
            resp = client.post("/api/v1/ingest/turn")
            assert resp.status_code == 200
