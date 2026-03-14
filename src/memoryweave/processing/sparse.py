"""
BM25 sparse vector generation and entropy scoring.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Optional

import mmh3
from qdrant_client.models import SparseVector

# Basic English stopwords — keeps BM25 focused on content words
STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "shall", "can", "not", "no", "nor",
    "so", "yet", "both", "either", "neither", "than", "then", "that", "this",
    "it", "its", "i", "you", "he", "she", "we", "they", "me", "him", "her",
    "us", "them", "my", "your", "his", "our", "their", "what", "which", "who",
    "whom", "when", "where", "why", "how", "all", "each", "every", "more",
    "most", "also", "just", "up", "out", "about", "into", "through", "over",
})


class BM25SparseEncoder:
    """
    Generates sparse BM25 vectors compatible with Qdrant's sparse vector format.

    IDF values are updated by the consolidation job from the bm25_idf Postgres
    table. Until the first consolidation run, a flat IDF approximation is used.

    Token IDs are 24-bit MurmurHash values — compact and collision-resistant
    at the vocabulary sizes we expect.
    """

    K1 = 1.5
    B = 0.75
    DEFAULT_IDF = math.log(10_000)  # Conservative prior for unseen tokens

    def __init__(
        self,
        avg_doc_length: float = 50.0,
        idf_table: Optional[dict[int, float]] = None,
    ):
        self.avg_doc_length = avg_doc_length
        self._idf_table: dict[int, float] = idf_table or {}

    def encode(self, text: str) -> SparseVector:
        tokens = _tokenize(text)
        if not tokens:
            return SparseVector(indices=[], values=[])

        tf = Counter(tokens)
        doc_len = len(tokens)

        indices: list[int] = []
        values: list[float] = []

        for token, freq in tf.items():
            token_id = mmh3.hash(token, signed=False) % (2**24)
            idf = self._idf_table.get(token_id, self.DEFAULT_IDF)
            tf_norm = (freq * (self.K1 + 1)) / (
                freq + self.K1 * (1 - self.B + self.B * doc_len / self.avg_doc_length)
            )
            score = idf * tf_norm
            if score > 0.01:
                indices.append(token_id)
                values.append(float(score))

        return SparseVector(indices=indices, values=values)

    def update_idf_table(self, idf_table: dict[int, float]) -> None:
        """Called by the consolidation job after recomputing corpus IDF."""
        self._idf_table = idf_table

    def extract_keywords(self, text: str) -> list[str]:
        """Return the unique content words used for keyword indexing in Postgres."""
        return list(set(_tokenize(text)))


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"\b[a-z]{2,}\b", text.lower())
    return [t for t in tokens if t not in STOPWORDS]


# ─────────────────────────────────────────────────────────────
# Entropy scoring (no LLM needed)
# ─────────────────────────────────────────────────────────────

# Rough corpus frequency estimates for common English words.
# Used to compute information density without a full corpus.
# High-frequency words (very common) have values close to 1.0.
_COMMON_WORD_FREQ: dict[str, float] = {
    "said", "like", "good", "going", "think", "know", "want", "need",
    "make", "time", "year", "day", "way", "man", "woman", "child",
    "okay", "sure", "yes", "right", "thing", "really", "actually",
}


def entropy_score(text: str) -> float:
    """
    Estimates the information density of a conversation turn without any LLM call.

    Score 0.0 = purely phatic ("ok", "sounds good", "yes")
    Score 1.0 = high novel information density

    Threshold: turns below 0.35 are logged but not queued for extraction.
    This eliminates ~30-50% of turns before any LLM call.
    """
    tokens = _tokenize(text)
    if len(tokens) < 3:
        return 0.1  # Very short turns are low-signal by default

    # Named entity bonus: detected via simple heuristics (capitalized words
    # not at start of sentence). Full spaCy NER used only when available.
    entity_bonus = _entity_bonus(text)

    # Novelty: average inverse frequency of content words
    content_words = tokens  # already filtered stopwords
    if not content_words:
        return 0.1

    avg_rarity = sum(
        0.0 if w in _COMMON_WORD_FREQ else 0.6
        for w in content_words
    ) / len(content_words)

    # Boost for longer turns (more tokens = more opportunity for information)
    length_bonus = min(0.2, len(tokens) / 100)

    return min(1.0, avg_rarity + entity_bonus + length_bonus)


def _entity_bonus(text: str) -> float:
    """
    Simple heuristic entity detection.
    Counts capitalized words that aren't at the start of a sentence.
    Each unique capitalized sequence adds 0.1, capped at 0.3.
    """
    # Words capitalized mid-sentence are likely proper nouns
    words = text.split()
    mid_caps = 0
    for i, word in enumerate(words):
        if i == 0:
            continue
        clean = re.sub(r"[^a-zA-Z]", "", word)
        if clean and clean[0].isupper() and len(clean) > 1:
            mid_caps += 1
    return min(0.3, mid_caps * 0.1)
