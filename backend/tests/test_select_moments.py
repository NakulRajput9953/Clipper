"""Tests for Stage 2 moment selection.

All tests use a FAKE LLM — no real API call is made.
The optional live test (test_live_gemini) only runs when GEMINI_API_KEY is set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from backend.app.pipeline.select_moments import (
    _chunk_transcript,
    _duration_ok,
    _overlap_fraction,
    filter_and_rank,
    select_moments,
    snap_to_word_boundary,
)
from backend.app.schemas import (
    Moment,
    MomentList,
    MomentScores,
    Segment,
    Transcript,
    Word,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_word(text: str, start: float, end: float) -> Word:
    return Word(text=text, start=start, end=end, probability=0.9)


def _make_segment(id_: int, start: float, end: float, text: str = "hello") -> Segment:
    words = [_make_word(text, start, end)]
    return Segment(id=id_, text=text, start=start, end=end, words=words)


def _make_scores(**kw: float) -> MomentScores:
    defaults = {"hook_strength": 7.0, "self_contained": 7.0, "emotion": 7.0, "overall": 7.0}
    defaults.update(kw)
    return MomentScores(**defaults)


def _make_moment(start: float, end: float, overall: float = 7.0) -> Moment:
    return Moment(
        start=start,
        end=end,
        title="Test Moment",
        hook="Hook line.",
        reason="Good reason.",
        scores=_make_scores(overall=overall),
    )


def _make_transcript(duration: float = 300.0, n_segments: int = 10) -> Transcript:
    segs = []
    step = duration / n_segments
    for i in range(n_segments):
        s = round(i * step, 2)
        e = round(s + step - 0.5, 2)
        segs.append(_make_segment(i, s, e))
    return Transcript(language="en", duration=duration, segments=segs)


def _fake_moment_list(moments: list[Moment]) -> MomentList:
    return MomentList(moments=moments)


# ---------------------------------------------------------------------------
# Schema tests
# ---------------------------------------------------------------------------


class TestSchemas:
    def test_moment_scores_clamp(self) -> None:
        """MomentScores clamps values outside 0-10."""
        s = MomentScores(hook_strength=15.0, self_contained=-3.0, emotion=5.0, overall=12.0)
        assert s.hook_strength == 10.0
        assert s.self_contained == 0.0
        assert s.overall == 10.0

    def test_moment_duration_property(self) -> None:
        m = _make_moment(10.0, 50.0)
        assert abs(m.duration - 40.0) < 0.01

    def test_moment_list_validation(self) -> None:
        ml = MomentList(moments=[_make_moment(0.0, 45.0)])
        assert len(ml.moments) == 1

    def test_moment_missing_field_raises(self) -> None:
        with pytest.raises(ValidationError):
            Moment(
                start=0.0,
                end=40.0,
                # title missing
                hook="Hook",
                reason="Reason",
                scores=_make_scores(),
            )


# ---------------------------------------------------------------------------
# Word-boundary snapping tests
# ---------------------------------------------------------------------------


class TestBoundarySnapping:
    def _words(self) -> list[Word]:
        # 0.0-1.0, 1.5-2.5, 10.0-11.0, 50.0-51.0
        return [
            _make_word("first", 0.0, 1.0),
            _make_word("second", 1.5, 2.5),
            _make_word("third", 10.0, 11.0),
            _make_word("fourth", 50.0, 51.0),
        ]

    def test_snap_start_exact(self) -> None:
        words = self._words()
        assert snap_to_word_boundary(1.5, words, snap_start=True) == 1.5

    def test_snap_start_near(self) -> None:
        words = self._words()
        result = snap_to_word_boundary(1.3, words, snap_start=True)
        assert result == 1.5  # nearest word.start is 1.5

    def test_snap_end_near(self) -> None:
        words = self._words()
        result = snap_to_word_boundary(10.8, words, snap_start=False)
        assert result == 11.0  # nearest word.end is 11.0

    def test_snap_beyond_max_unchanged(self) -> None:
        words = self._words()
        # 20.0 is 10 seconds from nearest (10.0 or 11.0); > default 3s limit
        result = snap_to_word_boundary(20.0, words, snap_start=True, max_snap_seconds=3.0)
        assert result == 20.0

    def test_snap_empty_words(self) -> None:
        assert snap_to_word_boundary(5.0, [], snap_start=True) == 5.0


# ---------------------------------------------------------------------------
# Duration filtering tests
# ---------------------------------------------------------------------------


class TestDurationFilter:
    def test_valid_30s(self) -> None:
        assert _duration_ok(_make_moment(0.0, 30.0))

    def test_valid_60s(self) -> None:
        assert _duration_ok(_make_moment(0.0, 60.0))

    def test_just_outside_with_tolerance(self) -> None:
        # 28s is within 2s tolerance of 30s minimum
        assert _duration_ok(_make_moment(0.0, 28.0), tolerance=2.0)

    def test_too_short(self) -> None:
        assert not _duration_ok(_make_moment(0.0, 20.0), tolerance=2.0)

    def test_too_long(self) -> None:
        assert not _duration_ok(_make_moment(0.0, 65.0), tolerance=2.0)


# ---------------------------------------------------------------------------
# Overlap rejection tests
# ---------------------------------------------------------------------------


class TestOverlapRejection:
    def test_no_overlap(self) -> None:
        a = _make_moment(0.0, 40.0, overall=9.0)
        b = _make_moment(50.0, 90.0, overall=8.0)
        assert _overlap_fraction(a, b) == 0.0

    def test_full_overlap(self) -> None:
        a = _make_moment(0.0, 40.0, overall=9.0)
        b = _make_moment(5.0, 35.0, overall=8.0)
        frac = _overlap_fraction(a, b)
        # b (30s) is entirely inside a; fraction = 30/30 = 1.0
        assert abs(frac - 1.0) < 0.01

    def test_partial_overlap(self) -> None:
        a = _make_moment(0.0, 40.0)  # 40s
        b = _make_moment(30.0, 60.0)  # 30s, overlaps a by 10s
        frac = _overlap_fraction(a, b)
        # overlap = 10, shorter = 30, frac = 10/30 ≈ 0.33
        assert abs(frac - 10 / 30) < 0.01


# ---------------------------------------------------------------------------
# filter_and_rank integration tests
# ---------------------------------------------------------------------------


class TestFilterAndRank:
    def test_keeps_top_n(self) -> None:
        transcript = _make_transcript(600.0, 20)
        # 15 non-overlapping moments spread across the video
        moments = [
            _make_moment(float(i * 60), float(i * 60 + 45), overall=float(i)) for i in range(15)
        ]
        result = filter_and_rank(moments, transcript, top_n=10)
        assert len(result) <= 10

    def test_rejects_bad_duration(self) -> None:
        transcript = _make_transcript(300.0, 10)
        too_short = _make_moment(0.0, 10.0)  # 10s — rejected
        good = _make_moment(50.0, 90.0)  # 40s — ok
        result = filter_and_rank([too_short, good], transcript, top_n=10)
        assert any(abs(m.start - 50.0) < 0.5 for m in result)
        assert all(m.duration >= 25.0 for m in result)  # 30-tol

    def test_rejects_heavy_overlap(self) -> None:
        transcript = _make_transcript(300.0, 10)
        best = _make_moment(0.0, 45.0, overall=9.0)
        overlapping = _make_moment(5.0, 44.0, overall=5.0)  # almost fully inside best
        result = filter_and_rank([best, overlapping], transcript, top_n=10)
        # Should keep best, discard overlapping
        assert len(result) == 1
        assert abs(result[0].scores.overall - 9.0) < 0.01

    def test_sorted_by_score(self) -> None:
        transcript = _make_transcript(600.0, 20)
        moments = [
            _make_moment(float(i * 60), float(i * 60 + 40), overall=float(i + 1)) for i in range(5)
        ]
        result = filter_and_rank(moments, transcript, top_n=10)
        scores = [m.scores.overall for m in result]
        assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------
# Chunking tests
# ---------------------------------------------------------------------------


class TestChunking:
    def test_single_chunk_small_transcript(self) -> None:
        transcript = _make_transcript(60.0, 3)
        chunks = _chunk_transcript(transcript, max_chars=100_000)
        assert len(chunks) == 1

    def test_multiple_chunks_large_transcript(self) -> None:
        transcript = _make_transcript(3600.0, 100)
        chunks = _chunk_transcript(transcript, max_chars=500)
        assert len(chunks) > 1

    def test_overlap_between_chunks(self) -> None:
        transcript = _make_transcript(3600.0, 20)
        chunks = _chunk_transcript(transcript, max_chars=200)
        if len(chunks) > 1:
            last_of_first = chunks[0][-1]
            first_of_second = chunks[1][0]
            # overlap means first_of_second should not be right after last_of_first
            assert first_of_second.start <= last_of_first.start


# ---------------------------------------------------------------------------
# Pipeline test with fake LLM
# ---------------------------------------------------------------------------


class TestSelectMomentsWithFakeLLM:
    def _build_fake_moments(self, n: int = 15) -> list[Moment]:
        return [
            _make_moment(float(i * 50), float(i * 50 + 40), overall=float(i + 1)) for i in range(n)
        ]

    def test_select_moments_uses_cache(self, tmp_path: Path) -> None:
        """If moments.json already has the right cache key, skip the LLM."""
        transcript = _make_transcript(600.0, 20)

        from backend.app.config import get_settings
        from backend.app.llm.prompts import PROMPT_VERSION
        from backend.app.pipeline.select_moments import _transcript_cache_key

        settings = get_settings()
        cache_key = _transcript_cache_key(transcript, settings.gemini_model, PROMPT_VERSION)
        fake_m = self._build_fake_moments(5)
        payload = {
            "_cache_key": cache_key,
            "_model": settings.gemini_model,
            "_prompt_version": PROMPT_VERSION,
            "moments": [m.model_dump() for m in fake_m],
        }
        (tmp_path / "moments.json").write_text(json.dumps(payload), encoding="utf-8")

        called = []
        with patch("backend.app.pipeline.select_moments.call_llm_json") as mock_llm:
            mock_llm.side_effect = lambda *a, **k: called.append(1)
            result = select_moments(transcript, output_dir=tmp_path)

        assert len(called) == 0, "LLM should NOT be called when cache is valid"
        assert len(result) == 5

    def test_select_moments_calls_llm_no_cache(self, tmp_path: Path) -> None:
        """With no cache, the LLM should be called and results filtered."""
        transcript = _make_transcript(600.0, 20)
        fake_moments = self._build_fake_moments(15)
        fake_response = MomentList(moments=fake_moments)

        with patch("backend.app.pipeline.select_moments.call_llm_json") as mock_llm:
            mock_llm.return_value = fake_response
            result = select_moments(transcript, output_dir=tmp_path, top_n=10)

        assert mock_llm.called
        assert len(result) <= 10
        # moments.json should be written
        assert (tmp_path / "moments.json").exists()

    def test_russian_moment_prompt_identifies_spoken_language(self) -> None:
        transcript = _make_transcript(600.0, 20).model_copy(update={"language": "ru"})
        fake_response = MomentList(moments=self._build_fake_moments(15))

        with patch("backend.app.pipeline.select_moments.call_llm_json") as mock_llm:
            mock_llm.return_value = fake_response
            select_moments(transcript, top_n=10)

        prompt = mock_llm.call_args.args[0]
        assert "spoken language is Russian" in prompt
        assert "Keep each moment's quoted hook in the spoken language" in prompt

    def test_select_moments_fewer_than_10(self, tmp_path: Path) -> None:
        """Short videos may produce fewer than 10 valid moments — that is OK."""
        transcript = _make_transcript(120.0, 5)
        # Only 2 candidates that are valid 30-60s clips
        fake_moments = [
            _make_moment(0.0, 45.0, overall=8.0),
            _make_moment(60.0, 105.0, overall=7.0),
        ]
        fake_response = MomentList(moments=fake_moments)

        with patch("backend.app.pipeline.select_moments.call_llm_json") as mock_llm:
            mock_llm.return_value = fake_response
            result = select_moments(transcript, output_dir=tmp_path, top_n=10)

        assert len(result) <= 2


# ---------------------------------------------------------------------------
# Optional live integration test
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("GEMINI_API_KEY"),
    reason="GEMINI_API_KEY not set — skipping live Gemini test",
)
def test_live_gemini_select_moments(tmp_path: Path) -> None:
    """Real API call against Gemini using the actual transcript if available."""
    transcript_path = Path("storage/work/job_2418a429da25/transcript.json")
    if transcript_path.exists():
        transcript = Transcript.model_validate_json(transcript_path.read_text(encoding="utf-8"))
    else:
        transcript = _make_transcript(300.0, 15)

    moments = select_moments(transcript, output_dir=tmp_path, top_n=5, n_candidates=8)
    assert len(moments) >= 1
    for m in moments:
        assert m.duration >= 25.0
        assert m.scores.overall >= 0.0
