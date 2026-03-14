"""
Unit tests for BM25 sparse encoder.
No external services needed.
"""
import pytest
from qdrant_client.models import SparseVector
from memoryweave.processing.sparse import BM25SparseEncoder, _tokenize


def test_tokenize_basic():
    tokens = _tokenize("The quick brown fox jumps over the lazy dog")
    # Stopwords like "the", "over" should be removed
    assert "the" not in tokens
    assert "over" not in tokens
    # Content words should be present
    assert "quick" in tokens
    assert "brown" in tokens
    assert "fox" in tokens


def test_tokenize_lowercases():
    tokens = _tokenize("Boston Massachusetts")
    assert "boston" in tokens
    assert "massachusetts" in tokens


def test_tokenize_filters_short():
    tokens = _tokenize("I am a cat")
    # Single-char words and stopwords removed
    assert "i" not in tokens
    assert "a" not in tokens
    assert "cat" in tokens


def test_encode_returns_sparse_vector():
    encoder = BM25SparseEncoder()
    result = encoder.encode("I moved from New York to Boston")
    assert isinstance(result, SparseVector)
    assert len(result.indices) > 0
    assert len(result.values) > 0
    assert len(result.indices) == len(result.values)


def test_encode_all_scores_positive():
    encoder = BM25SparseEncoder()
    result = encoder.encode("machine learning and deep learning")
    assert all(v > 0 for v in result.values)


def test_encode_empty_returns_empty():
    encoder = BM25SparseEncoder()
    result = encoder.encode("")
    assert result.indices == []
    assert result.values == []


def test_encode_stopwords_only():
    encoder = BM25SparseEncoder()
    result = encoder.encode("the and or but")
    # All stopwords, no content tokens
    assert result.indices == []


def test_encode_repeated_tokens_higher_score():
    """A repeated token should score higher than a single occurrence."""
    encoder = BM25SparseEncoder()
    import mmh3
    token = "python"
    token_id = mmh3.hash(token, signed=False) % (2**24)

    single = encoder.encode("python programming")
    double = encoder.encode("python python programming")

    def get_score(sv, tid):
        for i, idx in enumerate(sv.indices):
            if idx == tid:
                return sv.values[i]
        return 0.0

    s1 = get_score(single, token_id)
    s2 = get_score(double, token_id)
    # BM25 TF saturates — s2 should be >= s1 but not double
    assert s2 >= s1


def test_extract_keywords():
    encoder = BM25SparseEncoder()
    kw = encoder.extract_keywords("I enjoy hiking and rock climbing in the mountains")
    assert "hiking" in kw
    assert "climbing" in kw
    assert "mountains" in kw
    assert "the" not in kw
    assert "and" not in kw


def test_idf_update():
    encoder = BM25SparseEncoder()
    import mmh3
    token_id = mmh3.hash("boston", signed=False) % (2**24)

    # Custom high IDF for "boston"
    encoder.update_idf_table({token_id: 10.0})
    result_high = encoder.encode("boston")

    # Reset to default
    encoder.update_idf_table({})
    result_default = encoder.encode("boston")

    # Higher IDF should produce higher score
    def get_score(sv, tid):
        for i, idx in enumerate(sv.indices):
            if idx == tid:
                return sv.values[i]
        return 0.0

    assert get_score(result_high, token_id) > get_score(result_default, token_id)
