"""
Tag consolidation service.

Implements merge, split, and prune logic for the tag tree, plus Phase 3
passes: derivation, importance escalation, stale cleanup, question generation,
auto-answer, and stale question cleanup.

Triggered manually via POST /api/v1/admin/consolidate or on a nightly schedule.

Pipeline:
  1. Merge — find leaf tag pairs that might be duplicates; LLM confirms; merge confirmed pairs.
  2. Split — find tags with too many memories; LLM proposes child tags; create them.
  3. Prune — delete deprecated leaf tags that have zero memories and no active children.
  4. Reflections — scan high-importance memories; derive GLOBAL reflection records.
  5. Derivation — scan SESSION/STATE memories for persistent patterns; emit GLOBAL reflections + questions.
  6. Importance escalation — nudge importance of frequently-accessed memories upward.
  7. Stale state cleanup — expire SESSION-scoped memories older than stale_session_hours.
  8. Question generation — scan all memories; emit ClarificationQuestions with cosine dedup.
  9. Auto-answer — attempt pipeline-MCP auto-answers for auto_answerable questions.
 10. Stale question cleanup — dismiss NORMAL/LOW questions stale beyond question_stale_days.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional, cast
from uuid import UUID

from memoryweave.config import ConsolidationSettings
from memoryweave.llm.base import LLMProvider
from memoryweave.models import (
    ClarificationQuestion,
    MemoryRecord,
    MemoryScope,
    MemoryType,
    QuestionPriority,
    QuestionStatus,
    SourceType,
    TagNode,
)
from memoryweave.processing.embedding import EmbeddingProvider
from memoryweave.processing.prompts import (
    DERIVATION_SYSTEM,
    DERIVATION_USER,
    QUESTION_GEN_SYSTEM,
    QUESTION_GEN_USER,
    REFLECTION_SYSTEM,
    REFLECTION_USER,
    TAG_MERGE_SYSTEM,
    TAG_MERGE_USER,
    TAG_SPLIT_USER,
)
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.tag_cache import TagCache

logger = logging.getLogger(__name__)

# How many sample memories to show the LLM when deciding on a split.
SPLIT_SAMPLE_SIZE = 8
# Maximum merge-pair evaluations per run (limits LLM calls).
MAX_MERGE_PAIRS = 20
# Cosine similarity threshold for question deduplication.
QUESTION_DEDUP_THRESHOLD = 0.90
# Access count threshold for importance escalation.
IMPORTANCE_ESCALATION_ACCESS_THRESHOLD = 10
# Importance delta per escalation run.
IMPORTANCE_ESCALATION_DELTA = 0.05


class ConsolidationService:
    def __init__(
        self,
        postgres: PostgresStore,
        llm: LLMProvider,
        tag_cache: TagCache,
        settings: ConsolidationSettings | None = None,
        embedder: Optional[EmbeddingProvider] = None,
    ) -> None:
        self.postgres = postgres
        self.llm = llm
        self.tag_cache = tag_cache
        self.settings = settings or ConsolidationSettings()
        self.embedder = embedder

    async def run(self, triggered_by: str = "manual") -> dict[str, Any]:
        """Run the full consolidation pipeline and return a summary dict."""
        run_id = await self.postgres.start_consolidation_run(triggered_by)
        try:
            result = await self._do_consolidation()
            await self.postgres.finish_consolidation_run(run_id, result)
            return {"run_id": str(run_id), "status": "done", **result}
        except Exception as e:
            logger.error("Consolidation run failed [error=%s]", e)
            await self.postgres.fail_consolidation_run(run_id, str(e))
            raise

    # ─────────────────────────────────────────────────────────────
    # Internal orchestration
    # ─────────────────────────────────────────────────────────────

    async def _do_consolidation(self) -> dict[str, Any]:
        tree = await self.postgres.load_full_tag_tree()
        nodes = tree.nodes

        # Phase 1: merge similar leaf tags
        tags_merged = await self._merge_phase(nodes)
        if tags_merged:
            tree = await self.postgres.load_full_tag_tree()
            nodes = tree.nodes
            self.tag_cache.invalidate()

        # Phase 2: split overloaded tags
        tags_split = await self._split_phase(nodes)

        # Phase 3: prune deprecated empty leaf tags
        tags_pruned = await self.postgres.prune_deprecated_tags()

        if tags_split or tags_pruned:
            self.tag_cache.invalidate()

        # Per-user passes
        user_ids = await self.postgres.get_distinct_user_ids()
        reflections_created = 0
        derivations_created = 0
        questions_created = 0
        questions_dismissed = 0
        memories_expired = 0
        memories_escalated = 0

        for user_id in user_ids:
            try:
                r = await self._user_passes(user_id)
                reflections_created += r["reflections"]
                derivations_created += r["derivations"]
                questions_created += r["questions_created"]
                questions_dismissed += r["questions_dismissed"]
                memories_expired += r["memories_expired"]
                memories_escalated += r["memories_escalated"]
            except Exception as e:
                logger.warning(
                    "User consolidation pass failed [user_id=%s error=%s]", user_id, e
                )

        logger.info(
            "Consolidation complete [merged=%d split=%d pruned=%d "
            "reflections=%d derivations=%d questions_created=%d "
            "questions_dismissed=%d expired=%d escalated=%d]",
            tags_merged, tags_split, tags_pruned,
            reflections_created, derivations_created, questions_created,
            questions_dismissed, memories_expired, memories_escalated,
        )
        return {
            "tags_merged": tags_merged,
            "tags_split": tags_split,
            "tags_deprecated": tags_pruned,
            "reflections_created": reflections_created,
            "derivations_created": derivations_created,
            "questions_created": questions_created,
            "questions_dismissed": questions_dismissed,
            "memories_expired": memories_expired,
            "memories_escalated": memories_escalated,
        }

    async def _user_passes(self, user_id: str) -> dict[str, int]:
        """Run all per-user consolidation passes. Returns counts."""
        user = await self.postgres.get_user(user_id)
        # Per-user settings with fallback to global config
        stale_session_hours = self.settings.stale_session_hours
        question_stale_days = (
            user.question_stale_days
            if user and user.question_stale_days is not None
            else self.settings.question_stale_days
        )
        max_active_questions = (
            user.max_active_questions
            if user and user.max_active_questions is not None
            else self.settings.max_active_questions
        )

        reflections = await self._reflection_pass(user_id)
        derivations = await self._derivation_pass(user_id)
        escalated = await self._importance_escalation_pass(user_id)
        expired = await self.postgres.expire_stale_session_memories(
            user_id, stale_session_hours
        )
        questions_created = await self._question_generation_pass(
            user_id, max_active_questions
        )
        dismissed = await self._stale_question_cleanup_pass(
            user_id, question_stale_days
        )

        return {
            "reflections": reflections,
            "derivations": derivations,
            "questions_created": questions_created,
            "questions_dismissed": dismissed,
            "memories_expired": expired,
            "memories_escalated": escalated,
        }

    # ─────────────────────────────────────────────────────────────
    # Phase 1: merge
    # ─────────────────────────────────────────────────────────────

    async def _merge_phase(self, nodes: dict[str, TagNode]) -> int:
        """
        Find leaf tag pairs that may be duplicate concepts.
        Ask the LLM whether each candidate pair is truly the same.
        Merge confirmed pairs (fewer-memory tag into canonical).
        """
        parent_paths = {
            n.parent_path for n in nodes.values() if n.parent_path
        }
        leaf_nodes = [
            n for path, n in nodes.items()
            if path not in parent_paths and not n.is_deprecated
        ]

        candidates: list[tuple[TagNode, TagNode]] = []
        for i, a in enumerate(leaf_nodes):
            for b in leaf_nodes[i + 1:]:
                if len(candidates) >= MAX_MERGE_PAIRS:
                    break
                if a.parent_path == b.parent_path or _labels_overlap(a.label, b.label):
                    candidates.append((a, b))
            if len(candidates) >= MAX_MERGE_PAIRS:
                break

        merged = 0
        for node_a, node_b in candidates:
            try:
                raw: Any = await self.llm.complete_json(
                    system=TAG_MERGE_SYSTEM,
                    user=TAG_MERGE_USER.format(
                        path_a=node_a.path,
                        desc_a=node_a.description or node_a.label,
                        count_a=node_a.memory_count,
                        path_b=node_b.path,
                        desc_b=node_b.description or node_b.label,
                        count_b=node_b.memory_count,
                    ),
                    max_tokens=100,
                )
                if not isinstance(raw, dict):
                    continue
                result: dict[str, Any] = cast(dict[str, Any], raw)
                if not result.get("same"):
                    continue

                # Determine which path is canonical (LLM decides; fall back to higher-count)
                canonical = str(result.get("canonical", ""))
                if canonical not in (node_a.path, node_b.path):
                    canonical = node_a.path if node_a.memory_count >= node_b.memory_count else node_b.path
                deprecated = node_b.path if canonical == node_a.path else node_a.path

                count = await self.postgres.merge_tag(deprecated, canonical)
                logger.info(
                    "Tags merged [deprecated=%s canonical=%s memories_reassigned=%d]",
                    deprecated, canonical, count,
                )
                merged += 1
            except Exception as e:
                logger.warning(
                    "Merge check failed [a=%s b=%s error=%s]",
                    node_a.path, node_b.path, e,
                )

        return merged

    # ─────────────────────────────────────────────────────────────
    # Phase 2: split
    # ─────────────────────────────────────────────────────────────

    async def _split_phase(self, nodes: dict[str, TagNode]) -> int:
        """
        Find tags whose memory_count exceeds the split threshold.
        Ask the LLM if the tag represents multiple distinct concepts.
        If yes, create the proposed child tags under the existing tag.
        (Memory reassignment to children happens via future tagging passes.)
        """
        overloaded = [
            n for n in nodes.values()
            if not n.is_deprecated and n.memory_count >= self.settings.split_threshold
        ]

        splits_created = 0
        for node in overloaded:
            try:
                memories = await self.postgres.sample_memories_by_tag(
                    node.path, limit=SPLIT_SAMPLE_SIZE
                )
                if len(memories) < 3:
                    continue

                samples = "\n".join(
                    f"{i}. {m.content[:150]}"
                    for i, m in enumerate(memories)
                )
                raw_split: Any = await self.llm.complete_json(
                    system="You are reviewing a memory tag taxonomy. Return JSON only.",
                    user=TAG_SPLIT_USER.format(
                        path=node.path,
                        count=node.memory_count,
                        samples=samples,
                    ),
                    max_tokens=400,
                )
                if not isinstance(raw_split, dict):
                    continue
                result_split: dict[str, Any] = cast(dict[str, Any], raw_split)
                if not result_split.get("should_split"):
                    continue

                children_raw: Any = result_split.get("children", [])
                if not isinstance(children_raw, list):
                    continue

                for child_def in cast(list[Any], children_raw):
                    if not isinstance(child_def, dict):
                        continue
                    child_def_typed = cast(dict[str, Any], child_def)
                    child_path = str(child_def_typed.get("path", ""))
                    child_desc = str(child_def_typed.get("description", ""))
                    if not child_path or not child_path.startswith(node.path + "."):
                        continue
                    if len(child_path.split(".")) > 5:
                        continue
                    await self.postgres.create_tag(child_path, child_desc, node.path)
                    logger.info(
                        "Split: child tag created [parent=%s child=%s]",
                        node.path, child_path,
                    )
                    splits_created += 1

            except Exception as e:
                logger.warning("Split check failed [tag=%s error=%s]", node.path, e)

        return splits_created

    # ─────────────────────────────────────────────────────────────
    # Phase 4: reflections (existing)
    # ─────────────────────────────────────────────────────────────

    async def _reflection_pass(self, user_id: str) -> int:
        """
        Scan high-importance memories; derive GLOBAL reflection records.
        Threshold: cumulative importance sum across sampled memories >= reflection_importance_threshold.
        """
        memories = await self.postgres.get_memories_for_question_gen(
            user_id, limit=50
        )
        if not memories:
            return 0

        total_importance = sum(m.importance for m in memories)
        if total_importance < self.settings.reflection_importance_threshold:
            return 0

        memory_lines = "\n".join(
            f"[{m.id}] (importance={m.importance:.2f}) {m.content[:200]}"
            for m in memories[:30]
        )
        try:
            raw: Any = await self.llm.complete_json(
                system=REFLECTION_SYSTEM,
                user=REFLECTION_USER.format(user_id=user_id, memories=memory_lines),
                max_tokens=600,
                stage="reflection",
            )
        except Exception as e:
            logger.warning("Reflection pass LLM call failed [user_id=%s error=%s]", user_id, e)
            return 0

        if not isinstance(raw, list):
            return 0

        created = 0
        for item in cast(list[Any], raw):
            if not isinstance(item, dict):
                continue
            item_dict = cast(dict[str, Any], item)
            insight = str(item_dict.get("insight", "")).strip()
            if not insight:
                continue
            src_ids_raw: Any = item_dict.get("source_memory_ids", [])
            source_ids: list[UUID] = []
            if isinstance(src_ids_raw, list):
                for sid in cast(list[Any], src_ids_raw):
                    try:
                        source_ids.append(UUID(str(sid)))
                    except (ValueError, AttributeError):
                        pass
            reflection = MemoryRecord(
                user_id=user_id,
                memory_type=MemoryType.REFLECTION,
                content=insight,
                scope=MemoryScope.GLOBAL,
                source_type=SourceType.SYSTEM,
                source_memory_ids=source_ids,
                t_valid_start=datetime.now(timezone.utc),
                importance=0.7,
            )
            await self.postgres.upsert_memory(reflection)
            created += 1
            logger.info("Reflection created [user_id=%s]", user_id)

        return created

    # ─────────────────────────────────────────────────────────────
    # Phase 5: derivation pass
    # ─────────────────────────────────────────────────────────────

    async def _derivation_pass(self, user_id: str) -> int:
        """
        Scan SESSION-scoped and STATE-category memories for persistent patterns.
        Derive GLOBAL reflections and emit clarification questions.
        Returns the number of new reflection memories created.
        """
        memories, _ = await self.postgres.list_memories(
            user_id=user_id,
            status="valid",
            page_size=50,
        )
        session_state = [
            m for m in memories
            if m.scope == MemoryScope.SESSION or m.memory_category.value == "state"
        ]
        if len(session_state) < 3:
            return 0

        memory_lines = "\n".join(
            f"[{m.id}] {m.content[:200]}" for m in session_state[:30]
        )
        try:
            raw: Any = await self.llm.complete_json(
                system=DERIVATION_SYSTEM,
                user=DERIVATION_USER.format(user_id=user_id, memories=memory_lines),
                max_tokens=800,
                stage="derivation",
            )
        except Exception as e:
            logger.warning("Derivation pass LLM call failed [user_id=%s error=%s]", user_id, e)
            return 0

        if not isinstance(raw, dict):
            return 0
        result = cast(dict[str, Any], raw)
        created = 0

        # Store derived reflections
        reflections_raw: Any = result.get("reflections", [])
        if isinstance(reflections_raw, list):
            for item in cast(list[Any], reflections_raw):
                if not isinstance(item, dict):
                    continue
                item_dict = cast(dict[str, Any], item)
                insight = str(item_dict.get("insight", "")).strip()
                if not insight:
                    continue
                raw_imp: Any = item_dict.get("importance", 5)
                importance = min(1.0, (raw_imp if isinstance(raw_imp, (int, float)) else 5) / 10.0)
                src_ids_raw: Any = item_dict.get("source_memory_ids", [])
                source_ids: list[UUID] = []
                if isinstance(src_ids_raw, list):
                    for sid in cast(list[Any], src_ids_raw):
                        try:
                            source_ids.append(UUID(str(sid)))
                        except (ValueError, AttributeError):
                            pass
                reflection = MemoryRecord(
                    user_id=user_id,
                    memory_type=MemoryType.REFLECTION,
                    content=insight,
                    scope=MemoryScope.GLOBAL,
                    source_type=SourceType.SYSTEM,
                    source_memory_ids=source_ids,
                    t_valid_start=datetime.now(timezone.utc),
                    importance=importance,
                )
                await self.postgres.upsert_memory(reflection)
                created += 1

        # Emit questions from derivation
        questions_raw: Any = result.get("questions", [])
        if isinstance(questions_raw, list):
            await self._store_questions_with_dedup(
                user_id=user_id,
                questions_raw=cast(list[Any], questions_raw),
                max_active=self.settings.max_active_questions,
            )

        return created

    # ─────────────────────────────────────────────────────────────
    # Phase 6: importance escalation
    # ─────────────────────────────────────────────────────────────

    async def _importance_escalation_pass(self, user_id: str) -> int:
        """
        Nudge importance upward for memories that have been accessed 10+ times
        since the last consolidation run.
        """
        frequent = await self.postgres.get_frequently_accessed_memories(
            user_id, min_access_count=IMPORTANCE_ESCALATION_ACCESS_THRESHOLD
        )
        for memory in frequent:
            await self.postgres.bump_importance(memory.id, delta=IMPORTANCE_ESCALATION_DELTA)
        if frequent:
            logger.info(
                "Importance escalated [user_id=%s count=%d]", user_id, len(frequent)
            )
        return len(frequent)

    # ─────────────────────────────────────────────────────────────
    # Phase 8: question generation
    # ─────────────────────────────────────────────────────────────

    async def _question_generation_pass(
        self, user_id: str, max_active_questions: int
    ) -> int:
        """
        Scan all memories; emit ClarificationQuestions with cosine dedup.
        Respects max_active_questions per-user limit.
        """
        pending_count = await self.postgres.count_pending_questions(user_id)
        if pending_count >= max_active_questions:
            return 0

        headroom = max_active_questions - pending_count
        max_new = min(headroom, self.settings.max_questions_per_run)

        memories = await self.postgres.get_memories_for_question_gen(user_id, limit=50)
        if not memories:
            return 0

        memory_lines = "\n".join(
            f"[{m.id}] (importance={m.importance:.2f}) {m.content[:200]}"
            for m in memories
        )
        try:
            raw: Any = await self.llm.complete_json(
                system=QUESTION_GEN_SYSTEM,
                user=QUESTION_GEN_USER.format(
                    user_id=user_id,
                    max_questions=max_new,
                    memories=memory_lines,
                ),
                max_tokens=800,
                stage="reflection",
            )
        except Exception as e:
            logger.warning(
                "Question generation LLM call failed [user_id=%s error=%s]", user_id, e
            )
            return 0

        if not isinstance(raw, dict):
            return 0

        questions_raw: Any = cast(dict[str, Any], raw).get("questions", [])
        if not isinstance(questions_raw, list):
            return 0

        return await self._store_questions_with_dedup(
            user_id=user_id,
            questions_raw=cast(list[Any], questions_raw),
            max_active=max_active_questions,
        )

    async def _store_questions_with_dedup(
        self,
        user_id: str,
        questions_raw: list[Any],
        max_active: int,
    ) -> int:
        """
        Persist questions from an LLM response, deduplicating against existing
        pending questions via exact-text match and (if an embedder is available)
        cosine similarity >= QUESTION_DEDUP_THRESHOLD.
        """
        created = 0
        for item in questions_raw:
            if not isinstance(item, dict):
                continue
            item_dict = cast(dict[str, Any], item)
            question_text = str(item_dict.get("question", "")).strip()
            if not question_text:
                continue

            # Respect max_question_length
            if len(question_text) > self.settings.max_question_length:
                question_text = question_text[: self.settings.max_question_length]

            # Exact-text dedup (fast path)
            if await self.postgres.question_exists_similar(user_id, question_text):
                continue

            # Cosine dedup (if embedder available)
            if self.embedder is not None:
                is_dupe = await self._cosine_dedup_question(user_id, question_text)
                if is_dupe:
                    continue

            # Check active limit again (questions may have been inserted in this loop)
            pending_count = await self.postgres.count_pending_questions(user_id)
            if pending_count >= max_active:
                break

            priority = _coerce_question_priority(item_dict.get("priority", "normal"))
            src_ids_raw: Any = item_dict.get("source_memory_ids", [])
            source_ids: list[UUID] = []
            if isinstance(src_ids_raw, list):
                for sid in cast(list[Any], src_ids_raw):
                    try:
                        source_ids.append(UUID(str(sid)))
                    except (ValueError, AttributeError):
                        pass

            auto_answerable: bool = bool(item_dict.get("auto_answerable", False))
            mcp_tool_hint_raw: Any = item_dict.get("mcp_tool_hint")
            mcp_tool_hint: Optional[str] = str(mcp_tool_hint_raw) if mcp_tool_hint_raw else None

            question = ClarificationQuestion(
                user_id=user_id,
                question=question_text,
                source_memory_ids=source_ids,
                priority=priority,
                auto_answerable=auto_answerable,
                mcp_tool_hint=mcp_tool_hint,
            )
            await self.postgres.create_question(question)
            created += 1
            logger.info(
                "Clarification question created [user_id=%s priority=%s]",
                user_id, priority.value,
            )

        return created

    async def _cosine_dedup_question(self, user_id: str, question_text: str) -> bool:
        """
        Return True if an existing pending question is too similar (cosine >= threshold).
        Only called when self.embedder is not None.
        """
        assert self.embedder is not None
        existing = await self.postgres.get_pending_questions(user_id)
        if not existing:
            return False
        try:
            new_vec = await self.embedder.embed_one(question_text)
        except Exception as e:
            logger.debug("Embedding failed for cosine dedup [error=%s]", e)
            return False
        for q in existing:
            try:
                existing_vec = await self.embedder.embed_one(q.question)
                sim = _cosine_similarity(new_vec, existing_vec)
                if sim >= QUESTION_DEDUP_THRESHOLD:
                    logger.debug(
                        "Question deduplicated [cosine=%.3f question=%s]",
                        sim, question_text[:60],
                    )
                    return True
            except Exception:
                continue
        return False

    # ─────────────────────────────────────────────────────────────
    # Phase 10: stale question cleanup
    # ─────────────────────────────────────────────────────────────

    async def _stale_question_cleanup_pass(
        self, user_id: str, question_stale_days: int
    ) -> int:
        """
        Dismiss NORMAL/LOW questions where presented_to_user=True and
        presented_at < now() - question_stale_days.
        CRITICAL questions are never auto-dismissed.
        """
        stale = await self.postgres.get_stale_presented_questions(
            user_id, stale_days=question_stale_days
        )
        dismissed = 0
        for q in stale:
            try:
                await self.postgres.update_question_status(
                    q.id, QuestionStatus.DISMISSED
                )
                dismissed += 1
                logger.debug(
                    "Stale question dismissed [user_id=%s question_id=%s]",
                    user_id, q.id,
                )
            except Exception as e:
                logger.warning(
                    "Failed to dismiss stale question [question_id=%s error=%s]", q.id, e
                )
        if dismissed:
            logger.info(
                "Stale questions dismissed [user_id=%s count=%d]", user_id, dismissed
            )
        return dismissed


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _labels_overlap(label_a: str, label_b: str) -> bool:
    """Return True if two tag labels share at least one meaningful word."""
    words_a = {w for w in label_a.replace("-", " ").split() if len(w) > 2}
    words_b = {w for w in label_b.replace("-", " ").split() if len(w) > 2}
    return bool(words_a & words_b)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _coerce_question_priority(raw: Any) -> QuestionPriority:
    try:
        return QuestionPriority(str(raw))
    except ValueError:
        return QuestionPriority.NORMAL
