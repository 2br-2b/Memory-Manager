"""
Per-user token-bucket rate limiter middleware.

Each user gets an independent token bucket. Tokens refill continuously at
`rate` tokens/second up to `capacity`. Each request consumes one token.
When the bucket is empty the request is rejected with HTTP 429.

Admin-scoped requests are exempt from rate limiting (they hit internal
endpoints that don't face the public).
"""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


@dataclass
class TokenBucket:
    capacity: float
    rate: float          # tokens per second
    tokens: float
    last_refill: float = field(default_factory=time.monotonic)

    def consume(self) -> bool:
        """Refill and attempt to consume one token. Returns True if allowed."""
        now = time.monotonic()
        elapsed = now - self.last_refill
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last_refill = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Token-bucket rate limiter keyed on the authenticated user_id.

    Parameters
    ----------
    app:
        The ASGI application to wrap.
    ingest_rate:
        Maximum sustained ingest turns per second per user (default 5/s = 300/min).
    retrieve_rate:
        Maximum sustained retrieve calls per second per user (default 10/s = 600/min).
    burst:
        Bucket capacity multiplier — allows short bursts above the sustained rate.
        A value of 10 means a user can fire 10 × rate requests instantly before
        being throttled down to the sustained rate.
    max_buckets:
        Maximum number of user buckets to keep in memory (LRU eviction).
    """

    _INGEST_PATH = "/api/v1/ingest/turn"
    _RETRIEVE_PATH = "/api/v1/retrieve"

    def __init__(
        self,
        app: object,
        *,
        ingest_rate: float = 5.0,
        retrieve_rate: float = 10.0,
        burst: float = 10.0,
        max_buckets: int = 10_000,
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self._ingest_rate = ingest_rate
        self._retrieve_rate = retrieve_rate
        self._burst = burst
        self._max_buckets = max_buckets
        # Two separate LRU caches — ingest and retrieve — so they don't share quota.
        self._ingest_buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        self._retrieve_buckets: OrderedDict[str, TokenBucket] = OrderedDict()

    def _get_bucket(
        self,
        cache: OrderedDict[str, TokenBucket],
        key: str,
        rate: float,
    ) -> TokenBucket:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        bucket = TokenBucket(
            capacity=max(1.0, rate * self._burst),
            rate=rate,
            tokens=max(1.0, rate * self._burst),
        )
        cache[key] = bucket
        if len(cache) > self._max_buckets:
            cache.popitem(last=False)
        return bucket

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        # Only rate-limit the hot paths.
        if path not in (self._INGEST_PATH, self._RETRIEVE_PATH):
            return await call_next(request)

        # Admin-scoped callers are exempt.
        auth_scope: str = getattr(request.state, "auth_scope", "user")
        if auth_scope == "admin":
            return await call_next(request)

        user_id: str | None = getattr(request.state, "auth_user_id", None)
        # Unauthenticated requests fall through to the auth middleware rejection;
        # we use a per-IP fallback key so bots without a user_id are still limited.
        key = user_id or (request.client.host if request.client else "unknown")

        if path == self._INGEST_PATH:
            bucket = self._get_bucket(self._ingest_buckets, key, self._ingest_rate)
        else:
            bucket = self._get_bucket(self._retrieve_buckets, key, self._retrieve_rate)

        if not bucket.consume():
            retry_after = int(1.0 / bucket.rate) + 1
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Slow down your request rate."},
                headers={"Retry-After": str(retry_after)},
            )

        return await call_next(request)
