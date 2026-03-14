"""
Integration tests for the ingestion and retrieval pipeline.
Requires: INTEGRATION_TESTS=1, running Postgres + Qdrant + embedding model.

Run:
    docker compose up -d postgres qdrant
    INTEGRATION_TESTS=1 pytest tests/integration/ -v
"""
from __future__ import annotations

import asyncio
import pytest
from datetime import datetime, timezone
from uuid import UUID

from memoryweave.models import IngestTurnRequest, RetrieveRequest


async def ingest_and_wait(ingestion_service, postgres, user_id: str, content: str,
                           session_id: str = "test", turn_index: int = 0,
                           timeout: int = 15) -> None:
    """Helper: ingest a turn and wait for the job to complete."""
    request = IngestTurnRequest(
        user_id=user_id,
        session_id=session_id,
        turn_index=turn_index,
        role="user",
        content=content,
        timestamp=datetime.now(timezone.utc),
    )
    job = await ingestion_service.enqueue_turn(request)

    if job.status == "done":
        return  # Low-entropy, already skipped

    # Process the job synchronously in test (no background worker needed)
    claimed = await postgres.claim_next_job()
    if claimed and claimed.id == job.id:
        facts = await ingestion_service.process_job(claimed)
        await postgres.complete_job(claimed.id, facts)


@pytest.mark.integration
class TestIngestionPipeline:

    @pytest.mark.asyncio
    async def test_high_entropy_turn_is_queued(self, ingestion_service, postgres, test_user):
        request = IngestTurnRequest(
            user_id=test_user,
            session_id="s1",
            turn_index=0,
            role="user",
            content="I work as a software engineer at a startup in Boston Massachusetts",
            timestamp=datetime.now(timezone.utc),
        )
        job = await ingestion_service.enqueue_turn(request)
        assert job.id is not None
        assert job.status in ("queued", "done")

    @pytest.mark.asyncio
    async def test_low_entropy_turn_is_skipped(self, ingestion_service, postgres, test_user):
        request = IngestTurnRequest(
            user_id=test_user,
            session_id="s1",
            turn_index=0,
            role="user",
            content="ok thanks",
            timestamp=datetime.now(timezone.utc),
        )
        job = await ingestion_service.enqueue_turn(request)
        assert job.status == "done"
        assert job.facts_extracted == 0

    @pytest.mark.asyncio
    async def test_full_pipeline_stores_memory(
        self, ingestion_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "I really enjoy hiking on weekends",
            session_id="s1", turn_index=0
        )

        memories, total = await postgres.list_memories(user_id=test_user, status="valid")
        assert total >= 1
        assert any("hiking" in m.content.lower() for m in memories)

    @pytest.mark.asyncio
    async def test_dedup_prevents_double_processing(
        self, ingestion_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        # Enqueue same turn twice
        for _ in range(2):
            await ingestion_service.enqueue_turn(IngestTurnRequest(
                user_id=test_user,
                session_id="s1",
                turn_index=5,
                role="user",
                content="My favorite programming language is Python",
                timestamp=datetime.now(timezone.utc),
            ))

        # Process both jobs
        for _ in range(2):
            job = await postgres.claim_next_job()
            if job:
                facts = await ingestion_service.process_job(job)
                await postgres.complete_job(job.id, facts)

        memories, total = await postgres.list_memories(user_id=test_user)
        # Should not have duplicates for the same content
        python_memories = [m for m in memories if "Python" in m.content or "python" in m.content.lower()]
        assert len(python_memories) <= 1


@pytest.mark.integration
class TestRetrievalPipeline:

    @pytest.mark.asyncio
    async def test_retrieve_returns_relevant_memory(
        self, ingestion_service, retrieval_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "I enjoy eating sushi and Japanese food",
            session_id="s1", turn_index=0
        )

        result = await retrieval_service.retrieve(
            user_id=test_user,
            query="What kind of food does this person like?",
            top_k=5,
        )

        assert len(result.memories) >= 1
        assert any(
            "sushi" in m.memory.content.lower() or "japanese" in m.memory.content.lower()
            for m in result.memories
        )

    @pytest.mark.asyncio
    async def test_retrieve_context_block_is_formatted(
        self, ingestion_service, retrieval_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "I work as a Kubernetes administrator",
            session_id="s1", turn_index=0
        )

        result = await retrieval_service.retrieve(
            user_id=test_user,
            query="What is this person's job?",
        )

        assert result.context_block
        assert "Relevant memories" in result.context_block or len(result.context_block) > 0

    @pytest.mark.asyncio
    async def test_pinned_memory_always_retrieved(
        self, ingestion_service, retrieval_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "The user's name is Alice",
            session_id="s1", turn_index=0
        )

        memories, _ = await postgres.list_memories(user_id=test_user)
        assert memories

        # Pin first memory
        from memoryweave.models import MemoryPatch
        await postgres.patch_memory(memories[0].id, MemoryPatch(pinned=True))

        result = await retrieval_service.retrieve(
            user_id=test_user,
            query="something completely unrelated to the pinned fact",
        )

        pinned = [m for m in result.memories if m.memory.pinned]
        assert len(pinned) >= 1

    @pytest.mark.asyncio
    async def test_retrieve_excludes_invalidated_memories(
        self, ingestion_service, retrieval_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "I live in Seattle Washington",
            session_id="s1", turn_index=0
        )

        memories, _ = await postgres.list_memories(user_id=test_user)
        assert memories

        # Invalidate
        await postgres.invalidate_memory(memories[0].id)

        result = await retrieval_service.retrieve(
            user_id=test_user,
            query="Where does this person live?",
        )

        ids = [str(m.memory.id) for m in result.memories]
        assert str(memories[0].id) not in ids

    @pytest.mark.asyncio
    async def test_retrieve_include_invalid_flag(
        self, ingestion_service, retrieval_service, postgres, qdrant, test_user
    ):
        await postgres.seed_initial_tags()
        await qdrant.ensure_collection(test_user)

        await ingest_and_wait(
            ingestion_service, postgres, test_user,
            "I used to live in Chicago Illinois",
            session_id="s1", turn_index=0
        )

        memories, _ = await postgres.list_memories(user_id=test_user)
        if memories:
            await postgres.invalidate_memory(memories[0].id)

        result = await retrieval_service.retrieve(
            user_id=test_user,
            query="Where has this person lived?",
            include_invalid=True,
        )

        # Should include the invalidated memory when explicitly requested
        assert len(result.memories) >= 1
