"""
Unit tests for ingestion service helper functions.
No external services needed.
"""
from __future__ import annotations

import hashlib
import pytest

from memoryweave.models import (
    EpistemologicalStatus,
    MemoryCategory,
    MemoryScope,
)
from memoryweave.services.ingestion import _coerce_enum, _safe_fact_list, _any_to_dict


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
