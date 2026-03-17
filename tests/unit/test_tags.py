"""
Unit tests for tag-related logic.
No external services needed.
"""
import pytest
from memoryweave.processing.prompts import format_tag_tree_for_prompt


SAMPLE_NODES = {
    "person": {"path": "person", "parent_path": None, "description": "About the person",
                "memory_count": 10, "is_deprecated": False},
    "person.preferences": {"path": "person.preferences", "parent_path": "person",
                            "description": "Likes and dislikes", "memory_count": 5,
                            "is_deprecated": False},
    "person.preferences.food": {"path": "person.preferences.food",
                                  "parent_path": "person.preferences",
                                  "description": "Food preferences", "memory_count": 3,
                                  "is_deprecated": False},
    "context": {"path": "context", "parent_path": None, "description": "Contextual info",
                 "memory_count": 2, "is_deprecated": False},
    "deprecated.tag": {"path": "deprecated.tag", "parent_path": None,
                        "description": "Old tag", "memory_count": 0, "is_deprecated": True},
}


class TestFormatTagTreeForPrompt:
    def test_includes_root_nodes(self):
        result = format_tag_tree_for_prompt(SAMPLE_NODES)
        assert "person" in result
        assert "context" in result

    def test_excludes_deprecated(self):
        result = format_tag_tree_for_prompt(SAMPLE_NODES)
        assert "deprecated.tag" not in result

    def test_shows_memory_counts(self):
        result = format_tag_tree_for_prompt(SAMPLE_NODES)
        assert "10 memories" in result or "(10" in result

    def test_indentation_increases_with_depth(self):
        result = format_tag_tree_for_prompt(SAMPLE_NODES)
        lines = result.split("\n")
        # person should be less indented than person.preferences.food
        person_line = next(ln for ln in lines if ln.strip().startswith("person") and "." not in ln.strip().split()[0])
        food_line = next(ln for ln in lines if "food" in ln)
        person_indent = len(person_line) - len(person_line.lstrip())
        food_indent = len(food_line) - len(food_line.lstrip())
        assert food_indent > person_indent

    def test_empty_nodes_returns_placeholder(self):
        result = format_tag_tree_for_prompt({})
        assert "no tags" in result.lower()

    def test_descriptions_included(self):
        result = format_tag_tree_for_prompt(SAMPLE_NODES)
        assert "About the person" in result


class TestTagCache:
    @pytest.mark.asyncio
    async def test_cache_loads_on_first_get(self):
        from memoryweave.storage.tag_cache import TagCache
        from memoryweave.models import TagTree

        fake_tree = TagTree(nodes={}, roots=[])
        load_count = 0

        async def loader():
            nonlocal load_count
            load_count += 1
            return fake_tree

        cache = TagCache(ttl_seconds=60)
        cache.set_loader(loader)

        await cache.get_tree()
        assert load_count == 1

        # Second call should not reload
        await cache.get_tree()
        assert load_count == 1

    @pytest.mark.asyncio
    async def test_invalidate_forces_reload(self):
        from memoryweave.storage.tag_cache import TagCache
        from memoryweave.models import TagTree

        load_count = 0

        async def loader():
            nonlocal load_count
            load_count += 1
            return TagTree(nodes={}, roots=[])

        cache = TagCache(ttl_seconds=60)
        cache.set_loader(loader)

        await cache.get_tree()
        assert load_count == 1

        cache.invalidate()
        await cache.get_tree()
        assert load_count == 2

    @pytest.mark.asyncio
    async def test_ttl_expiry_forces_reload(self):
        from memoryweave.storage.tag_cache import TagCache
        from memoryweave.models import TagTree
        from datetime import timedelta

        load_count = 0

        async def loader():
            nonlocal load_count
            load_count += 1
            return TagTree(nodes={}, roots=[])

        cache = TagCache(ttl_seconds=1)
        cache.set_loader(loader)

        await cache.get_tree()
        assert load_count == 1

        # Manually expire the cache
        from datetime import datetime, timezone
        cache._loaded_at = datetime.now(timezone.utc) - timedelta(seconds=2)
        await cache.get_tree()
        assert load_count == 2
