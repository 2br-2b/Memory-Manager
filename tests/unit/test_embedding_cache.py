"""
Unit tests for CachedEmbeddingProvider.
No external services required.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from memoryweave.processing.embedding import CachedEmbeddingProvider, EmbeddingProvider


def _make_inner(dim: int = 4) -> MagicMock:
    inner = MagicMock(spec=EmbeddingProvider)
    inner.dimension = dim
    inner.embed_one = AsyncMock(side_effect=lambda text: [0.1, 0.2, 0.3, 0.4])
    inner.embed = AsyncMock(side_effect=lambda texts: [[0.1, 0.2, 0.3, 0.4]] * len(texts))
    return inner


class TestCachedEmbeddingProvider:
    @pytest.mark.asyncio
    async def test_dimension_delegates_to_inner(self):
        inner = _make_inner(dim=768)
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        assert cached.dimension == 768

    @pytest.mark.asyncio
    async def test_embed_bypasses_cache(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        await cached.embed(["hello", "world"])
        inner.embed.assert_called_once_with(["hello", "world"])

    @pytest.mark.asyncio
    async def test_first_call_is_cache_miss(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        await cached.embed_one("hello")
        inner.embed_one.assert_called_once_with("hello")

    @pytest.mark.asyncio
    async def test_second_call_is_cache_hit(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        await cached.embed_one("hello")
        await cached.embed_one("hello")
        # Only one actual call to the inner provider
        inner.embed_one.assert_called_once()

    @pytest.mark.asyncio
    async def test_different_texts_both_computed(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        await cached.embed_one("hello")
        await cached.embed_one("world")
        assert inner.embed_one.call_count == 2

    @pytest.mark.asyncio
    async def test_cache_evicts_lru_entry(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=2)
        # Fill cache: "a" then "b"
        await cached.embed_one("a")
        await cached.embed_one("b")
        # Access "a" to make it MRU
        await cached.embed_one("a")
        # Add "c" — this should evict "b" (LRU), not "a"
        await cached.embed_one("c")
        # "a" should still be cached — no extra call
        call_count_before = inner.embed_one.call_count
        await cached.embed_one("a")
        assert inner.embed_one.call_count == call_count_before  # hit

    @pytest.mark.asyncio
    async def test_cache_disabled_when_size_zero(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=0)
        await cached.embed_one("hello")
        await cached.embed_one("hello")
        # Both calls reach the inner provider
        assert inner.embed_one.call_count == 2

    @pytest.mark.asyncio
    async def test_returns_correct_vector(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        vec = await cached.embed_one("test")
        assert vec == [0.1, 0.2, 0.3, 0.4]

    @pytest.mark.asyncio
    async def test_cached_vector_matches_original(self):
        inner = _make_inner()
        cached = CachedEmbeddingProvider(inner, cache_size=10)
        vec1 = await cached.embed_one("test")
        vec2 = await cached.embed_one("test")
        assert vec1 == vec2
