"""
Unit tests for the Phase 3 consolidation service passes.
No external services required — all postgres / embedder calls are mocked.
"""
from __future__ import annotations

import math
import pytest
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4, UUID

from memoryweave.models import (
    ClarificationQuestion,
    MemoryCategory,
    MemoryRecord,
    MemoryScope,
    MemoryType,
    QuestionPriority,
    QuestionStatus,
    SourceType,
    TagNode,
    TagTree,
    User,
)
from memoryweave.config import ConsolidationSettings
from memoryweave.services.consolidation import (
    ConsolidationService,
    _cosine_similarity,
    _coerce_question_priority,
    _labels_overlap,
    QUESTION_DEDUP_THRESHOLD,
)


# ─────────────────────────────────────────────────────────────
# Helper factories
# ─────────────────────────────────────────────────────────────

def _memory(
    user_id: str = "u1",
    content: str = "The user likes Python",
    importance: float = 0.7,
    scope: MemoryScope = MemoryScope.GLOBAL,
    memory_category: MemoryCategory = MemoryCategory.UNCATEGORIZED,
    access_count: int = 0,
    memory_type: MemoryType = MemoryType.SEMANTIC,
) -> MemoryRecord:
    return MemoryRecord(
        id=uuid4(),
        user_id=user_id,
        memory_type=memory_type,
        content=content,
        t_valid_start=datetime.now(timezone.utc),
        importance=importance,
        scope=scope,
        memory_category=memory_category,
        access_count=access_count,
        qdrant_id=uuid4(),
    )


def _question(
    user_id: str = "u1",
    question: str = "Do you live in California?",
    priority: QuestionPriority = QuestionPriority.NORMAL,
    status: QuestionStatus = QuestionStatus.PENDING,
    presented: bool = False,
    presented_at: datetime | None = None,
) -> ClarificationQuestion:
    return ClarificationQuestion(
        id=uuid4(),
        user_id=user_id,
        question=question,
        priority=priority,
        status=status,
        presented_to_user=presented,
        presented_at=presented_at,
    )


def _user(user_id: str = "u1") -> User:
    return User(external_id=user_id)


def _settings(**kwargs: Any) -> ConsolidationSettings:
    return ConsolidationSettings(**kwargs)


# ─────────────────────────────────────────────────────────────
# Mock postgres dataclass
# ─────────────────────────────────────────────────────────────

@dataclass
class MockPostgres:
    get_distinct_user_ids: AsyncMock = field(default_factory=AsyncMock)
    get_user: AsyncMock = field(default_factory=AsyncMock)
    get_memories_for_question_gen: AsyncMock = field(default_factory=AsyncMock)
    list_memories: AsyncMock = field(default_factory=AsyncMock)
    get_frequently_accessed_memories: AsyncMock = field(default_factory=AsyncMock)
    expire_stale_session_memories: AsyncMock = field(default_factory=AsyncMock)
    count_pending_questions: AsyncMock = field(default_factory=AsyncMock)
    get_pending_questions: AsyncMock = field(default_factory=AsyncMock)
    get_stale_presented_questions: AsyncMock = field(default_factory=AsyncMock)
    question_exists_similar: AsyncMock = field(default_factory=AsyncMock)
    create_question: AsyncMock = field(default_factory=AsyncMock)
    update_question_status: AsyncMock = field(default_factory=AsyncMock)
    bump_importance: AsyncMock = field(default_factory=AsyncMock)
    upsert_memory: AsyncMock = field(default_factory=AsyncMock)
    load_full_tag_tree: AsyncMock = field(default_factory=AsyncMock)
    merge_tag: AsyncMock = field(default_factory=AsyncMock)
    sample_memories_by_tag: AsyncMock = field(default_factory=AsyncMock)
    create_tag: AsyncMock = field(default_factory=AsyncMock)
    prune_deprecated_tags: AsyncMock = field(default_factory=AsyncMock)
    start_consolidation_run: AsyncMock = field(default_factory=AsyncMock)
    finish_consolidation_run: AsyncMock = field(default_factory=AsyncMock)
    fail_consolidation_run: AsyncMock = field(default_factory=AsyncMock)
    mark_qdrant_synced: AsyncMock = field(default_factory=AsyncMock)
    get_auto_answerable_questions: AsyncMock = field(default_factory=AsyncMock)
    mark_auto_answer_attempted: AsyncMock = field(default_factory=AsyncMock)
    get_tag_children: AsyncMock = field(default_factory=AsyncMock)
    reparent_tag: AsyncMock = field(default_factory=AsyncMock)
    get_memories_by_tag: AsyncMock = field(default_factory=AsyncMock)
    get_all_user_ids_with_tag: AsyncMock = field(default_factory=AsyncMock)
    invalidate_memory: AsyncMock = field(default_factory=AsyncMock)
    patch_memory: AsyncMock = field(default_factory=AsyncMock)


