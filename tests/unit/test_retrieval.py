"""
Unit tests for RetrievalService.

Focused on subtag auto-expansion — no external services required.
"""
from __future__ import annotations

import pytest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from memoryweave.models import (
    MemoryRecord,
    MemoryRecordWithScore,
    MemoryScope,
    MemoryType,
    RetrieveFilters,
    RetrieveResponse,
)
from memoryweave.services.retrieval import RetrievalService


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _make_memory(content: str = "Test memory") -> MemoryRecord:
    return MemoryRecord(
        id=uuid4(),
        user_id="u",
        memory_type=MemoryType.SEMANTIC,
        content=content,
        t_valid_start=datetime.now(timezone.utc),
        scope=MemoryScope.GLOBAL,
        qdrant_id=uuid4(),
        importance=0.7,
    )


def _make_service(
    *,
    subtree_map: dict[str, list[str]] | None = None,
    qdrant_results: list[Any] | None = None,
    memories: list[MemoryRecord] | None = None,
) -> tuple[RetrievalService, MagicMock, MagicMock]:
    """Build a RetrievalService with mocked dependencies.

    Returns (service, postgres_mock, qdrant_mock).
    """
    subtree_map = subtree_map or {}
    qdrant_results = qdrant_results or []
    memories = memories or []

    settings = MagicMock()
    settings.default_top_k = 10
    settings.recall_candidates = 20
    settings.temporal_decay_factor = 0.99
    settings.rerank_by_default = False
    settings.mmr_enabled = False

    postgres = MagicMock()

    async def _subtree(path: str) -> list[str]:
        return subtree_map.get(path, [path])

    postgres.get_tag_subtree_paths = AsyncMock(side_effect=_subtree)

    mem_by_id: dict[str, MemoryRecord] = {str(m.id): m for m in memories}

    async def _get_memory(uid: Any) -> MemoryRecord | None:
        return mem_by_id.get(str(uid))

    postgres.get_memory = AsyncMock(side_effect=_get_memory)
    postgres.increment_access = AsyncMock()

    qdrant = MagicMock()
    qdrant.search = AsyncMock(return_value=qdrant_results)

    embedder = MagicMock()
    embedder.embed_one = AsyncMock(return_value=[0.1] * 128)

    sparse_encoder = MagicMock()
    sparse_encoder.encode = MagicMock(return_value=MagicMock())

    reranker = MagicMock()
    reranker.rerank = AsyncMock(side_effect=lambda _q, items: items)

    svc = RetrievalService(
        settings=settings,
        postgres=postgres,
        qdrant=qdrant,
        embedder=embedder,
        sparse_encoder=sparse_encoder,
        reranker=reranker,
    )
    return svc, postgres, qdrant


# ─────────────────────────────────────────────────────────────
# Subtag auto-expansion
# ─────────────────────────────────────────────────────────────

class TestSubtagExpansion:
    @pytest.mark.asyncio
    async def test_no_filter_passes_no_tags_to_qdrant(self):
        svc, postgres, qdrant = _make_service()
        await svc.retrieve("u", "test query")
        call_kwargs = qdrant.search.call_args[1]
        assert call_kwargs.get("tags") is None
        postgres.get_tag_subtree_paths.assert_not_called()

    @pytest.mark.asyncio
    async def test_single_leaf_tag_passed_through(self):
        """A leaf tag with no descendants still gets passed to Qdrant."""
        svc, postgres, qdrant = _make_service(
            subtree_map={"user.preferences": ["user.preferences"]},
        )
        await svc.retrieve(
            "u", "test", filters=RetrieveFilters(tags=["user.preferences"])
        )
        call_kwargs = qdrant.search.call_args[1]
        assert call_kwargs["tags"] == ["user.preferences"]

    @pytest.mark.asyncio
    async def test_parent_tag_expands_to_descendants(self):
        """Filtering by 'user' should expand to include user.preferences, user.goals, etc."""
        svc, postgres, qdrant = _make_service(
            subtree_map={
                "user": ["user", "user.preferences", "user.preferences.food", "user.goals"],
            },
        )
        await svc.retrieve("u", "test", filters=RetrieveFilters(tags=["user"]))
        call_kwargs = qdrant.search.call_args[1]
        assert set(call_kwargs["tags"]) == {
            "user",
            "user.preferences",
            "user.preferences.food",
            "user.goals",
        }

    @pytest.mark.asyncio
    async def test_multiple_tags_all_expanded(self):
        """Multiple filter tags are each expanded and unioned."""
        svc, postgres, qdrant = _make_service(
            subtree_map={
                "user.preferences": ["user.preferences", "user.preferences.food"],
                "projects": ["projects", "projects.work"],
            },
        )
        await svc.retrieve(
            "u",
            "test",
            filters=RetrieveFilters(tags=["user.preferences", "projects"]),
        )
        call_kwargs = qdrant.search.call_args[1]
        assert set(call_kwargs["tags"]) == {
            "user.preferences",
            "user.preferences.food",
            "projects",
            "projects.work",
        }

    @pytest.mark.asyncio
    async def test_duplicate_paths_deduplicated(self):
        """Overlapping subtrees (e.g. filtering 'user' and 'user.preferences') don't produce dupes."""
        svc, postgres, qdrant = _make_service(
            subtree_map={
                "user": ["user", "user.preferences"],
                "user.preferences": ["user.preferences"],
            },
        )
        await svc.retrieve(
            "u",
            "test",
            filters=RetrieveFilters(tags=["user", "user.preferences"]),
        )
        call_kwargs = qdrant.search.call_args[1]
        # list → set → list: no duplicates
        assert len(call_kwargs["tags"]) == len(set(call_kwargs["tags"]))

    @pytest.mark.asyncio
    async def test_unknown_tag_falls_back_to_itself(self):
        """If get_tag_subtree_paths returns empty for an unknown tag, use the tag itself."""
        svc, postgres, qdrant = _make_service(
            subtree_map={"unknown.tag": []},
        )
        await svc.retrieve(
            "u", "test", filters=RetrieveFilters(tags=["unknown.tag"])
        )
        call_kwargs = qdrant.search.call_args[1]
        assert "unknown.tag" in call_kwargs["tags"]

    @pytest.mark.asyncio
    async def test_expansion_calls_postgres_per_tag(self):
        """postgres.get_tag_subtree_paths is called once per input tag."""
        svc, postgres, qdrant = _make_service(
            subtree_map={
                "user": ["user"],
                "projects": ["projects"],
            },
        )
        await svc.retrieve(
            "u", "test", filters=RetrieveFilters(tags=["user", "projects"])
        )
        assert postgres.get_tag_subtree_paths.call_count == 2
