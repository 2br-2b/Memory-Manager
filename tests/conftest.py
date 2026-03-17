"""
Shared pytest fixtures.

Unit tests: no external services.
Integration tests: require running Postgres + Qdrant (docker compose up).
Mark integration tests with @pytest.mark.integration.
Run with: INTEGRATION_TESTS=1 pytest tests/integration/
"""
from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING, AsyncGenerator

import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from memoryweave.config import Settings
    from memoryweave.processing.sparse import BM25SparseEncoder
    from memoryweave.services.ingestion import IngestionService
    from memoryweave.services.retrieval import RetrievalService
    from memoryweave.storage.postgres import PostgresStore
    from memoryweave.storage.qdrant import QdrantStore
    from memoryweave.storage.tag_cache import TagCache
    from tests.fixtures.stub_llm import StubLLMProvider


# ─────────────────────────────────────────────────────────────
# Markers
# ─────────────────────────────────────────────────────────────

def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "integration: marks tests requiring live Postgres + Qdrant"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not os.environ.get("INTEGRATION_TESTS"):
        skip = pytest.mark.skip(reason="Set INTEGRATION_TESTS=1 to run")
        for item in items:
            if "integration" in item.keywords:
                item.add_marker(skip)


# ─────────────────────────────────────────────────────────────
# Unit test fixtures (no external services)
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def stub_llm() -> StubLLMProvider:
    from tests.fixtures.stub_llm import StubLLMProvider
    return StubLLMProvider()


@pytest.fixture
def bm25_encoder() -> BM25SparseEncoder:
    from memoryweave.processing.sparse import BM25SparseEncoder
    return BM25SparseEncoder()


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> None:
    """Reset the get_settings() singleton before each test so that env-var
    mutations in one test cannot leak into another via the cached instance."""
    import memoryweave.config as _cfg
    _cfg._settings = None


@pytest.fixture
def settings() -> Settings:
    from memoryweave.config import Settings
    return Settings()


# ─────────────────────────────────────────────────────────────
# Integration test fixtures
# ─────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def postgres(settings: Settings) -> AsyncGenerator[PostgresStore, None]:
    from memoryweave.storage.postgres import PostgresStore
    store = PostgresStore(settings.storage.postgres)
    await store.connect()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def qdrant(settings: Settings) -> AsyncGenerator[QdrantStore, None]:
    from memoryweave.processing.embedding import make_embedding_provider
    from memoryweave.storage.qdrant import QdrantStore
    embedder = make_embedding_provider(settings.embedding)
    store = QdrantStore(settings.storage.qdrant, embedder.dimension)
    await store.connect()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def tag_cache(postgres: PostgresStore) -> TagCache:
    from memoryweave.storage.tag_cache import TagCache
    cache = TagCache(ttl_seconds=5)
    cache.set_loader(postgres.load_full_tag_tree)
    return cache


@pytest_asyncio.fixture
async def ingestion_service(
    settings: Settings,
    postgres: PostgresStore,
    qdrant: QdrantStore,
    stub_llm: StubLLMProvider,
    tag_cache: TagCache,
) -> IngestionService:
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
async def retrieval_service(
    settings: Settings,
    postgres: PostgresStore,
    qdrant: QdrantStore,
) -> RetrievalService:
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
def test_user() -> str:
    """A unique test user ID. Call ensure_test_user() in integration tests to create it in DB."""
    return f"test_user_{uuid.uuid4().hex[:8]}"


async def ensure_test_user(postgres: PostgresStore, user_id: str) -> None:
    """
    Create the test user in the DB via upsert. Call this in integration test
    setup before any ingest/retrieve operations.
    """
    await postgres.upsert_user(user_id)