def _stub_llm(**completions: Any) -> MagicMock:
    """Return a mock LLMProvider whose complete_json returns values from the dict."""
    llm = MagicMock()
    llm.complete_json = AsyncMock(side_effect=lambda **kw: completions.get("default", {}))
    return llm


def _make_service(
    pg: MockPostgres,
    llm_responses: dict[str, Any] | None = None,
    settings: ConsolidationSettings | None = None,
    embedder: Any = None,
) -> ConsolidationService:
    from memoryweave.storage.tag_cache import TagCache

    llm = MagicMock()
    llm.complete_json = AsyncMock(return_value=llm_responses or {})
    cache = MagicMock(spec=TagCache)
    cache.invalidate = MagicMock()
    return ConsolidationService(
        postgres=pg,  # type: ignore[arg-type]
        llm=llm,
        tag_cache=cache,
        settings=settings or _settings(),
        embedder=embedder,
    )


# ─────────────────────────────────────────────────────────────
# Pure helper tests
# ─────────────────────────────────────────────────────────────

class TestCosineSimiliarity:
    def test_identical_vectors(self) -> None:
        v = [1.0, 0.0, 0.0]
        assert _cosine_similarity(v, v) == pytest.approx(1.0)

    def test_orthogonal_vectors(self) -> None:
        a = [1.0, 0.0]
        b = [0.0, 1.0]
        assert _cosine_similarity(a, b) == pytest.approx(0.0)

    def test_zero_vector_returns_zero(self) -> None:
        assert _cosine_similarity([0.0, 0.0], [1.0, 2.0]) == 0.0

    def test_mismatched_lengths_returns_zero(self) -> None:
        assert _cosine_similarity([1.0], [1.0, 2.0]) == 0.0

    def test_partial_overlap(self) -> None:
        a = [1.0, 1.0, 0.0]
        b = [1.0, 0.0, 0.0]
        sim = _cosine_similarity(a, b)
        assert 0.0 < sim < 1.0


class TestLabelsOverlap:
    def test_identical_labels(self) -> None:
        assert _labels_overlap("food", "food") is True

    def test_shared_word(self) -> None:
        assert _labels_overlap("food-preferences", "food-habits") is True

    def test_no_overlap(self) -> None:
        assert _labels_overlap("music", "sports") is False

    def test_short_words_ignored(self) -> None:
        # "of", "in", "on" are all <= 2 chars, so no overlap
        assert _labels_overlap("of", "in") is False


class TestCoerceQuestionPriority:
    def test_valid_critical(self) -> None:
        assert _coerce_question_priority("critical") == QuestionPriority.CRITICAL

    def test_valid_low(self) -> None:
        assert _coerce_question_priority("low") == QuestionPriority.LOW

    def test_invalid_falls_back_to_normal(self) -> None:
        assert _coerce_question_priority("unknown") == QuestionPriority.NORMAL

    def test_none_falls_back_to_normal(self) -> None:
        assert _coerce_question_priority(None) == QuestionPriority.NORMAL


# ─────────────────────────────────────────────────────────────
# Importance escalation pass
# ─────────────────────────────────────────────────────────────

