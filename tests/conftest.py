"""
Shared pytest fixtures.

Unit tests: no external services.
Integration tests: require running Postgres + Qdrant (docker compose up).
Mark integration tests with @pytest.mark.integration.
Run with: INTEGRATION_TESTS=1 pytest tests/integration/
"""
from __future__ import annotations

import os
import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock

# ─────────────────────────────────────────────────────────────
# Markers
# ─────────────────────────────────────────────────────────────

def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: marks tests requiring live Postgres + Qdrant"
    )


def pytest_collection_modifyitems(config, items):
    if not os.environ.get("INTEGRATION_TESTS"):
        skip = pytest.mark.skip(reason="Set INTEGRATION_TESTS=1 to run")
        for item in items:
            if "integration" in item.keywords:
                item.add_marker(skip)


# ─────────────────────────────────────────────────────────────
# Unit test fixtures (no external services)
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def stub_llm():
    from tests.fixtures.stub_llm import StubLLMProvider
    return StubLLMProvider()


@pytest.fixture
def bm25_encoder():
    from memoryweave.processing.sparse import BM25SparseEncoder
    return BM25SparseEncoder()


@pytest.fixture
def settings():
    from memoryweave.config import Settings
    # Use all defaults — no env vars needed for unit tests
    return Settings()


# ─────────────────────────────────────────────────────────────
# Integration test fixtures
# ─────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def postgres(settings):
    from memoryweave.storage.postgres import PostgresStore
    store = PostgresStore(settings.storage.postgres)
    await store.connect()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def qdrant(settings):
    from memoryweave.processing.embedding import make_embedding_provider
    from memoryweave.storage.qdrant import QdrantStore
    embedder = make_embedding_provider(settings.embedding)
    store = QdrantStore(settings.storage.qdrant, embedder.dimension)
    await store.connect()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def tag_cache(postgres):
    from memoryweave.storage.tag_cache import TagCache
    cache = TagCache(ttl_seconds=5)
    cache.set_loader(postgres.load_full_tag_tree)
    return cache


@pytest_asyncio.fixture
async def ingestion_service(settings, postgres, qdrant, stub_llm, tag_cache):
    from memoryweave.processing.embedding import make_embedding_provider
    from memoryweave.processing.sparse import BM25SparseEncoder
    from memoryweave.services.ingestion import IngestionService

    embedder = make_embedding_provider(settings.embedding)
    encoder = BM25SparseEncoder()

    return IngestionService(
        settings=settings.ingestion,
        postgres=postgres,
        qdrant=qdrant,
        llm=stub_llm,
        embedder=embedder,
        sparse_encoder=encoder,
        tag_cache=tag_cache,
    )


@pytest_asyncio.fixture
async def retrieval_service(settings, postgres, qdrant):
    from memoryweave.processing.embedding import make_embedding_provider
    from memoryweave.processing.reranker import CrossEncoderReranker
    from memoryweave.processing.sparse import BM25SparseEncoder
    from memoryweave.services.retrieval import RetrievalService

    embedder = make_embedding_provider(settings.embedding)
    encoder = BM25SparseEncoder()
    reranker = CrossEncoderReranker(settings.reranker)
    await reranker.load()

    return RetrievalService(
        settings=settings.retrieval,
        postgres=postgres,
        qdrant=qdrant,
        embedder=embedder,
        sparse_encoder=encoder,
        reranker=reranker,
    )


@pytest.fixture
def test_user():
    """A unique test user ID that is cleaned up after each test."""
    import uuid
    return f"test_user_{uuid.uuid4().hex[:8]}"
