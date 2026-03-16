"""
Unit tests for MMR diversity reranking and Jaccard similarity.
No external services needed.
"""
import pytest
from memoryweave.processing.reranker import apply_mmr, _jaccard_similarity
from memoryweave.models import MemoryRecord, MemoryRecordWithScore, MemoryType
from datetime import datetime, timezone
from uuid import uuid4


def make_scored(content: str, score: float) -> MemoryRecordWithScore:
    return MemoryRecordWithScore(
        memory=MemoryRecord(
            id=uuid4(),
            user_id="test",
            memory_type=MemoryType.SEMANTIC,
            content=content,
            t_valid_start=datetime.now(timezone.utc),
            qdrant_id=uuid4(),
        ),
        score=score,
    )


class TestJaccardSimilarity:
    def test_identical_texts(self):
        assert _jaccard_similarity("hello world", "hello world") == 1.0

    def test_completely_different(self):
        score = _jaccard_similarity("apple banana cherry", "dog cat mouse")
        assert score == 0.0

    def test_partial_overlap(self):
        score = _jaccard_similarity("python programming language", "programming in java language")
        assert 0.0 < score < 1.0

    def test_empty_strings(self):
        assert _jaccard_similarity("", "") == 1.0

    def test_one_empty(self):
        score = _jaccard_similarity("hello world", "")
        assert score == 0.0


class TestApplyMMR:
    def test_returns_top_k(self):
        candidates = [make_scored(f"memory about topic {i}", 1.0 - i * 0.1) for i in range(10)]
        result = apply_mmr(candidates, top_k=5)
        assert len(result) == 5

    def test_top_k_larger_than_candidates(self):
        candidates = [make_scored(f"memory {i}", 0.9) for i in range(3)]
        result = apply_mmr(candidates, top_k=10)
        assert len(result) == 3

    def test_empty_candidates(self):
        assert apply_mmr([], top_k=5) == []

    def test_lambda_1_is_pure_relevance(self):
        """With lambda=1.0, MMR should return in pure relevance order."""
        candidates = [
            make_scored("memory about hiking", 0.9),
            make_scored("memory about hiking trails", 0.85),  # near-duplicate
            make_scored("memory about cooking", 0.7),
        ]
        result = apply_mmr(candidates, top_k=2, mmr_lambda=1.0)
        # With pure relevance, top 2 by score
        assert result[0].score == 0.9
        assert result[1].score == 0.85

    def test_diversity_removes_near_duplicates(self):
        """With diversity, near-duplicate second result should be replaced by diverse one."""
        candidates = [
            make_scored("John enjoys hiking on weekends in the mountains", 0.95),
            make_scored("John likes hiking and walking in mountains on weekends", 0.90),  # near-dup
            make_scored("John prefers Italian food especially pasta and pizza", 0.70),  # diverse
        ]
        result = apply_mmr(candidates, top_k=2, mmr_lambda=0.3)  # high diversity weight
        contents = [r.memory.content for r in result]
        # First pick is always highest relevance
        assert "hiking" in contents[0]
        # Second pick should be the diverse one, not the near-duplicate
        assert "Italian" in contents[1] or "food" in contents[1]

    def test_first_pick_always_highest_relevance(self):
        """First pick is always the highest scoring candidate regardless of lambda."""
        candidates = [
            make_scored("topic alpha information", 0.99),
            make_scored("topic beta information", 0.50),
            make_scored("topic gamma information", 0.30),
        ]
        for lam in [0.0, 0.3, 0.7, 1.0]:
            result = apply_mmr(candidates, top_k=3, mmr_lambda=lam)
            assert result[0].score == 0.99, f"Failed for lambda={lam}"