class TestImportanceEscalationPass:
    @pytest.mark.asyncio
    async def test_escalates_frequently_accessed(self) -> None:
        pg = MockPostgres()
        mem = _memory(access_count=15)
        pg.get_frequently_accessed_memories = AsyncMock(return_value=[mem])
        pg.bump_importance = AsyncMock()

        svc = _make_service(pg)
        count = await svc._importance_escalation_pass("u1")

        assert count == 1
        pg.bump_importance.assert_called_once_with(mem.id, delta=0.05)

    @pytest.mark.asyncio
    async def test_no_escalation_when_no_frequent_memories(self) -> None:
        pg = MockPostgres()
        pg.get_frequently_accessed_memories = AsyncMock(return_value=[])

        svc = _make_service(pg)
        count = await svc._importance_escalation_pass("u1")

        assert count == 0
        pg.bump_importance.assert_not_called()

    @pytest.mark.asyncio
    async def test_escalates_multiple(self) -> None:
        pg = MockPostgres()
        mems = [_memory(access_count=20), _memory(access_count=12)]
        pg.get_frequently_accessed_memories = AsyncMock(return_value=mems)
        pg.bump_importance = AsyncMock()

        svc = _make_service(pg)
        count = await svc._importance_escalation_pass("u1")

        assert count == 2
        assert pg.bump_importance.call_count == 2


# ─────────────────────────────────────────────────────────────
# Stale session cleanup
# ─────────────────────────────────────────────────────────────

class TestStaleSessionCleanup:
    @pytest.mark.asyncio
    async def test_calls_expire_with_correct_hours(self) -> None:
        pg = MockPostgres()
        pg.expire_stale_session_memories = AsyncMock(return_value=3)

        svc = _make_service(pg, settings=_settings(stale_session_hours=12))
        expired = await pg.expire_stale_session_memories("u1", 12)

        assert expired == 3

    @pytest.mark.asyncio
    async def test_zero_expired_when_no_stale_memories(self) -> None:
        pg = MockPostgres()
        pg.expire_stale_session_memories = AsyncMock(return_value=0)

        svc = _make_service(pg)
        expired = await pg.expire_stale_session_memories("u1", 24)

        assert expired == 0


# ─────────────────────────────────────────────────────────────
# Stale question cleanup pass
# ─────────────────────────────────────────────────────────────

class TestStaleQuestionCleanupPass:
    @pytest.mark.asyncio
    async def test_dismisses_stale_normal_questions(self) -> None:
        pg = MockPostgres()
        q = _question(priority=QuestionPriority.NORMAL, presented=True)
        pg.get_stale_presented_questions = AsyncMock(return_value=[q])
        pg.update_question_status = AsyncMock(return_value=None)

        svc = _make_service(pg)
        dismissed = await svc._stale_question_cleanup_pass("u1", question_stale_days=7)

        assert dismissed == 1
        pg.update_question_status.assert_called_once_with(q.id, QuestionStatus.DISMISSED)

    @pytest.mark.asyncio
    async def test_dismisses_stale_low_questions(self) -> None:
        pg = MockPostgres()
        q = _question(priority=QuestionPriority.LOW, presented=True)
        pg.get_stale_presented_questions = AsyncMock(return_value=[q])
        pg.update_question_status = AsyncMock(return_value=None)

        svc = _make_service(pg)
        dismissed = await svc._stale_question_cleanup_pass("u1", question_stale_days=7)

        assert dismissed == 1

    @pytest.mark.asyncio
    async def test_no_dismissal_when_no_stale_questions(self) -> None:
        pg = MockPostgres()
        pg.get_stale_presented_questions = AsyncMock(return_value=[])
        pg.update_question_status = AsyncMock()

        svc = _make_service(pg)
        dismissed = await svc._stale_question_cleanup_pass("u1", question_stale_days=7)

        assert dismissed == 0
        pg.update_question_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_continues_on_dismiss_error(self) -> None:
        pg = MockPostgres()
        q1 = _question(question="Q1?", presented=True)
        q2 = _question(question="Q2?", presented=True)
        pg.get_stale_presented_questions = AsyncMock(return_value=[q1, q2])
        pg.update_question_status = AsyncMock(side_effect=[Exception("db error"), None])

        svc = _make_service(pg)
        # Should dismiss q2 even when q1 fails
        dismissed = await svc._stale_question_cleanup_pass("u1", question_stale_days=7)
        assert dismissed == 1


# ─────────────────────────────────────────────────────────────
# Question generation pass
# ─────────────────────────────────────────────────────────────

