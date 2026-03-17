"""
Unit tests for MCP server tool implementations.
No external services needed — all storage/service calls are mocked.
"""
from __future__ import annotations

import pytest
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from unittest.mock import AsyncMock
from uuid import uuid4

from memoryweave.mcp.server import (
    AppContext,
    dispatch,
    list_tools,
    tool_memory_context,
    tool_memory_get,
    tool_memory_get_questions,
    tool_memory_retrieve,
    tool_memory_search_tags,
    tool_memory_set_pin,
    tool_memory_store,
    tool_remember_turn,
    tool_tag_create,
    tool_tag_merge,
    tool_tag_rename,
)
from memoryweave.models import (
    ClarificationQuestion,
    IngestionJob,
    MemoryRecord,
    MemoryScope,
    MemoryType,
    QuestionPriority,
    RetrieveResponse,
    TagNode,
    TagTree,
)


# ─────────────────────────────────────────────────────────────
# Typed mock stubs
# ─────────────────────────────────────────────────────────────

@dataclass
class MockPostgres:
    list_memories: AsyncMock = field(default_factory=AsyncMock)
    get_memory: AsyncMock = field(default_factory=AsyncMock)
    get_memory_history: AsyncMock = field(default_factory=AsyncMock)
    patch_memory: AsyncMock = field(default_factory=AsyncMock)
    get_pending_questions: AsyncMock = field(default_factory=AsyncMock)
    mark_question_presented: AsyncMock = field(default_factory=AsyncMock)
    load_full_tag_tree: AsyncMock = field(default_factory=AsyncMock)
    get_tag_node: AsyncMock = field(default_factory=AsyncMock)
    create_tag: AsyncMock = field(default_factory=AsyncMock)
    merge_tag: AsyncMock = field(default_factory=AsyncMock)
    update_tag: AsyncMock = field(default_factory=AsyncMock)


@dataclass
class MockIngestionService:
    enqueue_turn: AsyncMock = field(default_factory=AsyncMock)


@dataclass
class MockRetrievalService:
    retrieve: AsyncMock = field(default_factory=AsyncMock)


@dataclass
class MockAppContext:
    postgres: MockPostgres
    ingestion_service: MockIngestionService
    retrieval_service: MockRetrievalService

    def as_ctx(self) -> AppContext:
        ctx = AppContext()
        ctx.postgres = self.postgres  # type: ignore[assignment]
        ctx.ingestion_service = self.ingestion_service  # type: ignore[assignment]
        ctx.retrieval_service = self.retrieval_service  # type: ignore[assignment]
        return ctx


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _make_memory(
    content: str = "The user lives in Boston",
    pinned: bool = False,
    importance: float = 0.7,
    scope: MemoryScope = MemoryScope.GLOBAL,
    session_id: str | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        id=uuid4(),
        user_id="test-user",
        memory_type=MemoryType.SEMANTIC,
        content=content,
        t_valid_start=datetime.now(timezone.utc),
        pinned=pinned,
        importance=importance,
        scope=scope,
        session_id=session_id,
        qdrant_id=uuid4(),
    )


def _make_job(
    status: Literal["queued", "processing", "done", "failed", "partial"] = "queued",
) -> IngestionJob:
    return IngestionJob(
        id=uuid4(),
        user_id="test-user",
        status=status,
        payload={},
    )


