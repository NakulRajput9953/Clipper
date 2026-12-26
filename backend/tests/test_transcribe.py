"""Tests for Stage 1 speech-to-text transcription.

Validates schema constraints for Word, Segment, and Transcript, confirms
that videos without audio raise NoAudioTrackError, and tests transcription
and cache reuse on test.mp4.
"""

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.pipeline.transcribe import (
    NoAudioTrackError,
    _with_speech_coverage,
    extract_audio,
    transcribe_video,
)
from backend.app.schemas import (
    FullTranscript,
    Segment,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
    Word,
)


def test_word_schema_validation() -> None:
    """Validate Word schema fields and backward-compatible aliases."""
    # Standard creation
    w = Word(text="hello", start=0.5, end=0.9, probability=0.95)
    assert w.text == "hello"
    assert w.word == "hello"
    assert w.start == 0.5
    assert w.end == 0.9
    assert w.probability == 0.95

    # Creation with legacy 'word' keyword
    legacy_w = TranscriptWord(word="world", start=1.0, end=1.4, probability=0.88)
    assert legacy_w.text == "world"
    assert legacy_w.word == "world"

    # Missing required text
    with pytest.raises(ValidationError):
        Word.model_validate({"start": 0.0, "end": 1.0})


def test_segment_and_transcript_schema() -> None:
    """Validate Segment and Transcript nested hierarchy."""
    words = [
        Word(text="test", start=0.0, end=0.5, probability=0.99),
        Word(text="case", start=0.5, end=1.0, probability=0.97),
    ]
    segment = Segment(id=0, text="test case", start=0.0, end=1.0, words=words)
    transcript = Transcript(language="en", duration=1.0, segments=[segment])

    assert transcript.language == "en"
    assert transcript.duration == 1.0
    assert len(transcript.segments) == 1
    assert len(transcript.segments[0].words) == 2

    # Backward compatibility aliases
    assert isinstance(segment, TranscriptSegment)
    assert isinstance(transcript, FullTranscript)

    # Roundtrip JSON validation
    json_str = transcript.model_dump_json()
    reloaded = Transcript.model_validate_json(json_str)
    assert reloaded.segments[0].words[1].text == "case"


def test_speech_coverage_uses_union_of_word_intervals() -> None:
    transcript = Transcript(
        language="hi",
        duration=10,
        segments=[
            Segment(
                id=0,
                text="one two",
                start=0,
                end=3,
                words=[
                    Word(text="one", start=0, end=2),
                    Word(text="two", start=1, end=3),
                ],
            )
        ],
    )
    measured = _with_speech_coverage(transcript)
    assert measured.speech_seconds == 3
    assert measured.speech_coverage == 30


def test_missing_video_file_raises_error() -> None:
    """Ensure missing video file raises FileNotFoundError."""
    missing_path = Path("storage/work/non_existent_file.mp4")
    with pytest.raises(FileNotFoundError):
        transcribe_video(missing_path)


def test_no_audio_video_raises_error(tmp_path: Path) -> None:
    """Ensure video files without an audio track raise NoAudioTrackError."""
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is required to create this synthetic video.")
    silent_video = tmp_path / "silent_test.mp4"
    dest_wav = tmp_path / "output.wav"

    # Generate a 1-second video with video stream only (no audio) using FFmpeg lavfi
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=1",
        "-c:v",
        "libx264",
        str(silent_video),
    ]
    subprocess.run(cmd, check=True, capture_output=True)

    # Direct audio extraction should fail
    with pytest.raises(NoAudioTrackError):
        extract_audio(silent_video, dest_wav)

    # Full transcription function should also fail with NoAudioTrackError
    with pytest.raises(NoAudioTrackError):
        transcribe_video(silent_video)


def test_transcribe_test_mp4() -> None:
    """Test full transcription on workspace test.mp4 if available."""
    test_video = Path("test.mp4")
    if not test_video.exists():
        pytest.skip("test.mp4 does not exist in workspace root")

    transcript = transcribe_video(test_video)

    assert isinstance(transcript, Transcript)
    assert transcript.duration > 0.0
    assert transcript.language is not None
    assert len(transcript.segments) > 0

    all_words = [w for seg in transcript.segments for w in seg.words]
    assert len(all_words) > 0

    # Ensure words have coherent timestamps and confidence
    for w in all_words[:10]:
        assert w.text != ""
        assert w.end >= w.start
        assert 0.0 <= w.probability <= 1.0


def test_cache_reuse_on_test_mp4() -> None:
    """Verify that transcribing the same video twice reuses the cached transcript."""
    test_video = Path("test.mp4")
    if not test_video.exists():
        pytest.skip("test.mp4 does not exist in workspace root")

    # Second call should complete virtually instantaneously (< 3.0s) from cache
    t0 = time.perf_counter()
    transcript_cached = transcribe_video(test_video)
    elapsed = time.perf_counter() - t0

    assert isinstance(transcript_cached, Transcript)
    assert elapsed < 3.0, f"Cache retrieval was expected to take < 3s, took {elapsed:.2f}s"
