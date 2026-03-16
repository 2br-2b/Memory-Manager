"""
Unit tests for configuration classes.
No external services needed.
"""
from __future__ import annotations

from memoryweave.config import ConsolidationSettings, Settings, TagSettings


class TestConsolidationSettings:
    def test_defaults(self):
        s = ConsolidationSettings()
        assert s.cron == "0 3 * * *"
        assert s.max_active_questions == 10
        assert s.question_stale_days == 7
        assert s.max_question_length == 500
        assert s.stale_session_hours == 24
        assert s.max_questions_per_run == 20
        assert s.split_threshold == 150

    def test_cron_can_be_disabled(self):
        s = ConsolidationSettings(cron="disabled")
        assert s.cron == "disabled"


class TestTagSettings:
    def test_defaults(self):
        s = TagSettings()
        assert s.max_depth == 5
        assert s.cache_ttl_seconds == 60


class TestSettings:
    def test_has_consolidation(self):
        s = Settings()
        assert hasattr(s, "consolidation")
        assert isinstance(s.consolidation, ConsolidationSettings)

    def test_has_tags(self):
        s = Settings()
        assert hasattr(s, "tags")
        assert isinstance(s.tags, TagSettings)

    def test_retrieval_has_system_context_boost(self):
        s = Settings()
        assert s.retrieval.system_context_boost == 1.2
