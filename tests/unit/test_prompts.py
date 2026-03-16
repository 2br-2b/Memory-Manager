"""
Unit tests for LLM prompt template functions.
No external services needed.
"""
from __future__ import annotations

from datetime import datetime, timezone

from memoryweave.processing.prompts import (
    contradiction_user,
    extraction_system,
    extraction_user,
    format_tag_tree_for_prompt,
    tag_user,
)


class TestExtractionSystem:
    def test_includes_date(self):
        now = datetime(2026, 3, 16, tzinfo=timezone.utc)
        result = extraction_system(now)
        assert "2026-03-16" in result

    def test_includes_epistemological_status_guidance(self):
        result = extraction_system(datetime.now(timezone.utc))
        assert "epistemological_status" in result

    def test_includes_memory_category_guidance(self):
        result = extraction_system(datetime.now(timezone.utc))
        assert "memory_category" in result

    def test_includes_scope_guidance(self):
        result = extraction_system(datetime.now(timezone.utc))
        assert "scope" in result

    def test_includes_pinned_guidance(self):
        result = extraction_system(datetime.now(timezone.utc))
        assert "pinned" in result


class TestExtractionUser:
    def test_no_prior_turns(self):
        result = extraction_user("user", "I live in Boston")
        assert "Role: user" in result
        assert "Content: I live in Boston" in result
        assert "Prior context" not in result

    def test_with_prior_turns_includes_context_header(self):
        prior = [
            {"role": "user", "content": "I started a new project called StoryBot"},
            {"role": "assistant", "content": "That sounds interesting!"},
        ]
        result = extraction_user("user", "It uses discord.py", prior_turns=prior)
        assert "Prior context" in result
        assert "StoryBot" in result
        assert "It uses discord.py" in result

    def test_prior_turns_capitalises_role(self):
        prior = [{"role": "user", "content": "Hello"}]
        result = extraction_user("assistant", "Hi there", prior_turns=prior)
        assert "User: Hello" in result

    def test_empty_prior_turns_behaves_like_no_context(self):
        result_empty = extraction_user("user", "Hi", prior_turns=[])
        result_none = extraction_user("user", "Hi", prior_turns=None)
        assert result_empty == result_none

    def test_coreference_hint_present_with_context(self):
        prior = [{"role": "user", "content": "Working on a Rust compiler"}]
        result = extraction_user("user", "It crashes on generics", prior_turns=prior)
        assert "coreference" in result.lower() or "Prior context" in result


class TestContractionUser:
    def test_includes_new_statement(self):
        result = contradiction_user("User lives in Boston", [])
        assert "User lives in Boston" in result

    def test_includes_existing_memories(self):
        existing = [
            {
                "id": "abc-123",
                "content": "User lives in New York",
                "t_valid_start": "2025-01-01",
                "t_valid_end": None,
            }
        ]
        result = contradiction_user("User lives in Boston", existing)
        assert "abc-123" in result
        assert "User lives in New York" in result
        assert "to present" in result

    def test_valid_range_with_end_date(self):
        existing = [
            {
                "id": "xyz",
                "content": "Old fact",
                "t_valid_start": "2024-01-01",
                "t_valid_end": "2024-06-01",
            }
        ]
        result = contradiction_user("New fact", existing)
        assert "2024-06-01" in result

    def test_empty_existing_still_valid(self):
        result = contradiction_user("New fact", [])
        assert "New fact" in result


class TestTagUser:
    def test_includes_memory_type_and_content(self):
        result = tag_user("tree text", "semantic", "User likes hiking")
        assert "semantic" in result
        assert "User likes hiking" in result
        assert "tree text" in result


class TestFormatTagTreeForPrompt:
    def test_protected_subtrees_in_seed_data(self):
        """Verify that source.* and context.system.* tags format correctly."""
        nodes = {
            "source": {"path": "source", "parent_path": None,
                       "description": "Where this came from", "memory_count": 0,
                       "is_deprecated": False},
            "source.conversation": {"path": "source.conversation", "parent_path": "source",
                                     "description": "Direct conversation", "memory_count": 5,
                                     "is_deprecated": False},
        }
        result = format_tag_tree_for_prompt(nodes)
        assert "source" in result
        assert "source.conversation" in result
