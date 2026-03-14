"""
Ingestion service.

Pipeline: log → entropy filter → queue → [extract → tag → contradict → embed → store]
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID, uuid4

from memoryweave.config import IngestionSettings
from memoryweave.llm.pipeline import PipelineLLMProvider
from memoryweave.models import (
    EpisodicEntry,
    IngestionJob,
    IngestTurnRequest,
    MemoryRecord,
)
from memoryweave.processing.embedding import EmbeddingProvider
from memoryweave.processing.prompts import (
    contradiction_user,
    extraction_system,
    EXTRACTION_USER,
    CONTRADICTION_SYSTEM,
    format_tag_tree_for_prompt,
    TAG_SYSTEM,
    tag_user,
)
from memoryweave.processing.sparse import BM25SparseEncoder, entropy_score
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore
from memoryweave.storage.tag_cache import TagCache

logger = logging.getLogger(__name__)


class IngestionService:
    def __init__(
        self,
        settings: IngestionSettings,
        postgres: PostgresStore,
        qdrant: QdrantStore,
        llm: PipelineLLMProvider,
        embedder: EmbeddingProvider,
        sparse_encoder: BM25SparseEncoder,
        tag_cache: TagCache,
    ):
        self.settings = settings
        self.postgres = postgres
        self.qdrant = qdrant
        self.llm = llm
        self.embedder = embedder
        self.sparse_encoder = sparse_encoder
        self.tag_cache = tag_cache

    async def enqueue_turn(self, request: IngestTurnRequest) -> IngestionJob:
        """
        Stage 1: Log the turn synchronously. Enqueue for async processing.
        Returns immediately with a job ID.
        """
        timestamp = request.timestamp or datetime.now(timezone.utc)
        score = entropy_score(request.content)
        worth_processing = score >= self.settings.entropy_threshold

        entry = EpisodicEntry(
            user_id=request.user_id,
            session_id=request.session_id,
            turn_index=request.turn_index,
            role=request.role,
            content=request.content,
            timestamp=timestamp,
            entropy_score=score,
            importance_flag=worth_processing,
            processed=False,
        )
        await self.postgres.log_episodic_turn(entry)

        job = IngestionJob(
            user_id=request.user_id,
            session_id=request.session_id,
            payload={
                "episodic_entry_id": str(entry.id),
                "user_id": request.user_id,
                "session_id": request.session_id,
                "turn_index": request.turn_index,
                "role": request.role,
                "content": request.content,
                "timestamp": timestamp.isoformat(),
                "worth_processing": worth_processing,
            },
            turns_submitted=1,
            priority=2,
        )

        if worth_processing:
            await self.postgres.enqueue_job(job)
            logger.debug(
                "Turn enqueued [user_id=%s session_id=%s turn_index=%s entropy=%.2f]",
                request.user_id, request.session_id, request.turn_index, score,
            )
        else:
            # Mark job as done immediately — below entropy threshold
            job.status = "done"
            job.completed_at = datetime.now(timezone.utc)
            await self.postgres.enqueue_job(job)
            await self.postgres.complete_job(job.id, 0)
            logger.debug(
                "Turn skipped (low entropy) [entropy=%.2f threshold=%.2f]",
                score, self.settings.entropy_threshold,
            )

        return job

    async def process_job(self, job: IngestionJob) -> int:
        """
        Process a queued ingestion job.
        Returns the number of facts extracted and stored.
        Called by the background worker.
        """
        payload = job.payload
        user_id = payload["user_id"]
        session_id = payload.get("session_id")
        turn_index = payload.get("turn_index")

        # Dedup check
        async with self.postgres.advisory_lock(
            f"{user_id}:{session_id}:{turn_index}"
        ) as acquired:
            if not acquired:
                logger.debug("Dedup lock not acquired, skipping [job_id=%s]", job.id)
                return 0

            if session_id is None or turn_index is None:
                logger.warning("Job payload missing session_id or turn_index [job_id=%s]", job.id)
                return 0

            already_done = await self.postgres.is_turn_processed(
                user_id, session_id, turn_index
            )
            if already_done:
                return 0

            facts_stored = await self._run_pipeline(job)
            await self.postgres.mark_turn_processed(user_id, session_id, turn_index)
            return facts_stored

    async def _run_pipeline(self, job: IngestionJob) -> int:
        payload = job.payload
        user_id = payload["user_id"]
        content = payload["content"]
        role = payload["role"]
        timestamp = datetime.fromisoformat(payload["timestamp"])
        episodic_log_id = UUID(payload["episodic_entry_id"])

        # ── Stage 2: Extract facts ──────────────────────────────
        try:
            extracted = await self.llm.complete_json(
                system=extraction_system(timestamp),
                user=EXTRACTION_USER.format(role=role, content=content),
                max_tokens=1500,
            )
        except Exception as e:
            logger.warning("Extraction failed, storing as episodic [error=%s]", e)
            # Fall back: store raw turn as episodic memory
            await self._store_memory(
                user_id=user_id,
                content=content,
                memory_type="episodic",
                importance=0.3,
                t_valid_start=timestamp,
                episodic_log_id=episodic_log_id,
                session_id=job.session_id,
            )
            return 1

        if not isinstance(extracted, list):
            extracted = []

        extracted = extracted[: self.settings.max_facts_per_turn]
        facts_stored = 0

        for fact in extracted:
            if not isinstance(fact, dict) or "statement" not in fact:
                continue
            try:
                stored = await self._process_fact(
                    user_id=user_id,
                    fact=fact,
                    timestamp=timestamp,
                    episodic_log_id=episodic_log_id,
                    session_id=job.session_id,
                    source_text=content,
                )
                if stored:
                    facts_stored += 1
            except Exception as e:
                logger.warning("Fact processing failed [error=%s fact=%s]", e, str(fact)[:100])

        # If nothing was extractable, store raw as episodic
        if not facts_stored and not extracted:
            await self._store_memory(
                user_id=user_id,
                content=content,
                memory_type="episodic",
                importance=0.3,
                t_valid_start=timestamp,
                episodic_log_id=episodic_log_id,
                session_id=job.session_id,
            )
            facts_stored = 1

        return facts_stored

    async def _process_fact(
        self,
        user_id: str,
        fact: dict,
        timestamp: datetime,
        episodic_log_id: UUID,
        session_id: Optional[str],
        source_text: str,
    ) -> bool:
        statement = fact["statement"]
        importance = min(1.0, fact.get("importance", 5) / 10.0)
        contradicts_hint = fact.get("contradicts_hint")
        memory_type = "semantic"

        try:
            t_valid_start = datetime.fromisoformat(fact["t_valid_start"]) if fact.get("t_valid_start") else timestamp
        except (ValueError, TypeError):
            t_valid_start = timestamp

        # ── Stage 3: Contradiction detection ───────────────────
        contradicted_ids: list[UUID] = []
        if contradicts_hint:
            contradicted_ids = await self._check_contradictions(
                user_id=user_id,
                new_statement=statement,
                t_valid_start=t_valid_start,
            )

        # ── Stage 4: Tag assignment ─────────────────────────────
        tags, tag_confidence = await self._assign_tags(
            user_id=user_id,
            content=statement,
            memory_type=memory_type,
        )

        # ── Stage 5: Store ──────────────────────────────────────
        await self._store_memory(
            user_id=user_id,
            content=statement,
            memory_type=memory_type,
            importance=importance,
            t_valid_start=t_valid_start,
            episodic_log_id=episodic_log_id,
            session_id=session_id,
            source_text=source_text,
            tags=tags,
            tag_confidence=tag_confidence,
            contradicts=contradicted_ids,
            contradiction_checked=bool(contradicts_hint),
        )
        return True

    async def _check_contradictions(
        self,
        user_id: str,
        new_statement: str,
        t_valid_start: datetime,
    ) -> list[UUID]:
        """
        Retrieve similar existing memories and ask LLM if any are contradicted.
        Returns list of memory IDs that are superseded by the new statement.
        """
        try:
            dense = await self.embedder.embed_one(new_statement)
            sparse = self.sparse_encoder.encode(new_statement)
            candidates = await self.qdrant.search(
                user_id=user_id,
                dense_vector=dense,
                sparse_vector=sparse,
                top_k=5,
            )
            if not candidates:
                return []

            existing = [
                {
                    "id": mem_id,
                    "content": payload["content"],
                    "t_valid_start": payload.get("t_valid_start", ""),
                    "t_valid_end": payload.get("t_valid_end", ""),
                }
                for mem_id, score, payload in candidates
            ]

            result = await self.llm.complete_json(
                system=CONTRADICTION_SYSTEM,
                user=contradiction_user(new_statement, existing),
                max_tokens=500,
            )
            contradiction_list = result.get("contradictions", []) if isinstance(result, dict) else []
            contradicted_ids = []

            for item in contradiction_list:
                old_id = UUID(item["memory_id"])
                if self.settings.contradiction_strategy == "invalidate_old":
                    await self.postgres.invalidate_memory(old_id)
                    logger.info(
                        "Memory invalidated (contradiction) [invalidated=%s reason=%s]",
                        old_id, item.get("reason", ""),
                    )
                contradicted_ids.append(old_id)

            return contradicted_ids

        except Exception as e:
            logger.warning("Contradiction check failed [error=%s]", e)
            return []

    async def _assign_tags(
        self,
        user_id: str,
        content: str,
        memory_type: str,
    ) -> tuple[list[str], dict[str, float]]:
        """Ask LLM to assign tags from the current tag tree."""
        try:
            nodes = await self.tag_cache.get_nodes_dict()
            tag_tree_text = format_tag_tree_for_prompt(nodes)

            result = await self.llm.complete_json(
                system=TAG_SYSTEM,
                user=tag_user(tag_tree_text, memory_type, content),
                max_tokens=600,
            )
            if not isinstance(result, dict):
                return [], {}

            tags = result.get("tags", [])
            confidence = result.get("confidence", {})
            new_tags = result.get("new_tags", [])

            # Create any new tags the LLM proposed
            for new_tag in new_tags:
                if not isinstance(new_tag, dict) or "path" not in new_tag:
                    continue
                path = new_tag["path"]
                # Validate depth and parent exists
                parts = path.split(".")
                if len(parts) > 5:
                    continue
                parent = ".".join(parts[:-1]) if len(parts) > 1 else None
                if parent and parent not in nodes:
                    logger.debug("Skipping new tag — parent not found [path=%s]", path)
                    continue
                await self.postgres.create_tag(path, new_tag.get("description", ""), parent)
                self.tag_cache.invalidate()
                logger.info("New tag created by pipeline [path=%s]", path)

            return tags, {t: confidence.get(t, 0.8) for t in tags}

        except Exception as e:
            logger.warning("Tag assignment failed [error=%s]", e)
            return [], {}

    async def _store_memory(
        self,
        user_id: str,
        content: str,
        memory_type: Literal["episodic", "semantic", "reflection"],
        importance: float,
        t_valid_start: datetime,
        episodic_log_id: Optional[UUID] = None,
        session_id: Optional[str] = None,
        source_text: Optional[str] = None,
        tags: Optional[list[str]] = None,
        tag_confidence: Optional[dict] = None,
        contradicts: Optional[list[UUID]] = None,
        contradiction_checked: bool = False,
    ) -> MemoryRecord:
        keywords = self.sparse_encoder.extract_keywords(content)

        memory = MemoryRecord(
            user_id=user_id,
            session_id=session_id,
            episodic_log_id=episodic_log_id,
            memory_type=memory_type,
            content=content,
            keywords=keywords,
            tags=tags or [],
            tag_confidence=tag_confidence or {},
            t_valid_start=t_valid_start,
            importance=importance,
            source_text=source_text,
            contradicts=contradicts or [],
            contradiction_checked=contradiction_checked,
            qdrant_synced=False,
        )

        # Write to Postgres first (ground truth)
        await self.postgres.upsert_memory(memory)

        # Then try Qdrant — failure is non-fatal (resync task handles recovery)
        try:
            dense = await self.embedder.embed_one(content)
            sparse = self.sparse_encoder.encode(content)
            await self.qdrant.upsert_memory(memory, dense, sparse)
            memory.qdrant_synced = True
            await self.postgres.mark_qdrant_synced(memory.id)
        except Exception as e:
            logger.warning("Qdrant upsert failed, will resync [error=%s]", e)

        return memory
