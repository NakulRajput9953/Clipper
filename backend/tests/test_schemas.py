"""Tests validating core Pydantic v2 schemas and constraints."""

import pytest
from pydantic import ValidationError

from backend.app.schemas import (
    MomentItem,
    MomentsResponse,
    TranscriptWord,
)


def test_transcript_word_schema() -> None:
    """Validate word-level transcript modeling."""
    word = TranscriptWord(word="welcome", start=1.25, end=1.85, probability=0.98)
    assert word.word == "welcome"
    assert word.start == 1.25
    assert word.end == 1.85


def test_moment_item_score_boundaries() -> None:
    """Verify that virality_score is constrained between 1 and 100."""
    valid_moment = MomentItem(
        id=1,
        title="High Retention Hook",
        start_time=10.0,
        end_time=45.0,
        virality_score=85,
        reason="Clear question and dramatic opening statement.",
    )
    assert valid_moment.virality_score == 85

    # Should fail if virality_score exceeds 100
    with pytest.raises(ValidationError):
        MomentItem(
            id=2,
            title="Invalid Score Moment",
            start_time=10.0,
            end_time=45.0,
            virality_score=150,
            reason="Invalid",
        )


def test_moments_response_schema() -> None:
    """Validate structured moments container."""
    item = MomentItem(
        id=1,
        title="Key Insight",
        start_time=5.0,
        end_time=35.0,
        virality_score=92,
        reason="Shocking statistic revealed",
    )
    response = MomentsResponse(moments=[item])
    assert len(response.moments) == 1
    assert response.moments[0].title == "Key Insight"