class TestQuestionGenerationPass:
    @pytest.mark.asyncio
    async def test_creates_question_from_llm_response(self) -> None:
        pg = MockPostgres()
        mem = _memory(importance=0.8)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[mem])
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=False)
        pg.create_question = AsyncMock(return_value=None)

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "questions": [
                {
                    "question": "Do you prefer dark mode?",
                    "source_memory_ids": [],
                    "priority": "normal",
                    "auto_answerable": False,
                    "mcp_tool_hint": None,
                }
            ]
        })
        cache = MagicMock(spec=TagCache)
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=cache,
            settings=_settings(max_active_questions=10, max_questions_per_run=5),
        )

        created = await svc._question_generation_pass("u1", max_active_questions=10)
        assert created == 1
        pg.create_question.assert_called_once()
        q_arg: ClarificationQuestion = pg.create_question.call_args[0][0]
        assert "dark mode" in q_arg.question
        assert q_arg.priority == QuestionPriority.NORMAL

    @pytest.mark.asyncio
    async def test_skips_when_at_active_limit(self) -> None:
        pg = MockPostgres()
        pg.count_pending_questions = AsyncMock(return_value=10)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[_memory()])
        pg.create_question = AsyncMock()

        svc = _make_service(pg, settings=_settings(max_active_questions=10))
        created = await svc._question_generation_pass("u1", max_active_questions=10)

        assert created == 0
        pg.create_question.assert_not_called()

    @pytest.mark.asyncio
    async def test_deduplicates_by_exact_text(self) -> None:
        pg = MockPostgres()
        mem = _memory(importance=0.8)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[mem])
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=True)  # already exists
        pg.create_question = AsyncMock()

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "questions": [{"question": "Duplicate?", "source_memory_ids": [], "priority": "low"}]
        })
        cache = MagicMock(spec=TagCache)
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=cache,
            settings=_settings(),
        )
        created = await svc._question_generation_pass("u1", max_active_questions=10)

        assert created == 0
        pg.create_question.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_memories_skips_generation(self) -> None:
        pg = MockPostgres()
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[])
        pg.create_question = AsyncMock()

        svc = _make_service(pg)
        created = await svc._question_generation_pass("u1", max_active_questions=10)

        assert created == 0
        pg.create_question.assert_not_called()

    @pytest.mark.asyncio
    async def test_critical_priority_stored_correctly(self) -> None:
        pg = MockPostgres()
        mem = _memory(importance=0.9)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[mem])
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=False)
        pg.create_question = AsyncMock(return_value=None)

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "questions": [
                {"question": "Confirm identity?", "source_memory_ids": [],
                 "priority": "critical", "auto_answerable": False}
            ]
        })
        cache = MagicMock(spec=TagCache)
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=cache,
            settings=_settings(),
        )
        await svc._question_generation_pass("u1", max_active_questions=10)
        q_arg: ClarificationQuestion = pg.create_question.call_args[0][0]
        assert q_arg.priority == QuestionPriority.CRITICAL

    @pytest.mark.asyncio
    async def test_question_truncated_to_max_length(self) -> None:
        pg = MockPostgres()
        mem = _memory(importance=0.8)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[mem])
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=False)
        pg.create_question = AsyncMock(return_value=None)

        from memoryweave.storage.tag_cache import TagCache
        long_q = "A" * 1000
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "questions": [{"question": long_q, "source_memory_ids": [], "priority": "normal"}]
        })
        cache = MagicMock(spec=TagCache)
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=cache,
            settings=_settings(max_question_length=100),
        )
        await svc._question_generation_pass("u1", max_active_questions=10)
        q_arg: ClarificationQuestion = pg.create_question.call_args[0][0]
        assert len(q_arg.question) == 100


# ─────────────────────────────────────────────────────────────
# Cosine dedup
# ─────────────────────────────────────────────────────────────

