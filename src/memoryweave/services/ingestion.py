"""
Ingestion service.

Pipeline: log → entropy filter → queue → [extract → tag → contradict → embed → store]
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Optional, cast
from uuid import UUID

from memoryweave.config import IngestionSettings
from memoryweave.llm.base import LLMProvider
from memoryweave.models import (
    ClarificationQuestion,
    ContradictionStrategy,
    EpisodicEntry,
    EpistemologicalStatus,
    IngestionJob,
    IngestTurnRequest,
    JobStatus,
    MemoryCategory,
    MemoryRecord,
    MemoryScope,
    MemoryType,
    QuestionStatus,
    SourceType,
)
from memoryweave.processing.embedding import EmbeddingProvider
from memoryweave.processing.prompts import (
    contradiction_user,
    extraction_system,
    extraction_user,
    CONTRADICTION_SYSTEM,
    format_tag_tree_for_prompt,
    QUESTION_ANSWER_SYSTEM,
    QUESTION_ANSWER_USER,
    TAG_SYSTEM,
    tag_user,
)
from memoryweave.processing.sparse import BM25SparseEncoder, entropy_score
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore
from memoryweave.storage.tag_cache import TagCache

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# Helpers for safely extracting typed data from Any-typed LLM responses
# ─────────────────────────────────────────────────────────────

def _any_to_dict(raw: Any) -> dict[str, Any]:
    """Convert an Any-typed mapping to dict[str, Any]."""
    if not isinstance(raw, dict):
        return {}
    return cast(dict[str, Any], raw)


def _safe_fact_list(raw: Any, limit: int) -> list[dict[str, Any]]:
    """Extract a typed list of fact dicts from an Any-typed LLM response."""
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in cast(list[Any], raw)[:limit]:
        if isinstance(item, dict) and "statement" in item:
            result.append(_any_to_dict(item))
    return result


def _extract_contradiction_list(raw: Any) -> list[dict[str, Any]]:
    """Extract contradiction dicts from an Any-typed LLM response."""
    if not isinstance(raw, dict):
        return []
    d = _any_to_dict(raw)
    raw_list = d.get("contradictions")
    if not isinstance(raw_list, list):
        return []
    result: list[dict[str, Any]] = []
    for item in cast(list[Any], raw_list):
        if isinstance(item, dict):
            result.append(_any_to_dict(item))
    return result


def _coerce_enum(raw: Any, enum_cls: type, default: Any) -> Any:
    """Coerce a raw LLM string value to an enum, returning default on failure."""
    if raw is None:
        return default
    try:
        return enum_cls(str(raw))
    except ValueError:
        return default


class IngestionService:
    def __init__(
        self,
        settings: IngestionSettings,
        postgres: PostgresStore,
        qdrant: QdrantStore,
        llm: LLMProvider,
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
        # Ensure user record exists (upserts on first call)
        await self.postgres.upsert_user(request.user_id)

        timestamp = request.timestamp or datetime.now(timezone.utc)

        # Auto-increment turn_index if not provided
        turn_index = request.turn_index
        if turn_index is None:
            turn_index = await self.postgres.get_next_turn_index(
                request.user_id, request.session_id
            )

        content_bytes = request.content.encode("utf-8")
        content_hash = hashlib.sha256(content_bytes).hexdigest()
        storage_bytes = len(content_bytes)

        score = entropy_score(request.content)
        worth_processing = score >= self.settings.entropy_threshold

        entry = EpisodicEntry(
            user_id=request.user_id,
            session_id=request.session_id,
            turn_index=turn_index,
            role=request.role,
            content=request.content,
            timestamp=timestamp,
            entropy_score=score,
            importance_flag=worth_processing,
            processed=False,
            content_hash=content_hash,
            storage_bytes=storage_bytes,
        )
        await self.postgres.log_episodic_turn(entry)

        # Always increment turn and byte counters (even on hash dedup)
        await self.postgres.increment_user_stats(
            request.user_id,
            turns=1,
            bytes_ingested=storage_bytes,
        )

        job = IngestionJob(
            user_id=request.user_id,
            session_id=request.session_id,
            payload={
                "episodic_entry_id": str(entry.id),
                "user_id": request.user_id,
                "session_id": request.session_id,
                "turn_index": turn_index,
                "role": request.role,
                "content": request.content,
                "timestamp": timestamp.isoformat(),
                "worth_processing": worth_processing,
                "source_type": request.source_type,
                "source_mcp_tool": request.source_mcp_tool,
            },
            turns_submitted=1,
            priority=2,
        )

        if worth_processing:
            await self.postgres.enqueue_job(job)
            logger.debug(
                "Turn enqueued [user_id=%s session_id=%s turn_index=%s entropy=%.2f]",
                request.user_id, request.session_id, turn_index, score,
            )
        else:
            job.status = JobStatus.DONE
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
        session_id: Optional[str] = payload.get("session_id")
        turn_index: Optional[int] = payload.get("turn_index")
        job_id = str(job.id)

        # Fetch prior turns for coreference resolution (up to 3)
        prior_turns: list[dict[str, str]] = []
        if session_id is not None and turn_index is not None:
            try:
                prior_turns = await self.postgres.get_recent_turns(
                    user_id, session_id, before_index=turn_index, limit=3
                )
            except Exception as e:
                logger.debug("Could not fetch prior turns [error=%s]", e)

        # ── Stage 2: Extract facts ──────────────────────────────
        extraction_mcp_servers: list[str] = []
        try:
            extracted = await self.llm.complete_json(
                system=extraction_system(timestamp),
                user=extraction_user(role, content, prior_turns or None),
                max_tokens=1500,
                job_id=job_id,
                stage="ingestion",
                mcp_servers_used=extraction_mcp_servers,
            )
        except Exception as e:
            logger.warning("Extraction failed, storing as episodic [error=%s]", e)
            await self._store_memory(
                user_id=user_id,
                content=content,
                memory_type=MemoryType.EPISODIC,
                importance=0.3,
                t_valid_start=timestamp,
                episodic_log_id=episodic_log_id,
                session_id=session_id,
            )
            return 1

        extracted_facts = _safe_fact_list(extracted, self.settings.max_facts_per_turn)
        facts_stored = 0

        for fact in extracted_facts:
            try:
                stored = await self._process_fact(
                    user_id=user_id,
                    fact=fact,
                    timestamp=timestamp,
                    episodic_log_id=episodic_log_id,
                    session_id=session_id,
                    source_text=content,
                    job_id=job_id,
                    pipeline_mcp_servers=extraction_mcp_servers,
                )
                if stored:
                    facts_stored += 1
            except Exception as e:
                logger.warning("Fact processing failed [error=%s fact=%s]", e, str(fact)[:100])

        if not facts_stored and not extracted_facts:
            await self._store_memory(
                user_id=user_id,
                content=content,
                memory_type=MemoryType.EPISODIC,
                importance=0.3,
                t_valid_start=timestamp,
                episodic_log_id=episodic_log_id,
                session_id=session_id,
            )
            facts_stored = 1

        if facts_stored:
            await self.postgres.increment_user_stats(user_id, memories=facts_stored)

        return facts_stored

    async def _process_fact(
        self,
        user_id: str,
        fact: dict[str, Any],
        timestamp: datetime,
        episodic_log_id: UUID,
        session_id: Optional[str],
        source_text: str,
        job_id: str | None = None,
        pipeline_mcp_servers: list[str] | None = None,
    ) -> bool:
        statement: str = str(fact["statement"])
        raw_importance = fact.get("importance", 5)
        importance = min(1.0, (raw_importance if isinstance(raw_importance, (int, float)) else 5) / 10.0)
        contradicts_hint: Any = fact.get("contradicts_hint")

        # Parse new classification fields from LLM
        pinned: bool = bool(fact.get("pinned", False))
        ep_status = _coerce_enum(
            fact.get("epistemological_status"),
            EpistemologicalStatus,
            EpistemologicalStatus.FACT,
        )
        mem_category = _coerce_enum(
            fact.get("memory_category"),
            MemoryCategory,
            MemoryCategory.UNCATEGORIZED,
        )
        scope = _coerce_enum(
            fact.get("scope"),
            MemoryScope,
            MemoryScope.GLOBAL,
        )

        # Boost importance for pinned/identity memories
        if pinned and importance < 0.8:
            importance = 0.8

        try:
            raw_valid_start = fact.get("t_valid_start")
            t_valid_start = datetime.fromisoformat(str(raw_valid_start)) if raw_valid_start else timestamp
        except (ValueError, TypeError):
            t_valid_start = timestamp

        # ── Stage 3: Contradiction detection ───────────────────
        contradicted_ids: list[UUID] = []
        if contradicts_hint:
            contradicted_ids = await self._check_contradictions(
                user_id=user_id,
                new_statement=statement,
                t_valid_start=t_valid_start,
                job_id=job_id,
            )

        # ── Stage 4: Tag assignment ─────────────────────────────
        tags, tag_confidence = await self._assign_tags(
            user_id=user_id,
            content=statement,
            memory_type=MemoryType.SEMANTIC.value,
            job_id=job_id,
        )

        # ── Stage 4.5: Question-answer detection ───────────────
        await self._check_question_answers(
            user_id=user_id,
            statement=statement,
            job_id=job_id,
        )

        # ── Stage 5: Store ──────────────────────────────────────
        # If any pipeline MCP tools were invoked during extraction, attribute
        # the memory to the first server that was called.
        fact_source_type = SourceType.CONVERSATION
        fact_source_mcp_tool: Optional[str] = None
        if pipeline_mcp_servers:
            fact_source_type = SourceType.MCP_TOOL
            fact_source_mcp_tool = pipeline_mcp_servers[0]

        await self._store_memory(
            user_id=user_id,
            content=statement,
            memory_type=MemoryType.SEMANTIC,
            importance=importance,
            pinned=pinned,
            epistemological_status=ep_status,
            memory_category=mem_category,
            scope=scope,
            t_valid_start=t_valid_start,
            episodic_log_id=episodic_log_id,
            session_id=session_id,
            source_text=source_text,
            tags=tags,
            tag_confidence=tag_confidence,
            contradicts=contradicted_ids,
            contradiction_checked=bool(contradicts_hint),
            source_type=fact_source_type,
            source_mcp_tool=fact_source_mcp_tool,
        )
        return True

    async def _check_question_answers(
        self,
        user_id: str,
        statement: str,
        job_id: str | None = None,
    ) -> None:
        """
        Stage 4.5: Check whether the new statement answers any pending
        ClarificationQuestion for this user.

        Uses embedding similarity to find candidate questions, then calls
        the LLM to confirm YES/PARTIAL/NO. On a match the question is marked
        ANSWERED and the extracted answer is ingested as a new SEMANTIC memory.
        """
        try:
            pending = await self.postgres.get_pending_questions(user_id)
            if not pending:
                return

            # Narrow candidates by embedding similarity
            dense = await self.embedder.embed_one(statement)
            candidates: list[tuple[float, ClarificationQuestion]] = []
            for q in pending:
                try:
                    q_vec = await self.embedder.embed_one(q.question)
                    dot = sum(a * b for a, b in zip(dense, q_vec))
                    norm_a = sum(x * x for x in dense) ** 0.5
                    norm_b = sum(x * x for x in q_vec) ** 0.5
                    sim = dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
                    if sim >= 0.55:
                        candidates.append((sim, q))
                except Exception:
                    continue

            # Check top-3 candidates with LLM
            candidates.sort(key=lambda t: t[0], reverse=True)
            for _sim, q in candidates[:3]:
                try:
                    raw: Any = await self.llm.complete_json(
                        system=QUESTION_ANSWER_SYSTEM,
                        user=QUESTION_ANSWER_USER.format(
                            question=q.question,
                            statement=statement,
                        ),
                        max_tokens=200,
                        job_id=job_id,
                    )
                    if not isinstance(raw, dict):
                        continue
                    result = _any_to_dict(raw)
                    match = str(result.get("match", "NO")).upper()
                    if match not in ("YES", "PARTIAL"):
                        continue

                    answer_text = str(result.get("answer", "")).strip()
                    if not answer_text:
                        continue

                    # Mark the question answered
                    await self.postgres.update_question_status(
                        q.id, QuestionStatus.ANSWERED
                    )
                    logger.info(
                        "ClarificationQuestion answered by ingestion [user_id=%s question_id=%s match=%s]",
                        user_id, q.id, match,
                    )

                    # Ingest the extracted answer as a new memory
                    await self._store_memory(
                        user_id=user_id,
                        content=answer_text,
                        memory_type=MemoryType.SEMANTIC,
                        importance=0.7,
                        t_valid_start=datetime.now(timezone.utc),
                        source_type=SourceType.CONVERSATION,
                    )
                except Exception as e:
                    logger.debug(
                        "Question-answer check failed [question_id=%s error=%s]", q.id, e
                    )
        except Exception as e:
            logger.warning(
                "Stage 4.5 question-answer detection failed [user_id=%s error=%s]",
                user_id, e,
            )

    async def _check_contradictions(
        self,
        user_id: str,
        new_statement: str,
        t_valid_start: datetime,
        job_id: str | None = None,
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

            existing: list[dict[str, Any]] = [
                {
                    "id": mem_id,
                    "content": str(payload.get("content", "")),
                    "t_valid_start": str(payload.get("t_valid_start", "")),
                    "t_valid_end": str(payload.get("t_valid_end", "")),
                }
                for mem_id, _score, payload in candidates
            ]

            raw_result: Any = await self.llm.complete_json(
                system=CONTRADICTION_SYSTEM,
                user=contradiction_user(new_statement, existing),
                max_tokens=500,
                job_id=job_id,
            )
            contradiction_list: list[dict[str, Any]] = _extract_contradiction_list(raw_result)
            contradicted_ids: list[UUID] = []

            for item in contradiction_list:
                old_id = UUID(str(item["memory_id"]))
                if self.settings.contradiction_strategy == ContradictionStrategy.INVALIDATE_OLD:
                    await self.postgres.invalidate_memory(old_id)
                    logger.info(
                        "Memory invalidated (contradiction) [invalidated=%s reason=%s]",
                        old_id, str(item.get("reason", "")),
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
        job_id: str | None = None,
    ) -> tuple[list[str], dict[str, float]]:
        """Ask LLM to assign tags from the current tag tree."""
        try:
            nodes = await self.tag_cache.get_nodes_dict()
            tag_tree_text = format_tag_tree_for_prompt(nodes)

            raw_result: Any = await self.llm.complete_json(
                system=TAG_SYSTEM,
                user=tag_user(tag_tree_text, memory_type, content),
                max_tokens=600,
                job_id=job_id,
            )
            if not isinstance(raw_result, dict):
                return [], {}

            result_dict: dict[str, Any] = _any_to_dict(raw_result)
            tags_raw = result_dict.get("tags", [])
            tags: list[str] = [str(t) for t in tags_raw if isinstance(tags_raw, list)]
            confidence: dict[str, float] = {}
            confidence_raw: Any = result_dict.get("confidence")
            if isinstance(confidence_raw, dict):
                for k, v in cast(dict[str, Any], confidence_raw).items():
                    confidence[str(k)] = float(v) if isinstance(v, (int, float)) else 0.8
            new_tags: list[dict[str, Any]] = []
            new_tags_raw: Any = result_dict.get("new_tags")
            if isinstance(new_tags_raw, list):
                for nt in cast(list[Any], new_tags_raw):
                    if isinstance(nt, dict):
                        new_tags.append(_any_to_dict(nt))

            # Create any new tags the LLM proposed
            # Never create tags under protected subtrees
            for new_tag in new_tags:
                if "path" not in new_tag:
                    continue
                path: str = str(new_tag["path"])
                if path.startswith("source.") or path.startswith("context.system."):
                    logger.debug("Skipping protected subtree tag proposal [path=%s]", path)
                    continue
                parts: list[str] = path.split(".")
                if len(parts) > 5:
                    continue
                parent: Optional[str] = ".".join(parts[:-1]) if len(parts) > 1 else None
                if parent and parent not in nodes:
                    logger.debug("Skipping new tag — parent not found [path=%s]", path)
                    continue
                desc = str(new_tag.get("description", ""))
                await self.postgres.create_tag(path, desc, parent)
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
        memory_type: MemoryType,
        importance: float,
        t_valid_start: datetime,
        episodic_log_id: Optional[UUID] = None,
        session_id: Optional[str] = None,
        source_text: Optional[str] = None,
        tags: Optional[list[str]] = None,
        tag_confidence: Optional[dict[str, float]] = None,
        contradicts: Optional[list[UUID]] = None,
        contradiction_checked: bool = False,
        pinned: bool = False,
        epistemological_status: EpistemologicalStatus = EpistemologicalStatus.FACT,
        memory_category: MemoryCategory = MemoryCategory.UNCATEGORIZED,
        scope: MemoryScope = MemoryScope.GLOBAL,
        source_type: SourceType = SourceType.CONVERSATION,
        source_mcp_tool: Optional[str] = None,
        source_document_id: Optional[str] = None,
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
            epistemological_status=epistemological_status,
            memory_category=memory_category,
            scope=scope,
            source_type=source_type,
            source_mcp_tool=source_mcp_tool,
            source_document_id=source_document_id,
            t_valid_start=t_valid_start,
            importance=importance,
            pinned=pinned,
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