def _make_mocks(
    *,
    memories: list[MemoryRecord] | None = None,
    questions: list[ClarificationQuestion] | None = None,
    tag_tree: TagTree | None = None,
    job: IngestionJob | None = None,
    retrieve_block: str = "Relevant memories:\n- User lives in Boston",
    memory: MemoryRecord | None = None,
    tag_node: dict[str, Any] | None = None,
) -> MockAppContext:
    memories = memories or []
    questions = questions or []

    if tag_tree is None:
        tag_tree = TagTree(
            nodes={
                "user": TagNode(
                    path="user", label="user", parent_path=None,
                    description="User information", depth=0,
                    memory_count=5, is_deprecated=False,
                ),
                "user.preferences": TagNode(
                    path="user.preferences", label="preferences",
                    parent_path="user", description="Likes and dislikes", depth=1,
                    memory_count=3, is_deprecated=False,
                ),
                "projects": TagNode(
                    path="projects", label="projects", parent_path=None,
                    description="Projects the user works on", depth=0,
                    memory_count=2, is_deprecated=False,
                ),
            },
            roots=["user", "projects"],
        )

    if job is None:
        job = _make_job()

    pg = MockPostgres(
        list_memories=AsyncMock(return_value=(memories, len(memories))),
        get_memory=AsyncMock(return_value=memory),
        get_memory_history=AsyncMock(return_value=[memory] if memory else []),
        patch_memory=AsyncMock(return_value=memory),
        get_pending_questions=AsyncMock(return_value=questions),
        mark_question_presented=AsyncMock(return_value=None),
        load_full_tag_tree=AsyncMock(return_value=tag_tree),
        get_tag_node=AsyncMock(return_value=tag_node),
        create_tag=AsyncMock(return_value={"path": "test.tag", "description": "Test"}),
        merge_tag=AsyncMock(return_value=4),
        update_tag=AsyncMock(return_value={"path": "user", "description": "Updated"}),
    )
    ing = MockIngestionService(enqueue_turn=AsyncMock(return_value=job))
    ret = MockRetrievalService(
        retrieve=AsyncMock(
            return_value=RetrieveResponse(
                memories=[],
                context_block=retrieve_block,
                retrieval_meta={"latency_ms": 5},
            )
        )
    )
    return MockAppContext(postgres=pg, ingestion_service=ing, retrieval_service=ret)


def _make_ctx(
    *,
    memories: list[MemoryRecord] | None = None,
    questions: list[ClarificationQuestion] | None = None,
    tag_tree: TagTree | None = None,
    job: IngestionJob | None = None,
    retrieve_block: str = "Relevant memories:\n- User lives in Boston",
    memory: MemoryRecord | None = None,
    tag_node: dict[str, Any] | None = None,
) -> MockAppContext:
    return _make_mocks(
        memories=memories,
        questions=questions,
        tag_tree=tag_tree,
        job=job,
        retrieve_block=retrieve_block,
        memory=memory,
        tag_node=tag_node,
    )


# ─────────────────────────────────────────────────────────────
# Tool list
# ─────────────────────────────────────────────────────────────

class TestListTools:
    @pytest.mark.asyncio
    async def test_returns_14_tools(self) -> None:
        tools = await list_tools()
        assert len(tools) == 14

    @pytest.mark.asyncio
    async def test_all_expected_tool_names_present(self) -> None:
        tools = await list_tools()
        names = {t.name for t in tools}
        assert names == {
            "remember_turn",
            "memory_retrieve",
            "memory_store",
            "memory_context",
            "memory_get",
            "memory_pin",
            "memory_unpin",
            "memory_get_questions",
            "conversation_search",
            "memory_search_tags",
            "memory_list_tags",
            "tag_create",
            "tag_merge",
            "tag_rename",
        }

    @pytest.mark.asyncio
    async def test_every_tool_has_description(self) -> None:
        tools = await list_tools()
        for tool in tools:
            assert tool.description, f"{tool.name} has no description"

    @pytest.mark.asyncio
    async def test_every_tool_has_input_schema(self) -> None:
        tools = await list_tools()
        for tool in tools:
            assert tool.inputSchema, f"{tool.name} has no inputSchema"

    @pytest.mark.asyncio
    async def test_required_fields_declared(self) -> None:
        tools = await list_tools()
        schema_by_name = {t.name: t.inputSchema for t in tools}

        assert "user_id" in schema_by_name["remember_turn"]["required"]
        assert "content" in schema_by_name["memory_store"]["required"]
        assert "query" in schema_by_name["memory_retrieve"]["required"]
        assert "memory_id" in schema_by_name["memory_get"]["required"]
        assert "path" in schema_by_name["tag_create"]["required"]


# ─────────────────────────────────────────────────────────────
# Dispatch routing
# ─────────────────────────────────────────────────────────────