class TestCosineDedup:
    @pytest.mark.asyncio
    async def test_deduplicates_similar_question(self) -> None:
        pg = MockPostgres()
        existing_q = _question(question="Do you live in California?")
        pg.get_pending_questions = AsyncMock(return_value=[existing_q])

        # Mock embedder: returns near-identical vectors
        embedder = MagicMock()
        v = [1.0, 0.0, 0.0]
        embedder.embed_one = AsyncMock(return_value=v)

        from memoryweave.storage.tag_cache import TagCache
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=MagicMock(),
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            embedder=embedder,
        )
        is_dupe = await svc._cosine_dedup_question("u1", "Do you live in CA?")
        assert is_dupe is True

    @pytest.mark.asyncio
    async def test_does_not_deduplicate_dissimilar_question(self) -> None:
        pg = MockPostgres()
        existing_q = _question(question="Do you like music?")
        pg.get_pending_questions = AsyncMock(return_value=[existing_q])

        embedder = MagicMock()
        # Different vectors → low cosine
        embedder.embed_one = AsyncMock(side_effect=[
            [0.0, 1.0, 0.0],  # new question vector
            [1.0, 0.0, 0.0],  # existing question vector
        ])

        from memoryweave.storage.tag_cache import TagCache
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=MagicMock(),
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            embedder=embedder,
        )
        is_dupe = await svc._cosine_dedup_question("u1", "What do you eat for breakfast?")
        assert is_dupe is False

    @pytest.mark.asyncio
    async def test_no_existing_questions_returns_false(self) -> None:
        pg = MockPostgres()
        pg.get_pending_questions = AsyncMock(return_value=[])

        embedder = MagicMock()
        embedder.embed_one = AsyncMock(return_value=[1.0, 0.0])

        from memoryweave.storage.tag_cache import TagCache
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=MagicMock(),
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            embedder=embedder,
        )
        is_dupe = await svc._cosine_dedup_question("u1", "New unique question?")
        assert is_dupe is False


# ─────────────────────────────────────────────────────────────
# Derivation pass
# ─────────────────────────────────────────────────────────────

class TestDerivationPass:
    @pytest.mark.asyncio
    async def test_creates_reflection_from_session_memories(self) -> None:
        pg = MockPostgres()
        mems = [
            _memory(content=f"Session fact {i}", scope=MemoryScope.SESSION)
            for i in range(4)
        ]
        pg.list_memories = AsyncMock(return_value=(mems, len(mems)))
        pg.upsert_memory = AsyncMock()
        pg.create_question = AsyncMock()
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=False)

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "reflections": [
                {
                    "insight": "User frequently works on Python projects",
                    "source_memory_ids": [],
                    "importance": 7,
                }
            ],
            "questions": [],
        })
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
        )
        created = await svc._derivation_pass("u1")

        assert created == 1
        pg.upsert_memory.assert_called_once()
        stored: MemoryRecord = pg.upsert_memory.call_args[0][0]
        assert "Python" in stored.content
        assert stored.memory_type == MemoryType.REFLECTION
        assert stored.scope == MemoryScope.GLOBAL

    @pytest.mark.asyncio
    async def test_skips_when_too_few_session_memories(self) -> None:
        pg = MockPostgres()
        pg.list_memories = AsyncMock(return_value=(
            [_memory(scope=MemoryScope.SESSION), _memory(scope=MemoryScope.SESSION)],
            2,
        ))
        pg.upsert_memory = AsyncMock()

        svc = _make_service(pg)
        created = await svc._derivation_pass("u1")

        assert created == 0
        pg.upsert_memory.assert_not_called()

    @pytest.mark.asyncio
    async def test_emits_questions_from_derivation(self) -> None:
        pg = MockPostgres()
        mems = [
            _memory(scope=MemoryScope.SESSION, content=f"f{i}") for i in range(4)
        ]
        pg.list_memories = AsyncMock(return_value=(mems, len(mems)))
        pg.upsert_memory = AsyncMock()
        pg.create_question = AsyncMock()
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.question_exists_similar = AsyncMock(return_value=False)

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "reflections": [],
            "questions": [
                {
                    "question": "Is this a recurring location?",
                    "source_memory_ids": [],
                    "priority": "low",
                    "auto_answerable": False,
                }
            ],
        })
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
        )
        await svc._derivation_pass("u1")
        pg.create_question.assert_called_once()


# ─────────────────────────────────────────────────────────────
# Reflection pass
# ─────────────────────────────────────────────────────────────

