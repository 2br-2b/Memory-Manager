"""
Cross-encoder reranker and MMR diversity post-processing.
"""
from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional, cast

from memoryweave.config import RerankerSettings
from memoryweave.models import MemoryRecordWithScore


class CrossEncoderReranker:
    """
    Reranks retrieval candidates using a cross-encoder model.
    Runs in a thread pool to avoid blocking the async event loop.

    Default model: cross-encoder/ms-marco-MiniLM-L-6-v2 (~80MB, CPU-friendly)
    Latency: ~50-150ms for 20 candidates on a single CPU core.
    """

    def __init__(self, settings: RerankerSettings):
        self.settings = settings
        self._model = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reranker")

    async def load(self) -> None:
        """Load model into memory. Called at startup."""
        if not self.settings.enabled:
            return
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(self._executor, self._load_sync)

    def _load_sync(self) -> None:
        from sentence_transformers import CrossEncoder
        self._model = CrossEncoder(
            self.settings.model,
            device=self.settings.device,
        )

    async def rerank(
        self,
        query: str,
        candidates: list[MemoryRecordWithScore],
    ) -> list[MemoryRecordWithScore]:
        if not self.settings.enabled or self._model is None or not candidates:
            return candidates

        loop = asyncio.get_event_loop()
        pairs = [(query, c.memory.content) for c in candidates]
        model = self._model

        _predict: Any = getattr(model, "predict")

        def _run_predict() -> list[float]:
            scores: Any = _predict(pairs, convert_to_numpy=True)
            return [float(s) for s in cast(list[Any], scores)]

        raw_scores: list[float] = await loop.run_in_executor(self._executor, _run_predict)

        reranked = sorted(
            zip(raw_scores, candidates),
            key=lambda x: x[0],
            reverse=True,
        )
        result: list[MemoryRecordWithScore] = []
        for score, candidate in reranked:
            candidate.score_breakdown["cross_encoder"] = score
            candidate.score = score
            result.append(candidate)
        return result


def apply_mmr(
    candidates: list[MemoryRecordWithScore],
    top_k: int,
    mmr_lambda: float = 0.7,
) -> list[MemoryRecordWithScore]:
    """
    Maximal Marginal Relevance reranking for diversity.

    Iteratively selects results that maximise:
        lambda * relevance - (1-lambda) * max_similarity_to_already_selected

    Similarity between candidates is measured with Jaccard on tokenised content.
    lambda=1.0 → pure relevance (no diversity)
    lambda=0.0 → pure diversity (ignores relevance)
    Default 0.7 → slight relevance bias, reduces near-duplicates.

    This is the same approach used by OpenClaw's memory search.
    """
    if not candidates or mmr_lambda >= 1.0:
        return candidates[:top_k]

    selected: list[MemoryRecordWithScore] = []
    remaining = list(candidates)

    while remaining and len(selected) < top_k:
        if not selected:
            # First pick: highest relevance score
            best = max(remaining, key=lambda x: x.score)
            selected.append(best)
            remaining.remove(best)
            continue

        best_item: Optional[MemoryRecordWithScore] = None
        best_mmr_score = float("-inf")

        for candidate in remaining:
            relevance = candidate.score
            max_sim = max(
                _jaccard_similarity(candidate.memory.content, s.memory.content)
                for s in selected
            )
            mmr_score = mmr_lambda * relevance - (1 - mmr_lambda) * max_sim
            if mmr_score > best_mmr_score:
                best_mmr_score = mmr_score
                best_item = candidate

        if best_item is not None:
            selected.append(best_item)
            remaining.remove(best_item)

    return selected


def _tokenize_simple(text: str) -> frozenset[str]:
    """Simple whitespace+punctuation tokenizer for Jaccard similarity."""
    tokens = re.findall(r"\b[a-z]{2,}\b", text.lower())
    return frozenset(tokens)


def _jaccard_similarity(a: str, b: str) -> float:
    sa = _tokenize_simple(a)
    sb = _tokenize_simple(b)
    if not sa and not sb:
        return 1.0
    intersection = len(sa & sb)
    union = len(sa | sb)
    return intersection / union if union > 0 else 0.0
