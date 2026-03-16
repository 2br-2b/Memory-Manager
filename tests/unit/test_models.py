"""
Unit tests for models, enums, and Pydantic coercion.
No external services needed.
"""
from __future__ import annotations

import pytest
from datetime import datetime, timezone
from uuid import uuid4

from memoryweave.models import (
    ClarificationQuestion,
    ContradictionStrategy,
    EpistemologicalStatus,
    IngestTurnRequest,
    MemoryCategory,
    MemoryRecord,
    MemoryScope,
    MemoryType,
    QuestionPriority,
    QuestionStatus,
    SourceType,
    User,
)


# ─────────────────────────────────────────────────────────────
# Enum string values
# ─────────────────────────────────────────────────────────────

class TestEnumValues:
    def test_memory_type_values(self):
        assert MemoryType.EPISODIC == "episodic"
        assert MemoryType.SEMANTIC == "semantic"
        assert MemoryType.REFLECTION == "reflection"

    def test_epistemological_status_values(self):
        assert EpistemologicalStatus.FACT == "fact"
        assert EpistemologicalStatus.OPINION == "opinion"
        assert EpistemologicalStatus.BELIEF == "belief"
        assert EpistemologicalStatus.PREFERENCE == "preference"
        assert EpistemologicalStatus.HYPOTHESIS == "hypothesis"
        assert EpistemologicalStatus.INTENTION == "intention"

    def test_memory_category_no_belief_value(self):
        """MemoryCategory.BELIEF was renamed to VALUE to avoid confusion with EpistemologicalStatus."""
        values = {m.value for m in MemoryCategory}
        assert "value" in values
        assert "belief" not in values

    def test_memory_scope_values(self):
        assert MemoryScope.GLOBAL == "global"
        assert MemoryScope.SESSION == "session"

    def test_source_type_values(self):
        assert SourceType.CONVERSATION == "conversation"
        assert SourceType.MCP_TOOL == "mcp_tool"
        assert SourceType.WEB == "web"

    def test_contradiction_strategy_values(self):
        assert ContradictionStrategy.INVALIDATE_OLD == "invalidate_old"
        assert ContradictionStrategy.FLAG_CONFLICT == "flag_conflict"
        assert ContradictionStrategy.KEEP_BOTH == "keep_both"

    def test_question_priority_values(self):
        assert QuestionPriority.CRITICAL == "critical"
        assert QuestionPriority.NORMAL == "normal"
        assert QuestionPriority.LOW == "low"


# ─────────────────────────────────────────────────────────────
# MemoryRecord construction and defaults
# ─────────────────────────────────────────────────────────────

def _make_memory(**kwargs) -> MemoryRecord:
    defaults = dict(
        user_id="test-user",
        memory_type=MemoryType.SEMANTIC,
        content="The user lives in Boston",
        t_valid_start=datetime.now(timezone.utc),
    )
    defaults.update(kwargs)
    return MemoryRecord(**defaults)