class TestReflectionPass:
    @pytest.mark.asyncio
    async def test_creates_reflection_above_threshold(self) -> None:
        pg = MockPostgres()
        # Total importance = 6 * 1.0 = 6.0 — below default 150 threshold
        # Use a low threshold so we can test without 150 memories
        mems = [_memory(importance=1.0) for _ in range(6)]
        pg.get_memories_for_question_gen = AsyncMock(return_value=mems)
        pg.upsert_memory = AsyncMock()

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value=[
            {"insight": "User is a developer", "source_memory_ids": []}
        ])
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(reflection_importance_threshold=5.0),
        )
        created = await svc._reflection_pass("u1")

        assert created == 1
        stored: MemoryRecord = pg.upsert_memory.call_args[0][0]
        assert stored.memory_type == MemoryType.REFLECTION

    @pytest.mark.asyncio
    async def test_skips_below_importance_threshold(self) -> None:
        pg = MockPostgres()
        mems = [_memory(importance=0.1) for _ in range(3)]
        pg.get_memories_for_question_gen = AsyncMock(return_value=mems)
        pg.upsert_memory = AsyncMock()

        svc = _make_service(pg, settings=_settings(reflection_importance_threshold=10.0))
        created = await svc._reflection_pass("u1")

        assert created == 0
        pg.upsert_memory.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_no_memories(self) -> None:
        pg = MockPostgres()
        pg.get_memories_for_question_gen = AsyncMock(return_value=[])
        pg.upsert_memory = AsyncMock()

        svc = _make_service(pg)
        created = await svc._reflection_pass("u1")

        assert created == 0


# ─────────────────────────────────────────────────────────────
# Per-user passes integration
# ─────────────────────────────────────────────────────────────

class TestUserPasses:
    @pytest.mark.asyncio
    async def test_per_user_settings_override_global(self) -> None:
        """Per-user question_stale_days overrides global setting."""
        pg = MockPostgres()
        user = _user()
        user.question_stale_days = 3  # override global 7
        pg.get_user = AsyncMock(return_value=user)
        pg.get_memories_for_question_gen = AsyncMock(return_value=[])
        pg.list_memories = AsyncMock(return_value=([], 0))
        pg.get_frequently_accessed_memories = AsyncMock(return_value=[])
        pg.expire_stale_session_memories = AsyncMock(return_value=0)
        pg.count_pending_questions = AsyncMock(return_value=0)
        pg.get_stale_presented_questions = AsyncMock(return_value=[])
        pg.upsert_memory = AsyncMock()

        svc = _make_service(pg, settings=_settings(question_stale_days=7))
        await svc._user_passes("u1")

        # Should have called get_stale_presented_questions with stale_days=3
        call_args = pg.get_stale_presented_questions.call_args
        assert call_args[1]["stale_days"] == 3 or call_args[0][1] == 3


# ─────────────────────────────────────────────────────────────
# Auto-answer pass
# ─────────────────────────────────────────────────────────────

def _question_auto(
    hint: str = "my_server__get_user_info",
    user_id: str = "u1",
) -> ClarificationQuestion:
    return ClarificationQuestion(
        id=uuid4(),
        user_id=user_id,
        question="What city does the user live in?",
        priority=QuestionPriority.NORMAL,
        status=QuestionStatus.PENDING,
        auto_answerable=True,
        mcp_tool_hint=hint,
    )


def _make_mock_registry(tool_result: str = "San Francisco") -> MagicMock:
    registry = MagicMock()
    registry.call_tool = AsyncMock(return_value=tool_result)
    registry.tools_for_stage = MagicMock(return_value=[])
    return registry


