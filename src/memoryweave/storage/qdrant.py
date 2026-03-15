"""
Qdrant storage layer.

Handles collection setup, upsert, and hybrid search (dense + sparse + RRF).
One collection per user: mw_memories_{user_id}
"""
from __future__ import annotations

import logging
from typing import Any, Optional
from uuid import UUID

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Condition,
    DatetimeRange,
    Distance,
    FieldCondition,
    Filter,
    FusionQuery,
    HnswConfigDiff,
    MatchAny,
    MatchValue,
    OptimizersConfigDiff,
    PayloadSchemaType,
    PointStruct,
    Prefetch,
    Range,
    ScalarQuantization,
    ScalarQuantizationConfig,
    ScalarType,
    SparseIndexParams,
    SparseVector,
    SparseVectorParams,
    VectorParams,
    Fusion,
)

from memoryweave.config import QdrantSettings
from memoryweave.models import MemoryRecord

logger = logging.getLogger(__name__)


class QdrantStore:
    def __init__(self, settings: QdrantSettings, embedding_dimension: int):
        self.settings = settings
        self.embedding_dimension = embedding_dimension
        self._client: Optional[AsyncQdrantClient] = None
        self._known_collections: set[str] = set()

    @property
    def _c(self) -> AsyncQdrantClient:
        if self._client is None:
            raise RuntimeError("QdrantStore not connected")
        return self._client

    async def connect(self) -> None:
        self._client = AsyncQdrantClient(
            location=self.settings.url,
            api_key=self.settings.api_key or None,
        )
        logger.info("Qdrant client connected [url=%s]", self.settings.url)

    async def close(self) -> None:
        if self._client:
            await self._c.close()

    def _collection(self, user_id: str) -> str:
        return f"{self.settings.collection_prefix}memories_{user_id}"

    async def health_check(self) -> bool:
        try:
            await self._c.get_collections()
            return True
        except Exception:
            return False

    async def ensure_collection(self, user_id: str) -> None:
        name = self._collection(user_id)
        if name in self._known_collections:
            return

        try:
            await self._c.get_collection(name)
            self._known_collections.add(name)
            return
        except Exception:
            pass  # Doesn't exist yet

        logger.info("Creating Qdrant collection [collection=%s]", name)
        await self._c.create_collection(
            collection_name=name,
            vectors_config={
                "dense": VectorParams(
                    size=self.embedding_dimension,
                    distance=Distance.COSINE,
                    on_disk=True,
                    hnsw_config=HnswConfigDiff(
                        m=16,
                        ef_construct=100,
                        full_scan_threshold=10_000,
                    ),
                ),
            },
            sparse_vectors_config={
                "sparse": SparseVectorParams(
                    index=SparseIndexParams(on_disk=False)
                ),
            },
            quantization_config=ScalarQuantization(
                scalar=ScalarQuantizationConfig(
                    type=ScalarType.INT8,
                    quantile=0.99,
                    always_ram=True,
                )
            ),
            optimizers_config=OptimizersConfigDiff(
                indexing_threshold=5_000,
            ),
        )

        # Payload indexes for filtered search
        for field, schema in [
            ("tags",          PayloadSchemaType.KEYWORD),
            ("memory_type",   PayloadSchemaType.KEYWORD),
            ("is_valid",      PayloadSchemaType.BOOL),
            ("user_id",       PayloadSchemaType.KEYWORD),
            ("t_valid_start", PayloadSchemaType.DATETIME),
            ("t_valid_end",   PayloadSchemaType.DATETIME),
            ("importance",    PayloadSchemaType.FLOAT),
            ("pinned",        PayloadSchemaType.BOOL),
        ]:
            await self._c.create_payload_index(
                collection_name=name,
                field_name=field,
                field_schema=schema,
            )

        self._known_collections.add(name)
        logger.info("Qdrant collection created [collection=%s]", name)

    async def upsert_memory(
        self,
        memory: MemoryRecord,
        dense_vector: list[float],
        sparse_vector: SparseVector,
    ) -> None:
        await self.ensure_collection(memory.user_id)
        name = self._collection(memory.user_id)

        await self._c.upsert(
            collection_name=name,
            points=[
                PointStruct(
                    id=str(memory.qdrant_id),
                    vector={
                        "dense": dense_vector,
                        "sparse": sparse_vector,
                    },
                    payload={
                        "memory_id": str(memory.id),
                        "user_id": memory.user_id,
                        "memory_type": memory.memory_type,
                        "content": memory.content,
                        "summary": memory.summary,
                        "tags": memory.tags,
                        "keywords": memory.keywords,
                        "is_valid": memory.is_valid,
                        "pinned": memory.pinned,
                        "importance": memory.importance,
                        "t_valid_start": memory.t_valid_start.isoformat() if memory.t_valid_start else None,
                        "t_valid_end": memory.t_valid_end.isoformat() if memory.t_valid_end else None,
                        "last_accessed": memory.last_accessed.isoformat(),
                    },
                )
            ],
        )

    async def delete_memory(self, user_id: str, qdrant_id: UUID) -> None:
        name = self._collection(user_id)
        await self._c.delete(
            collection_name=name,
            points_selector=[str(qdrant_id)],
        )

    async def delete_collection(self, user_id: str) -> None:
        name = self._collection(user_id)
        try:
            await self._c.delete_collection(name)
            self._known_collections.discard(name)
        except Exception:
            pass

    async def search(
        self,
        user_id: str,
        dense_vector: list[float],
        sparse_vector: SparseVector,
        top_k: int = 20,
        tags: Optional[list[str]] = None,
        memory_types: Optional[list[str]] = None,
        include_invalid: bool = False,
        valid_at: Optional[str] = None,  # ISO datetime string
        min_importance: Optional[float] = None,
    ) -> list[tuple[str, float, dict[str, Any]]]:
        """
        Hybrid search using Qdrant server-side RRF fusion.
        Returns list of (memory_id, score, payload).
        """
        await self.ensure_collection(user_id)
        name = self._collection(user_id)

        must_conditions = [
            FieldCondition(key="user_id", match=MatchValue(value=user_id))
        ]

        if not include_invalid:
            must_conditions.append(
                FieldCondition(key="is_valid", match=MatchValue(value=True))
            )

        if tags:
            must_conditions.append(
                FieldCondition(key="tags", match=MatchAny(any=tags))
            )

        if memory_types:
            must_conditions.append(
                FieldCondition(key="memory_type", match=MatchAny(any=memory_types))
            )

        if min_importance is not None:
            must_conditions.append(
                FieldCondition(key="importance", range=Range(gte=min_importance))
            )

        if valid_at:
            from datetime import datetime as dt
            must_conditions.append(
                FieldCondition(key="t_valid_start", range=DatetimeRange(lte=dt.fromisoformat(valid_at)))
            )
            # Either no end date, or end date is after valid_at
            # (Qdrant doesn't support OR easily, so we rely on is_valid for now)

        conditions: list[Condition] = list(must_conditions)
        qdrant_filter = Filter(must=conditions) if conditions else None

        results = await self._c.query_points(
            collection_name=name,
            prefetch=[
                Prefetch(
                    query=dense_vector,
                    using="dense",
                    filter=qdrant_filter,
                    limit=top_k,
                ),
                Prefetch(
                    query=sparse_vector,
                    using="sparse",
                    filter=qdrant_filter,
                    limit=top_k,
                ),
            ],
            query=FusionQuery(fusion=Fusion.RRF),
            limit=top_k,
            with_payload=True,
        )

        out: list[tuple[str, float, dict[str, Any]]] = []
        for r in results.points:
            if r.payload is not None:
                payload: dict[str, Any] = dict(r.payload)
                out.append((str(payload["memory_id"]), r.score, payload))
        return out
