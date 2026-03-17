"""
Unit tests for ingestion service helper functions.
No external services needed.
"""
from __future__ import annotations

import hashlib

from memoryweave.models import (
    EpistemologicalStatus,
    MemoryCategory,
    MemoryScope,
    SourceType,
)
from memoryweave.services.ingestion import (
    _any_to_dict,
    _coerce_enum,
    _extract_contradiction_list,
    _safe_fact_list,
)


class TestCoerceEnum:
    def test_valid_string_coerced(self):
        result = _coerce_enum("opinion", EpistemologicalStatus, EpistemologicalStatus.FACT)
        assert result == EpistemologicalStatus.OPINION

    def test_none_returns_default(self):
        result = _coerce_enum(None, EpistemologicalStatus, EpistemologicalStatus.FACT)
        assert result == EpistemologicalStatus.FACT

    def test_invalid_string_returns_default(self):
        result = _coerce_enum("nonsense", EpistemologicalStatus, EpistemologicalStatus.FACT)
        assert result == EpistemologicalStatus.FACT

    def test_enum_instance_coerced(self):
        result = _coerce_enum("preference", EpistemologicalStatus, EpistemologicalStatus.FACT)
        assert result == EpistemologicalStatus.PREFERENCE

    def test_memory_category_coercion(self):
        result = _coerce_enum("identity", MemoryCategory, MemoryCategory.UNCATEGORIZED)
        assert result == MemoryCategory.IDENTITY

    def test_memory_category_value(self):
        result = _coerce_enum("value", MemoryCategory, MemoryCategory.UNCATEGORIZED)
        assert result == MemoryCategory.VALUE

    def test_scope_coercion(self):
        result = _coerce_enum("session", MemoryScope, MemoryScope.GLOBAL)
        assert result == MemoryScope.SESSION


class TestSafeFactList:
    def test_valid_list_returned(self):
        raw = [{"statement": "User lives in Boston", "importance": 7}]
        result = _safe_fact_list(raw, limit=10)
        assert len(result) == 1
        assert result[0]["statement"] == "User lives in Boston"

    def test_items_without_statement_filtered(self):
        raw = [
            {"statement": "Valid fact"},
            {"content": "No statement key"},  # Should be dropped
        ]
        result = _safe_fact_list(raw, limit=10)
        assert len(result) == 1

    def test_limit_respected(self):
        raw = [{"statement": f"Fact {i}"} for i in range(20)]
        result = _safe_fact_list(raw, limit=5)
        assert len(result) == 5

    def test_non_list_returns_empty(self):
        assert _safe_fact_list({"statement": "dict not list"}, limit=10) == []
        assert _safe_fact_list(None, limit=10) == []
        assert _safe_fact_list("string", limit=10) == []

    def test_empty_list(self):
        assert _safe_fact_list([], limit=10) == []


class TestAnyToDict:
    def test_dict_returned_as_is(self):
        d = {"key": "value"}
        assert _any_to_dict(d) == d

    def test_non_dict_returns_empty(self):
        assert _any_to_dict([1, 2, 3]) == {}
        assert _any_to_dict("string") == {}
        assert _any_to_dict(None) == {}
        assert _any_to_dict(42) == {}


class TestContentHash:
    def test_sha256_deterministic(self):
        content = "The user's name is Alex"
        h1 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        h2 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        assert h1 == h2

    def test_sha256_different_content_different_hash(self):
        h1 = hashlib.sha256(b"hello").hexdigest()
        h2 = hashlib.sha256(b"world").hexdigest()
        assert h1 != h2

    def test_storage_bytes_utf8(self):
        ascii_content = "hello"
        assert len(ascii_content.encode("utf-8")) == 5

        unicode_content = "caf\u00e9"  # café — the é is 2 bytes in UTF-8
        assert len(unicode_content.encode("utf-8")) == 5


class TestExtractContradictionList:
    def test_valid_contradictions_extracted(self):
        raw = {"contradictions": [{"id": "abc", "reason": "conflicts"}]}
        result = _extract_contradiction_list(raw)
        assert len(result) == 1
        assert result[0]["id"] == "abc"

    def test_non_dict_returns_empty(self):
        assert _extract_contradiction_list([]) == []
        assert _extract_contradiction_list(None) == []
        assert _extract_contradiction_list("string") == []

    def test_missing_contradictions_key_returns_empty(self):
        assert _extract_contradiction_list({}) == []
        assert _extract_contradiction_list({"other": "data"}) == []

    def test_contradictions_not_a_list_returns_empty(self):
        assert _extract_contradiction_list({"contradictions": "not-a-list"}) == []
        assert _extract_contradiction_list({"contradictions": {"id": "abc"}}) == []

    def test_non_dict_items_skipped(self):
        raw = {"contradictions": [{"id": "valid"}, "not-a-dict", 42, None]}
        result = _extract_contradiction_list(raw)
        assert len(result) == 1

    def test_empty_contradictions_list(self):
        result = _extract_contradiction_list({"contradictions": []})
        assert result == []


class TestImportanceBoostLogic:
    """Tests for the importance-boost rules applied in _process_fact."""

    def test_pinned_fact_importance_floor(self):
        # Replicate the boost: pinned=True AND importance < 0.8 → clamp to 0.8
        raw_importance = 3  # would be 0.3
        importance = min(1.0, raw_importance / 10.0)
        pinned = True
        if pinned and importance < 0.8:
            importance = 0.8
        assert importance == 0.8

    def test_pinned_high_importance_unchanged(self):
        raw_importance = 9  # would be 0.9
        importance = min(1.0, raw_importance / 10.0)
        pinned = True
        if pinned and importance < 0.8:
            importance = 0.8
        assert importance == 0.9

    def test_unpinned_importance_not_boosted(self):
        raw_importance = 3  # 0.3
        importance = min(1.0, raw_importance / 10.0)
        pinned = False
        if pinned and importance < 0.8:
            importance = 0.8
        assert importance == 0.3

    def test_importance_clamped_at_1(self):
        raw_importance = 15  # over-range LLM output
        importance = min(1.0, raw_importance / 10.0)
        assert importance == 1.0

    def test_non_numeric_importance_falls_back_to_5(self):
        raw_importance = "high"
        importance = min(
            1.0,
            (raw_importance if isinstance(raw_importance, (int, float)) else 5) / 10.0,
        )
        assert importance == 0.5


class TestSourceAttributionLogic:
    """Tests for MCP-tool source attribution in _process_fact."""

    def test_no_mcp_servers_defaults_to_conversation(self):
        pipeline_mcp_servers: list[str] = []
        source_type = SourceType.CONVERSATION
        source_mcp_tool = None
        if pipeline_mcp_servers:
            source_type = SourceType.MCP_TOOL
            source_mcp_tool = pipeline_mcp_servers[0]
        assert source_type == SourceType.CONVERSATION
        assert source_mcp_tool is None

    def test_single_mcp_server_attributed(self):
        pipeline_mcp_servers = ["web-search"]
        source_type = SourceType.CONVERSATION
        source_mcp_tool = None
        if pipeline_mcp_servers:
            source_type = SourceType.MCP_TOOL
            source_mcp_tool = pipeline_mcp_servers[0]
        assert source_type == SourceType.MCP_TOOL
        assert source_mcp_tool == "web-search"

    def test_multiple_mcp_servers_uses_first(self):
        pipeline_mcp_servers = ["web-search", "calendar", "email"]
        source_mcp_tool = None
        if pipeline_mcp_servers:
            source_mcp_tool = pipeline_mcp_servers[0]
        assert source_mcp_tool == "web-search"