class TestDispatch:
    @pytest.mark.asyncio
    async def test_unknown_tool_raises(self) -> None:
        mocks = _make_ctx()
        with pytest.raises(ValueError, match="Unknown tool"):
            await dispatch("nonexistent_tool", {}, mocks.as_ctx())

    @pytest.mark.asyncio
    async def test_remember_turn_routed(self) -> None:
        mocks = _make_ctx()
        result = await dispatch(
            "remember_turn",
            {"user_id": "u", "session_id": "s", "role": "user", "content": "Hello"},
            mocks.as_ctx(),
        )
        assert "job_id" in result
        mocks.ingestion_service.enqueue_turn.assert_called_once()

    @pytest.mark.asyncio
    async def test_memory_retrieve_routed(self) -> None:
        mocks = _make_ctx()
        result = await dispatch(
            "memory_retrieve",
            {"user_id": "u", "query": "What does the user like?"},
            mocks.as_ctx(),
        )
        mocks.retrieval_service.retrieve.assert_called_once()
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_tag_create_routed(self) -> None:
        mocks = _make_ctx(tag_node={"path": "user", "description": "User info"})
        result = await dispatch(
            "tag_create",
            {"path": "user.new-leaf", "description": "A new leaf"},
            mocks.as_ctx(),
        )
        assert "user.new-leaf" in result or "created" in result.lower()


# ─────────────────────────────────────────────────────────────
# remember_turn
# ─────────────────────────────────────────────────────────────

