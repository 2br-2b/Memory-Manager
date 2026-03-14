"""
Unit tests for entropy scoring.
No external services needed.
"""
import pytest
from memoryweave.processing.sparse import entropy_score


@pytest.mark.parametrize("text,expected_range", [
    # Low entropy — phatic / conversational filler
    ("ok", (0.0, 0.3)),
    ("yes", (0.0, 0.3)),
    ("sounds good", (0.0, 0.35)),
    ("ok thanks", (0.0, 0.35)),
    ("sure", (0.0, 0.3)),

    # Medium entropy
    ("I enjoy hiking on weekends", (0.3, 0.8)),
    ("Let me think about that", (0.1, 0.5)),

    # High entropy — specific facts, proper nouns, novel info
    ("I moved from New York to Boston last month", (0.4, 1.0)),
    ("My allergist is Dr. Sarah Chen at Mass General Hospital", (0.5, 1.0)),
    ("The project deadline is March 15th and the budget is $50,000", (0.4, 1.0)),
    ("I use Kubernetes with FluxCD for GitOps deployments", (0.5, 1.0)),
])
def test_entropy_score_range(text, expected_range):
    score = entropy_score(text)
    lo, hi = expected_range
    assert lo <= score <= hi, (
        f"entropy_score({text!r}) = {score:.3f}, expected [{lo}, {hi}]"
    )


def test_entropy_score_empty():
    assert entropy_score("") < 0.35


def test_entropy_score_very_short():
    assert entropy_score("hi") < 0.35


def test_entropy_threshold_filters_phatic():
    """Verify that default threshold (0.35) filters out common phatic turns."""
    phatic = ["ok", "yes", "no", "sure", "thanks", "got it", "ok thanks"]
    threshold = 0.35
    for text in phatic:
        score = entropy_score(text)
        assert score < threshold, f"Expected '{text}' to be below threshold, got {score:.3f}"


def test_entropy_threshold_passes_facts():
    """Verify that factual turns pass the default threshold."""
    factual = [
        "I live in Boston Massachusetts",
        "My sister works at Google in Seattle",
        "I prefer Python over JavaScript for backend work",
    ]
    threshold = 0.35
    for text in factual:
        score = entropy_score(text)
        assert score >= threshold, f"Expected '{text}' to pass threshold, got {score:.3f}"