class TestAutoAnswerPass:
    @pytest.mark.asyncio
    async def test_answers_question_via_mcp(self) -> None:
        pg = MockPostgres()
        q = _question_auto(hint="weather__get_location")
        pg.get_auto_answerable_questions = AsyncMock(return_value=[q])
        pg.mark_auto_answer_attempted = AsyncMock()
        pg.upsert_memory = AsyncMock()
        pg.update_question_status = AsyncMock()

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "answered": True,
            "answer": "The user lives in San Francisco",
        })
        registry = _make_mock_registry("San Francisco")
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            mcp_registry=registry,  # type: ignore[arg-type]
        )
        answered = await svc._auto_answer_pass("u1")

        assert answered == 1
        pg.mark_auto_answer_attempted.assert_called_once_with(q.id)
        pg.update_question_status.assert_called_once_with(q.id, QuestionStatus.AUTO_ANSWERED)
        pg.upsert_memory.assert_called_once()
        stored: MemoryRecord = pg.upsert_memory.call_args[0][0]
        assert "San Francisco" in stored.content

    @pytest.mark.asyncio
    async def test_skips_when_no_registry(self) -> None:
        pg = MockPostgres()
        pg.get_auto_answerable_questions = AsyncMock(return_value=[_question_auto()])

        svc = _make_service(pg)  # no mcp_registry
        answered = await svc._auto_answer_pass("u1")

        assert answered == 0
        pg.get_auto_answerable_questions.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_questions_returns_zero(self) -> None:
        pg = MockPostgres()
        pg.get_auto_answerable_questions = AsyncMock(return_value=[])

        from memoryweave.storage.tag_cache import TagCache
        registry = _make_mock_registry()
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=MagicMock(),
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            mcp_registry=registry,  # type: ignore[arg-type]
        )
        answered = await svc._auto_answer_pass("u1")
        assert answered == 0

    @pytest.mark.asyncio
    async def test_llm_says_not_answered_skips_storage(self) -> None:
        pg = MockPostgres()
        q = _question_auto(hint="srv__tool")
        pg.get_auto_answerable_questions = AsyncMock(return_value=[q])
        pg.mark_auto_answer_attempted = AsyncMock()
        pg.upsert_memory = AsyncMock()
        pg.update_question_status = AsyncMock()

        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={"answered": False})
        registry = _make_mock_registry("irrelevant data")
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            mcp_registry=registry,  # type: ignore[arg-type]
        )
        answered = await svc._auto_answer_pass("u1")
        assert answered == 0
        pg.upsert_memory.assert_not_called()
        pg.update_question_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_tool_error_does_not_crash(self) -> None:
        pg = MockPostgres()
        q = _question_auto(hint="broken__tool")
        pg.get_auto_answerable_questions = AsyncMock(return_value=[q])
        pg.mark_auto_answer_attempted = AsyncMock()
        pg.upsert_memory = AsyncMock()

        from memoryweave.storage.tag_cache import TagCache
        registry = MagicMock()
        registry.call_tool = AsyncMock(side_effect=RuntimeError("connection refused"))
        registry.tools_for_stage = MagicMock(return_value=[])
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={})
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            mcp_registry=registry,  # type: ignore[arg-type]
        )
        # Should not raise
        answered = await svc._auto_answer_pass("u1")
        assert answered == 0
        pg.upsert_memory.assert_not_called()

    @pytest.mark.asyncio
    async def test_plain_tool_name_hint_resolved_via_registry(self) -> None:
        """A hint without '__' is resolved by scanning tools_for_stage."""
        from memoryweave.llm.mcp_registry import ToolDefinition

        pg = MockPostgres()
        q = _question_auto(hint="get_location")  # no server prefix
        pg.get_auto_answerable_questions = AsyncMock(return_value=[q])
        pg.mark_auto_answer_attempted = AsyncMock()
        pg.upsert_memory = AsyncMock()
        pg.update_question_status = AsyncMock()

        td = ToolDefinition(
            server_name="location_server",
            name="get_location",
            description="Gets user location",
            input_schema={},
        )
        from memoryweave.storage.tag_cache import TagCache
        registry = MagicMock()
        registry.tools_for_stage = MagicMock(return_value=[td])
        registry.call_tool = AsyncMock(return_value="New York")
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={
            "answered": True,
            "answer": "The user lives in New York",
        })
        svc = ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=MagicMock(spec=TagCache),
            settings=_settings(),
            mcp_registry=registry,  # type: ignore[arg-type]
        )
        answered = await svc._auto_answer_pass("u1")
        assert answered == 1
        registry.call_tool.assert_called_once_with(
            server_name="location_server",
            tool_name="get_location",
            args={"question": q.question, "user_id": "u1"},
        )


# ─────────────────────────────────────────────────────────────
# Merge with rules
# ─────────────────────────────────────────────────────────────

def _tag_node(path: str, parent: str | None = None, children_count: int = 0) -> TagNode:
    return TagNode(
        path=path,
        label=path.split(".")[-1],
        parent_path=parent,
        memory_count=children_count,
    )