class TestRememberTurn:
    @pytest.mark.asyncio
    async def test_returns_job_id(self) -> None:
        job = _make_job()
        mocks = _make_ctx(job=job)
        result = await tool_remember_turn(
            {"user_id": "u", "session_id": "s", "role": "user", "content": "Hi"},
            mocks.as_ctx(),
        )
        assert str(job.id) in result

    @pytest.mark.asyncio
    async def test_skipped_turn_reported(self) -> None:
        job = _make_job(status="done")
        mocks = _make_ctx(job=job)
        result = await tool_remember_turn(
            {"user_id": "u", "session_id": "s", "role": "user", "content": "ok"},
            mocks.as_ctx(),
        )
        assert "skipped" in result.lower()

    @pytest.mark.asyncio
    async def test_source_mcp_tool_passed_through(self) -> None:
        mocks = _make_ctx()
        await tool_remember_turn(
            {
                "user_id": "u", "session_id": "s", "role": "user",
                "content": "Search results...",
                "source_mcp_tool": "brave_search",
            },
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert call_args.source_mcp_tool == "brave_search"

    @pytest.mark.asyncio
    async def test_optional_turn_index_passed(self) -> None:
        mocks = _make_ctx()
        await tool_remember_turn(
            {"user_id": "u", "session_id": "s", "role": "user", "content": "Hi", "turn_index": 7},
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert call_args.turn_index == 7


# ─────────────────────────────────────────────────────────────
# memory_retrieve
# ─────────────────────────────────────────────────────────────

class TestMemoryRetrieve:
    @pytest.mark.asyncio
    async def test_returns_context_block(self) -> None:
        mocks = _make_ctx(retrieve_block="User lives in Boston.")
        result = await tool_memory_retrieve(
            {"user_id": "u", "query": "Where does the user live?"},
            mocks.as_ctx(),
        )
        assert "User lives in Boston" in result

    @pytest.mark.asyncio
    async def test_passes_tags_as_filter(self) -> None:
        mocks = _make_ctx()
        await tool_memory_retrieve(
            {"user_id": "u", "query": "food", "tags": ["user.preferences.food"]},
            mocks.as_ctx(),
        )
        call_kwargs = mocks.retrieval_service.retrieve.call_args[1]
        filters = call_kwargs.get("filters")
        assert filters is not None
        assert "user.preferences.food" in filters.tags

    @pytest.mark.asyncio
    async def test_session_context_prepended_to_block(self) -> None:
        mocks = _make_ctx(retrieve_block="Memories here.")
        result = await tool_memory_retrieve(
            {"user_id": "u", "query": "test", "session_id": "sess-1", "system_context": "claude-code"},
            mocks.as_ctx(),
        )
        assert "sess-1" in result
        assert "claude-code" in result

    @pytest.mark.asyncio
    async def test_no_tags_means_no_filter(self) -> None:
        mocks = _make_ctx()
        await tool_memory_retrieve({"user_id": "u", "query": "test"}, mocks.as_ctx())
        call_kwargs = mocks.retrieval_service.retrieve.call_args[1]
        assert call_kwargs.get("filters") is None


# ─────────────────────────────────────────────────────────────
# memory_store
# ─────────────────────────────────────────────────────────────

class TestMemoryStore:
    @pytest.mark.asyncio
    async def test_returns_job_id(self) -> None:
        job = _make_job()
        mocks = _make_ctx(job=job)
        result = await tool_memory_store(
            {"user_id": "u", "content": "User prefers dark mode"},
            mocks.as_ctx(),
        )
        assert str(job.id) in result

    @pytest.mark.asyncio
    async def test_pinned_fact_prefixed(self) -> None:
        mocks = _make_ctx()
        await tool_memory_store(
            {"user_id": "u", "content": "User is Alex", "pinned": True},
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert "REMEMBER" in call_args.content

    @pytest.mark.asyncio
    async def test_opinion_prefixed(self) -> None:
        mocks = _make_ctx()
        await tool_memory_store(
            {"user_id": "u", "content": "User thinks Go is ugly", "is_opinion": True},
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert "OPINION" in call_args.content or "BELIEF" in call_args.content

    @pytest.mark.asyncio
    async def test_high_importance_prefixed(self) -> None:
        mocks = _make_ctx()
        await tool_memory_store(
            {"user_id": "u", "content": "Critical info", "importance": 0.9},
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert "IMPORTANT" in call_args.content

    @pytest.mark.asyncio
    async def test_plain_fact_not_prefixed(self) -> None:
        mocks = _make_ctx()
        await tool_memory_store(
            {"user_id": "u", "content": "User lives in Boston", "importance": 0.5},
            mocks.as_ctx(),
        )
        call_args = mocks.ingestion_service.enqueue_turn.call_args[0][0]
        assert call_args.content == "User lives in Boston"


# ─────────────────────────────────────────────────────────────
# memory_context
# ─────────────────────────────────────────────────────────────

class TestMemoryContext:
    @pytest.mark.asyncio
    async def test_includes_pinned_memory(self) -> None:
        pinned = _make_memory("User is Alex", pinned=True, importance=0.9)
        mocks = _make_ctx(memories=[pinned])
        result = await tool_memory_context({"user_id": "u"}, mocks.as_ctx())
        assert "User is Alex" in result
        assert "Pinned" in result

    @pytest.mark.asyncio
    async def test_high_importance_non_pinned_in_recent(self) -> None:
        m = _make_memory("User likes hiking", importance=0.8)
        mocks = _make_ctx(memories=[m])
        result = await tool_memory_context({"user_id": "u"}, mocks.as_ctx())
        assert "User likes hiking" in result

    @pytest.mark.asyncio
    async def test_low_importance_excluded_from_recent(self) -> None:
        m = _make_memory("trivial note", importance=0.2)
        mocks = _make_ctx(memories=[m])
        result = await tool_memory_context({"user_id": "u"}, mocks.as_ctx())
        assert "trivial note" not in result

    @pytest.mark.asyncio
    async def test_pending_questions_included(self) -> None:
        q = ClarificationQuestion(user_id="u", question="Do you live in California?")
        mocks = _make_ctx(questions=[q])
        result = await tool_memory_context({"user_id": "u"}, mocks.as_ctx())
        assert "Do you live in California?" in result
        assert "naturally" in result.lower()

    @pytest.mark.asyncio
    async def test_no_questions_no_questions_section(self) -> None:
        mocks = _make_ctx(questions=[])
        result = await tool_memory_context({"user_id": "u"}, mocks.as_ctx())
        assert "Questions" not in result or "clarification" not in result.lower()

    @pytest.mark.asyncio
    async def test_system_context_shown(self) -> None:
        mocks = _make_ctx()
        result = await tool_memory_context(
            {"user_id": "u", "system_context": "claude-code"}, mocks.as_ctx()
        )
        assert "claude-code" in result

    @pytest.mark.asyncio
    async def test_session_memories_shown(self) -> None:
        m = _make_memory(
            "Working on Python project",
            scope=MemoryScope.SESSION,
            session_id="sess-42",
        )
        mocks = _make_ctx(memories=[m])
        result = await tool_memory_context(
            {"user_id": "u", "session_id": "sess-42"}, mocks.as_ctx()
        )
        assert "Working on Python project" in result
        assert "Session" in result

    @pytest.mark.asyncio
    async def test_max_tokens_truncates(self) -> None:
        many_memories = [
            _make_memory(f"Fact number {i} " * 20, importance=0.8)
            for i in range(30)
        ]
        mocks = _make_ctx(memories=many_memories)
        result = await tool_memory_context({"user_id": "u", "max_tokens": 100}, mocks.as_ctx())
        # 100 tokens ≈ 400 chars — must be truncated
        assert len(result) <= 500


# ─────────────────────────────────────────────────────────────
# memory_get
# ─────────────────────────────────────────────────────────────

class TestMemoryGet:
    @pytest.mark.asyncio
    async def test_returns_memory_fields(self) -> None:
        m = _make_memory("User is a software engineer")
        mocks = _make_ctx(memory=m)
        result = await tool_memory_get({"memory_id": str(m.id)}, mocks.as_ctx())
        assert "User is a software engineer" in result
        assert str(m.id) in result

    @pytest.mark.asyncio
    async def test_not_found_returns_message(self) -> None:
        mocks = _make_ctx(memory=None)
        mid = str(uuid4())
        result = await tool_memory_get({"memory_id": mid}, mocks.as_ctx())
        assert "not found" in result.lower()

    @pytest.mark.asyncio
    async def test_include_history_shows_versions(self) -> None:
        m = _make_memory("Current fact")
        old = _make_memory("Old fact")
        mocks = _make_ctx(memory=m)
        mocks.postgres.get_memory_history = AsyncMock(return_value=[m, old])
        result = await tool_memory_get(
            {"memory_id": str(m.id), "include_history": True}, mocks.as_ctx()
        )
        assert "History" in result
        assert "Old fact" in result

    @pytest.mark.asyncio
    async def test_no_history_by_default(self) -> None:
        m = _make_memory("A fact")
        mocks = _make_ctx(memory=m)
        await tool_memory_get({"memory_id": str(m.id)}, mocks.as_ctx())
        mocks.postgres.get_memory_history.assert_not_called()


# ─────────────────────────────────────────────────────────────
# memory_pin / memory_unpin
# ─────────────────────────────────────────────────────────────

class TestMemoryPin:
    @pytest.mark.asyncio
    async def test_pin_success(self) -> None:
        m = _make_memory(pinned=True)
        mocks = _make_ctx(memory=m)
        result = await tool_memory_set_pin({"memory_id": str(m.id)}, mocks.as_ctx(), pinned=True)
        assert "pinned" in result
        patch_arg = mocks.postgres.patch_memory.call_args[0][1]
        assert patch_arg.pinned is True

    @pytest.mark.asyncio
    async def test_unpin_success(self) -> None:
        m = _make_memory(pinned=False)
        mocks = _make_ctx(memory=m)
        result = await tool_memory_set_pin({"memory_id": str(m.id)}, mocks.as_ctx(), pinned=False)
        assert "unpinned" in result

    @pytest.mark.asyncio
    async def test_pin_not_found(self) -> None:
        mocks = _make_ctx(memory=None)
        mocks.postgres.patch_memory = AsyncMock(return_value=None)
        result = await tool_memory_set_pin({"memory_id": str(uuid4())}, mocks.as_ctx(), pinned=True)
        assert "not found" in result.lower()


# ─────────────────────────────────────────────────────────────
# memory_get_questions
# ─────────────────────────────────────────────────────────────

class TestMemoryGetQuestions:
    @pytest.mark.asyncio
    async def test_no_questions_message(self) -> None:
        mocks = _make_ctx(questions=[])
        result = await tool_memory_get_questions({"user_id": "u"}, mocks.as_ctx())
        assert "no pending" in result.lower()

    @pytest.mark.asyncio
    async def test_returns_question_text(self) -> None:
        q = ClarificationQuestion(user_id="u", question="Are you vegetarian?")
        mocks = _make_ctx(questions=[q])
        result = await tool_memory_get_questions({"user_id": "u"}, mocks.as_ctx())
        assert "Are you vegetarian?" in result

    @pytest.mark.asyncio
    async def test_limit_respected(self) -> None:
        questions = [
            ClarificationQuestion(user_id="u", question=f"Question {i}?")
            for i in range(10)
        ]
        mocks = _make_ctx(questions=questions)
        result = await tool_memory_get_questions({"user_id": "u", "limit": 3}, mocks.as_ctx())
        assert "Question 0?" in result
        assert "Question 3?" not in result

    @pytest.mark.asyncio
    async def test_marks_questions_presented(self) -> None:
        q = ClarificationQuestion(user_id="u", question="Q?")
        mocks = _make_ctx(questions=[q])
        await tool_memory_get_questions({"user_id": "u"}, mocks.as_ctx())
        mocks.postgres.mark_question_presented.assert_called_once_with(q.id)

    @pytest.mark.asyncio
    async def test_critical_priority_shown(self) -> None:
        q = ClarificationQuestion(
            user_id="u",
            question="Confirm your identity?",
            priority=QuestionPriority.CRITICAL,
        )
        mocks = _make_ctx(questions=[q])
        result = await tool_memory_get_questions({"user_id": "u"}, mocks.as_ctx())
        assert "critical" in result.lower()


# ─────────────────────────────────────────────────────────────
# memory_search_tags
# ─────────────────────────────────────────────────────────────

class TestMemorySearchTags:
    @pytest.mark.asyncio
    async def test_finds_matching_tag(self) -> None:
        mocks = _make_ctx()
        result = await tool_memory_search_tags({"query": "preferences"}, mocks.as_ctx())
        assert "user.preferences" in result

    @pytest.mark.asyncio
    async def test_no_match_message(self) -> None:
        mocks = _make_ctx()
        result = await tool_memory_search_tags({"query": "zzznomatch"}, mocks.as_ctx())
        assert "no tags found" in result.lower()

    @pytest.mark.asyncio
    async def test_deprecated_excluded_by_default(self) -> None:
        deprecated_node = TagNode(
            path="old.tag", label="tag", parent_path="old",
            description="Deprecated preferences tag", depth=1,
            memory_count=0, is_deprecated=True,
        )
        tree = TagTree(
            nodes={
                "user": TagNode(path="user", label="user", parent_path=None,
                                description="User info", depth=0,
                                memory_count=2, is_deprecated=False),
                "old.tag": deprecated_node,
            },
            roots=["user"],
        )
        mocks = _make_ctx(tag_tree=tree)
        result = await tool_memory_search_tags({"query": "preferences"}, mocks.as_ctx())
        assert "old.tag" not in result

    @pytest.mark.asyncio
    async def test_deprecated_included_when_requested(self) -> None:
        deprecated_node = TagNode(
            path="old.preferences", label="preferences", parent_path="old",
            description="Old preferences tag", depth=1,
            memory_count=0, is_deprecated=True,
        )
        tree = TagTree(
            nodes={
                "user": TagNode(path="user", label="user", parent_path=None,
                                description="User info", depth=0,
                                memory_count=2, is_deprecated=False),
                "old.preferences": deprecated_node,
            },
            roots=["user"],
        )
        mocks = _make_ctx(tag_tree=tree)
        result = await tool_memory_search_tags(
            {"query": "preferences", "include_deprecated": True}, mocks.as_ctx()
        )
        assert "old.preferences" in result


# ─────────────────────────────────────────────────────────────
# tag_create
# ─────────────────────────────────────────────────────────────

class TestTagCreate:
    @pytest.mark.asyncio
    async def test_creates_valid_tag(self) -> None:
        mocks = _make_ctx(tag_node={"path": "user", "description": "User info"})
        result = await tool_tag_create(
            {"path": "user.goals", "description": "User objectives"}, mocks.as_ctx()
        )
        assert "created" in result.lower() or "user.goals" in result

    @pytest.mark.asyncio
    async def test_blocks_source_subtree(self) -> None:
        mocks = _make_ctx()
        result = await tool_tag_create(
            {"path": "source.new-tool", "description": "New source"}, mocks.as_ctx()
        )
        assert "cannot create" in result.lower() or "managed automatically" in result.lower()
        mocks.postgres.create_tag.assert_not_called()

    @pytest.mark.asyncio
    async def test_blocks_context_system_subtree(self) -> None:
        mocks = _make_ctx()
        result = await tool_tag_create(
            {"path": "context.system.new-app", "description": "New app"}, mocks.as_ctx()
        )
        assert "cannot create" in result.lower() or "managed automatically" in result.lower()
        mocks.postgres.create_tag.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_excessive_depth(self) -> None:
        mocks = _make_ctx()
        result = await tool_tag_create(
            {"path": "a.b.c.d.e.f", "description": "Too deep"}, mocks.as_ctx()
        )
        assert "depth" in result.lower() or "maximum" in result.lower()
        mocks.postgres.create_tag.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_missing_parent(self) -> None:
        mocks = _make_ctx(tag_node=None)
        result = await tool_tag_create(
            {"path": "nonexistent.child", "description": "Orphan"}, mocks.as_ctx()
        )
        assert "does not exist" in result.lower()
        mocks.postgres.create_tag.assert_not_called()

    @pytest.mark.asyncio
    async def test_root_tag_no_parent_check(self) -> None:
        mocks = _make_ctx()
        await tool_tag_create({"path": "newtop", "description": "New root"}, mocks.as_ctx())
        mocks.postgres.get_tag_node.assert_not_called()
        mocks.postgres.create_tag.assert_called_once()


# ─────────────────────────────────────────────────────────────
# tag_merge
# ─────────────────────────────────────────────────────────────

class TestTagMerge:
    @pytest.mark.asyncio
    async def test_merges_valid_tags(self) -> None:
        existing = {"path": "user.prefs", "description": "old prefs"}
        mocks = _make_ctx(tag_node=existing)
        mocks.postgres.get_tag_node = AsyncMock(side_effect=[existing, existing])
        result = await tool_tag_merge(
            {"source_path": "user.prefs", "target_path": "user.preferences"}, mocks.as_ctx()
        )
        assert "merged" in result.lower() or "deprecated" in result.lower()
        mocks.postgres.merge_tag.assert_called_once_with("user.prefs", "user.preferences")

    @pytest.mark.asyncio
    async def test_reports_reassigned_count(self) -> None:
        existing = {"path": "x", "description": "x"}
        mocks = _make_ctx(tag_node=existing)
        mocks.postgres.get_tag_node = AsyncMock(side_effect=[existing, existing])
        mocks.postgres.merge_tag = AsyncMock(return_value=7)
        result = await tool_tag_merge(
            {"source_path": "x", "target_path": "y"}, mocks.as_ctx()
        )
        assert "7" in result

    @pytest.mark.asyncio
    async def test_blocks_source_subtree_merge(self) -> None:
        mocks = _make_ctx()
        result = await tool_tag_merge(
            {"source_path": "source.conversation", "target_path": "user.something"}, mocks.as_ctx()
        )
        assert "cannot merge" in result.lower()
        mocks.postgres.merge_tag.assert_not_called()

    @pytest.mark.asyncio
    async def test_source_not_found_returns_error(self) -> None:
        mocks = _make_ctx(tag_node=None)
        result = await tool_tag_merge(
            {"source_path": "missing.tag", "target_path": "user.preferences"}, mocks.as_ctx()
        )
        assert "not found" in result.lower()
        mocks.postgres.merge_tag.assert_not_called()


# ─────────────────────────────────────────────────────────────
# tag_rename
# ─────────────────────────────────────────────────────────────

class TestTagRename:
    @pytest.mark.asyncio
    async def test_updates_description(self) -> None:
        mocks = _make_ctx()
        result = await tool_tag_rename(
            {"path": "user", "description": "Updated description"}, mocks.as_ctx()
        )
        assert "updated" in result.lower()
        mocks.postgres.update_tag.assert_called_once_with(
            path="user", description="Updated description"
        )

    @pytest.mark.asyncio
    async def test_tag_not_found(self) -> None:
        mocks = _make_ctx()
        mocks.postgres.update_tag = AsyncMock(return_value=None)
        result = await tool_tag_rename(
            {"path": "nonexistent.tag", "description": "New desc"}, mocks.as_ctx()
        )
        assert "not found" in result.lower()