class TestMemoryRecord:
    def test_default_epistemological_status(self):
        m = _make_memory()
        assert m.epistemological_status == EpistemologicalStatus.FACT

    def test_default_memory_category(self):
        m = _make_memory()
        assert m.memory_category == MemoryCategory.UNCATEGORIZED

    def test_default_scope(self):
        m = _make_memory()
        assert m.scope == MemoryScope.GLOBAL

    def test_default_source_type(self):
        m = _make_memory()
        assert m.source_type == SourceType.CONVERSATION

    def test_default_not_pinned(self):
        m = _make_memory()
        assert m.pinned is False

    def test_string_coercion_memory_type(self):
        """Pydantic should coerce string 'semantic' to MemoryType.SEMANTIC."""
        m = MemoryRecord(
            user_id="u",
            memory_type="semantic",  # type: ignore[arg-type]
            content="test",
            t_valid_start=datetime.now(timezone.utc),
        )
        assert m.memory_type == MemoryType.SEMANTIC

    def test_string_coercion_epistemological_status(self):
        m = _make_memory(epistemological_status="opinion")  # type: ignore[arg-type]
        assert m.epistemological_status == EpistemologicalStatus.OPINION

    def test_opinion_memory(self):
        m = _make_memory(
            epistemological_status=EpistemologicalStatus.OPINION,
            memory_category=MemoryCategory.TRAIT,
        )
        assert m.epistemological_status == EpistemologicalStatus.OPINION
        assert m.memory_category == MemoryCategory.TRAIT

    def test_identity_memory_can_be_pinned(self):
        m = _make_memory(
            memory_category=MemoryCategory.IDENTITY,
            pinned=True,
            importance=0.9,
        )
        assert m.pinned is True
        assert m.memory_category == MemoryCategory.IDENTITY

    def test_session_scoped_memory(self):
        m = _make_memory(scope=MemoryScope.SESSION)
        assert m.scope == MemoryScope.SESSION

    def test_mcp_source(self):
        m = _make_memory(
            source_type=SourceType.MCP_TOOL,
            source_mcp_tool="brave-search",
        )
        assert m.source_type == SourceType.MCP_TOOL
        assert m.source_mcp_tool == "brave-search"

    def test_importance_clamped(self):
        with pytest.raises(Exception):
            _make_memory(importance=1.5)

    def test_is_valid_defaults_true(self):
        m = _make_memory()
        assert m.is_valid is True

    def test_source_memory_ids_default_empty(self):
        m = _make_memory()
        assert m.source_memory_ids == []

    def test_contradicts_default_empty(self):
        m = _make_memory()
        assert m.contradicts == []


# ─────────────────────────────────────────────────────────────
# IngestTurnRequest — optional turn_index
# ─────────────────────────────────────────────────────────────

class TestIngestTurnRequest:
    def test_turn_index_optional(self):
        req = IngestTurnRequest(
            user_id="u",
            session_id="s",
            role="user",
            content="Hello",
        )
        assert req.turn_index is None

    def test_turn_index_can_be_set(self):
        req = IngestTurnRequest(
            user_id="u",
            session_id="s",
            turn_index=5,
            role="user",
            content="Hello",
        )
        assert req.turn_index == 5

    def test_timestamp_optional(self):
        req = IngestTurnRequest(
            user_id="u",
            session_id="s",
            role="user",
            content="Hello",
        )
        assert req.timestamp is None


# ─────────────────────────────────────────────────────────────
# User model
# ─────────────────────────────────────────────────────────────

class TestUser:
    def test_default_counters_zero(self):
        u = User(external_id="test-user")
        assert u.total_turns_ingested == 0
        assert u.total_bytes_ingested == 0
        assert u.total_memories_stored == 0

    def test_per_user_settings_default_none(self):
        u = User(external_id="test-user")
        assert u.max_active_questions is None
        assert u.question_stale_days is None
        assert u.max_question_length is None

    def test_external_id_required(self):
        with pytest.raises(Exception):
            User()  # type: ignore[call-arg]


# ─────────────────────────────────────────────────────────────
# ClarificationQuestion model
# ─────────────────────────────────────────────────────────────

class TestClarificationQuestion:
    def test_defaults(self):
        q = ClarificationQuestion(user_id="u", question="What is your name?")
        assert q.priority == QuestionPriority.NORMAL
        assert q.status == QuestionStatus.PENDING
        assert q.presented_to_user is False
        assert q.auto_answerable is False
        assert q.answer is None

    def test_critical_priority(self):
        q = ClarificationQuestion(
            user_id="u",
            question="Is this correct?",
            priority=QuestionPriority.CRITICAL,
        )
        assert q.priority == QuestionPriority.CRITICAL

    def test_source_memory_ids_default_empty(self):
        q = ClarificationQuestion(user_id="u", question="?")
        assert q.source_memory_ids == []
