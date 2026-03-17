"""
Retrieval service.

Pipeline: embed query → hybrid search (Qdrant RRF) → temporal decay
          → cross-encoder rerank → MMR diversity → format context
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from memoryweave.config import RetrievalSettings
from memoryweave.models import (
    MemoryRecordWithScore,
    RetrieveFilters,
    RetrieveResponse,
)
from memoryweave.processing.embedding import EmbeddingProvider
from memoryweave.processing.reranker import CrossEncoderReranker, apply_mmr
from memoryweave.processing.sparse import BM25SparseEncoder
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore

logger = logging.getLogger(__name__)


class RetrievalService:
    def __init__(
        self,
        settings: RetrievalSettings,
        postgres: PostgresStore,
        qdrant: QdrantStore,
        embedder: EmbeddingProvider,
        sparse_encoder: BM25SparseEncoder,
        reranker: CrossEncoderReranker,
    ):
        self.settings = settings
        self.postgres = postgres
        self.qdrant = qdrant
        self.embedder = embedder
        self.sparse_encoder = sparse_encoder
        self.reranker = reranker

    async def retrieve(
        self,
        user_id: str,
        query: str,
        top_k: Optional[int] = None,
        filters: Optional[RetrieveFilters] = None,
        include_invalid: bool = False,
        rerank: bool = True,
        use_mmr: bool = True,
    ) -> RetrieveResponse:
        t_start = time.monotonic()
        top_k = top_k or self.settings.default_top_k
        recall_n = self.settings.recall_candidates

        # ── Stage 1: Embed query ────────────────────────────────
        dense = await self.embedder.embed_one(query)
        sparse = self.sparse_encoder.encode(query)

        # ── Stage 2: Hybrid search (Qdrant server-side RRF) ─────
        filter_tags: list[str] | None = None
        filter_memory_types: list[str] | None = None
        filter_valid_at: str | None = None
        filter_min_importance: float | None = None
        if filters:
            if filters.tags:
                # Expand each tag to include all descendants via the closure table
                expanded: set[str] = set()
                for tag in filters.tags:
                    paths = await self.postgres.get_tag_subtree_paths(tag)
                    expanded.update(paths if paths else [tag])
                filter_tags = list(expanded)
            if filters.memory_types:
                filter_memory_types = filters.memory_types
            if filters.valid_at:
                filter_valid_at = filters.valid_at.isoformat()
            if filters.min_importance is not None:
                filter_min_importance = filters.min_importance

        raw_results = await self.qdrant.search(
            user_id=user_id,
            dense_vector=dense,
            sparse_vector=sparse,
            top_k=recall_n,
            include_invalid=include_invalid,
            tags=filter_tags,
            memory_types=filter_memory_types,
            valid_at=filter_valid_at,
            min_importance=filter_min_importance,
        )
        dense_sparse_count = len(raw_results)

        if not raw_results:
            return RetrieveResponse(
                memories=[],
                context_block="No relevant memories found.",
                retrieval_meta={
                    "dense_sparse_candidates": 0,
                    "after_decay": 0,
                    "after_rerank": 0,
                    "final": 0,
                    "latency_ms": int((time.monotonic() - t_start) * 1000),
                },
            )

        # ── Stage 3: Fetch full records from Postgres ───────────
        # Qdrant payload has what we need for scoring, but Postgres
        # has the authoritative record for return
        scored: list[MemoryRecordWithScore] = []

        for mem_id, qdrant_score, _payload in raw_results:
            memory = await self.postgres.get_memory(UUID(mem_id))
            if memory is None:
                continue
            scored.append(MemoryRecordWithScore(
                memory=memory,
                score=qdrant_score,
                score_breakdown={"qdrant_rrf": qdrant_score},
            ))

        # ── Stage 4: Temporal decay + pinned boost ───────────────
        now = datetime.now(timezone.utc)
        for item in scored:
            m = item.memory
            if m.pinned:
                # Pinned memories always get max score
                item.score = 1.0
                item.score_breakdown["pinned_boost"] = 1.0
                continue

            hours_since = max(0, (now - m.last_accessed).total_seconds() / 3600)
            recency = self.settings.temporal_decay_factor ** hours_since
            adjusted = (
                0.6 * item.score
                + 0.25 * recency
                + 0.15 * m.importance
            )
            item.score = adjusted
            item.score_breakdown.update({
                "recency": recency,
                "importance_contrib": 0.15 * m.importance,
            })

        # Sort by adjusted score before reranking
        scored.sort(key=lambda x: x.score, reverse=True)

        # ── Stage 5: Cross-encoder reranking ────────────────────
        if rerank and self.settings.rerank_by_default:
            scored = await self.reranker.rerank(query, scored)

        # ── Stage 6: MMR diversity ──────────────────────────────
        if use_mmr and self.settings.mmr_enabled:
            scored = apply_mmr(scored, top_k, self.settings.mmr_lambda)
        else:
            scored = scored[:top_k]

        # Update access timestamps in background
        for item in scored:
            await self.postgres.increment_access(item.memory.id)

        # ── Stage 7: Format context block ───────────────────────
        context_block = _format_context_block(query, scored)

        return RetrieveResponse(
            memories=scored,
            context_block=context_block,
            retrieval_meta={
                "dense_sparse_candidates": dense_sparse_count,
                "after_decay": len(scored),
                "after_rerank": len(scored),
                "final": len(scored),
                "latency_ms": int((time.monotonic() - t_start) * 1000),
            },
        )

    async def get_similar(
        self,
        user_id: str,
        memory_id: UUID,
        top_k: int = 5,
    ) -> list[MemoryRecordWithScore]:
        """Find memories semantically similar to a given memory."""
        memory = await self.postgres.get_memory(memory_id)
        if not memory:
            return []
        return (await self.retrieve(user_id, memory.content, top_k=top_k + 1)).memories


def _format_context_block(query: str, memories: list[MemoryRecordWithScore]) -> str:
    """
    Format retrieved memories into a context block ready for injection
    into an agent system prompt.
    """
    if not memories:
        return ""

    lines = ["## Relevant memories\n"]
    for i, item in enumerate(memories, 1):
        m = item.memory
        tag_str = ", ".join(m.tags[:3]) if m.tags else "untagged"
        valid_str = ""
        if m.t_valid_end:
            valid_str = f" [valid until {m.t_valid_end.strftime('%Y-%m-%d')}]"
        pinned_str = " [pinned]" if m.pinned else ""
        lines.append(
            f"{i}. [{tag_str}]{pinned_str}{valid_str}\n   {m.content}"
        )

    return "\n".join(lines)