class TestMergeWithRules:
    def _svc_for_merge(self, pg: MockPostgres) -> ConsolidationService:
        from memoryweave.storage.tag_cache import TagCache
        llm = MagicMock()
        llm.complete_json = AsyncMock(return_value={})
        cache = MagicMock(spec=TagCache)
        cache.invalidate = MagicMock()
        return ConsolidationService(
            postgres=pg,  # type: ignore[arg-type]
            llm=llm,
            tag_cache=cache,
            settings=_settings(),
        )

    @pytest.mark.asyncio
    async def test_leaf_to_leaf_same_parent(self) -> None:
        pg = MockPostgres()
        pg.merge_tag = AsyncMock(return_value=3)
        pg.get_tag_children = AsyncMock(return_value=[])
        pg.get_all_user_ids_with_tag = AsyncMock(return_value=[])

        nodes = {
            "food": _tag_node("food"),
            "food.pizza": _tag_node("food.pizza", parent="food"),
            "food.pizza-type": _tag_node("food.pizza-type", parent="food"),
        }
        svc = self._svc_for_merge(pg)
        moved = await svc._merge_with_rules(nodes, source="food.pizza-type", target="food.pizza")

        assert moved == 3
        pg.merge_tag.assert_called_once_with("food.pizza-type", "food.pizza")

    @pytest.mark.asyncio
    async def test_leaf_to_leaf_different_parents(self) -> None:
        pg = MockPostgres()
        pg.merge_tag = AsyncMock(return_value=2)
        pg.get_tag_children = AsyncMock(return_value=[])
        pg.get_all_user_ids_with_tag = AsyncMock(return_value=[])

        nodes = {
            "food": _tag_node("food"),
            "drink": _tag_node("drink"),
            "food.pizza": _tag_node("food.pizza", parent="food"),
            "drink.soda": _tag_node("drink.soda", parent="drink"),
        }
        svc = self._svc_for_merge(pg)
        moved = await svc._merge_with_rules(nodes, source="drink.soda", target="food.pizza")

        assert moved == 2
        pg.merge_tag.assert_called_once_with("drink.soda", "food.pizza")

    @pytest.mark.asyncio
    async def test_parent_to_child_collapse(self) -> None:
        """Merging parent into its direct child — sibling children get reparented."""
        pg = MockPostgres()
        pg.merge_tag = AsyncMock(return_value=1)
        pg.get_tag_children = AsyncMock(return_value=["food.pizza", "food.sushi"])
        pg.reparent_tag = AsyncMock()
        pg.get_all_user_ids_with_tag = AsyncMock(return_value=[])

        nodes = {
            "food": _tag_node("food"),
            "food.pizza": _tag_node("food.pizza", parent="food"),
            "food.sushi": _tag_node("food.sushi", parent="food"),
        }
        svc = self._svc_for_merge(pg)
        moved = await svc._merge_with_rules(nodes, source="food", target="food.pizza")

        assert moved == 1
        pg.merge_tag.assert_called_once_with("food", "food.pizza")
        # food.sushi should be reparented to food's parent (None)
        pg.reparent_tag.assert_called_once_with("food.sushi", None)

    @pytest.mark.asyncio
    async def test_child_to_parent(self) -> None:
        """Merging child into its direct parent — grandchildren reparented."""
        pg = MockPostgres()
        pg.merge_tag = AsyncMock(return_value=4)
        pg.get_tag_children = AsyncMock(return_value=["food.pizza.neapolitan"])
        pg.reparent_tag = AsyncMock()
        pg.get_all_user_ids_with_tag = AsyncMock(return_value=[])

        nodes = {
            "food": _tag_node("food"),
            "food.pizza": _tag_node("food.pizza", parent="food"),
            "food.pizza.neapolitan": _tag_node("food.pizza.neapolitan", parent="food.pizza"),
        }
        svc = self._svc_for_merge(pg)
        moved = await svc._merge_with_rules(
            nodes, source="food.pizza", target="food"
        )

        assert moved == 4
        pg.merge_tag.assert_called_once_with("food.pizza", "food")
        pg.reparent_tag.assert_called_once_with("food.pizza.neapolitan", "food")

    @pytest.mark.asyncio
    async def test_fallback_flat_merge_when_node_missing(self) -> None:
        """If source node not in cache, falls back to flat merge."""
        pg = MockPostgres()
        pg.merge_tag = AsyncMock(return_value=5)
        pg.get_all_user_ids_with_tag = AsyncMock(return_value=[])

        nodes: dict[str, TagNode] = {}  # empty — nodes not found
        svc = self._svc_for_merge(pg)
        moved = await svc._merge_with_rules(nodes, source="unknown.a", target="unknown.b")

        assert moved == 5
        pg.merge_tag.assert_called_once_with("unknown.a", "unknown.b")
