"""Stage 1: Speech-to-text transcription with word-level timestamps.

Uses FFmpeg to extract 16 kHz mono audio and faster-whisper on CPU (int8)
to generate word-level timestamps without needing an NVIDIA GPU.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import logging
import subprocess
import sys
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
from faster_whisper import WhisperModel

from backend.app.config import get_settings
from backend.app.schemas import Segment, Transcript, Word

logger = logging.getLogger(__name__)


class AudioExtractionError(RuntimeError):
    """Raised when audio cannot be extracted from a video."""

    pass


class NoAudioTrackError(AudioExtractionError, ValueError):
    """Raised when the video file contains no audio track."""

    pass


# Global in-memory cache for loaded Whisper models to avoid re-loading on multiple calls
_LOADED_MODELS: dict[tuple[str, str, str], WhisperModel] = {}


def compute_file_hash(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Calculate the SHA-256 hash of a file for caching.

    Args:
        file_path: Path to the target file.
        chunk_size: Byte size read per iteration (default: 1 MB).

    Returns:
        Hexadecimal SHA-256 string.
    """
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def check_audio_stream(video_path: Path) -> bool:
    """Check if the video contains at least one audio stream using ffprobe.

    Args:
        video_path: Path to the video file.

    Returns:
        True if an audio stream exists, False otherwise.

    Raises:
        AudioExtractionError: If ffprobe fails to run on the file.
    """
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "json",
        str(video_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as err:
        raise AudioExtractionError("ffprobe executable was not found in PATH.") from err

    if result.returncode != 0:
        raise AudioExtractionError(f"Failed to probe '{video_path.name}': {result.stderr.strip()}")

    try:
        data: dict[str, Any] = json.loads(result.stdout)
        streams = data.get("streams", [])
        return len(streams) > 0
    except json.JSONDecodeError:
        return False


def extract_audio(video_path: Path, output_wav_path: Path) -> Path:
    """Extract a 16 kHz mono 16-bit PCM WAV audio file from the video using FFmpeg.

    Args:
        video_path: Path to the input video.
        output_wav_path: Destination path for extracted audio.

    Returns:
        Path to the extracted WAV file.

    Raises:
        FileNotFoundError: If the input video file does not exist.
        NoAudioTrackError: If the video does not contain an audio track.
        AudioExtractionError: If FFmpeg fails to extract audio.
    """
    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    # 1. Verify that the video actually contains an audio stream
    if not check_audio_stream(video_path):
        raise NoAudioTrackError(
            f"No audio stream found in '{video_path.name}'. Video must contain audio to transcribe."
        )

    output_wav_path.parent.mkdir(parents=True, exist_ok=True)

    # 2. Extract 16 kHz mono WAV using FFmpeg
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(output_wav_path),
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as err:
        raise AudioExtractionError("ffmpeg executable was not found in PATH.") from err

    if result.returncode != 0:
        raise AudioExtractionError(f"FFmpeg audio extraction failed: {result.stderr.strip()}")

    if not output_wav_path.exists() or output_wav_path.stat().st_size == 0:
        raise AudioExtractionError(f"Extracted audio file is missing or empty: {output_wav_path}")

    return output_wav_path


def load_audio_waveform(wav_path: Path) -> np.ndarray:
    """Load a 16 kHz mono 16-bit PCM WAV file into a float32 numpy array.

    Avoids pyav decoding issues by directly reading the 16-bit PCM data and
    normalizing it to float32 in [-1.0, 1.0] for faster-whisper.

    Args:
        wav_path: Path to the 16 kHz mono WAV file.

    Returns:
        1D float32 numpy array of audio samples.
    """
    with wave.open(str(wav_path), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise AudioExtractionError(
            f"Expected 16-bit PCM audio, got sample width: {sampwidth * 8} bits."
        )

    audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if n_channels > 1:
        audio = audio.reshape(-1, n_channels).mean(axis=1)

    return audio


def get_whisper_model(
    model_name: str = "base",
    device: str = "cpu",
    compute_type: str = "int8",
) -> WhisperModel:
    """Load or retrieve a cached faster-whisper WhisperModel instance.

    Args:
        model_name: Model size or repo id (e.g., 'base', 'small').
        device: Target execution device ('cpu').
        compute_type: Quantization type ('int8').

    Returns:
        An initialized WhisperModel instance.
    """
    key = (model_name, device, compute_type)
    if key not in _LOADED_MODELS:
        print(f"[Whisper] Loading model '{model_name}' on {device} ({compute_type})...", flush=True)
        print(
            "[Whisper] (First-time usage downloads weights automatically from Hugging Face)",
            flush=True,
        )
        _LOADED_MODELS[key] = WhisperModel(model_name, device=device, compute_type=compute_type)
        print(f"[Whisper] Model '{model_name}' loaded successfully.", flush=True)
    return _LOADED_MODELS[key]


def transcribe_video(
    video_path: str | Path,
    *,
    job_id: str | None = None,
    model_name: str | None = None,
    language: str | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> Transcript:
    """Transcribe a video to word-level timestamps JSON using faster-whisper.

    Extracts 16 kHz mono audio via FFmpeg, checks for cached results based on video
    hash, transcribes speech with word timestamps and VAD filtering, validates
    against Pydantic schemas, and saves to storage/work/<job_id>/transcript.json.

    Args:
        video_path: Path to the input video.
        job_id: Unique job identifier. If None, derived from video file hash.
        model_name: Whisper model size override (default: from .env or 'base').
        language: Language override (e.g., 'en'). If None, auto-detected.
        progress_callback: Optional callable accepting (percent: float, message: str).

    Returns:
        Validated Transcript object containing word-level timestamps.

    Raises:
        FileNotFoundError: If video file is missing.
        NoAudioTrackError: If video has no audio track.
        AudioExtractionError: If audio extraction fails.
    """
    settings = get_settings()
    video_path = Path(video_path).resolve()
    if not video_path.exists() or not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    # Determine model and language settings
    selected_model = (model_name or settings.whisper_model or "base").strip().lower()
    selected_lang = language if language is not None else settings.whisper_language
    if selected_lang == "auto":
        selected_lang = None
    if selected_lang:
        selected_lang = selected_lang.strip().lower()
        if not selected_lang:
            selected_lang = None

    if progress_callback:
        progress_callback(2.0, "Hashing video file for cache validation...")

    # Calculate video file hash for caching
    video_hash = compute_file_hash(video_path)

    # Resolve job directory and output paths
    effective_job_id = job_id or f"job_{video_hash[:12]}"
    job_dir = settings.work_path / effective_job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    target_transcript_path = job_dir / "transcript.json"

    # Check cache by video hash, model, and language
    cache_dir = settings.work_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = f"{video_hash}_{selected_model}_{selected_lang or 'auto'}"
    cache_file = cache_dir / f"{cache_key}.json"

    if cache_file.exists():
        if progress_callback:
            progress_callback(10.0, "Found cached transcript, loading...")
        try:
            cached_data = cache_file.read_text(encoding="utf-8")
            transcript = Transcript.model_validate_json(cached_data)
            if transcript.speech_seconds is None or transcript.speech_coverage is None:
                transcript = _with_speech_coverage(transcript)

            # Ensure the target job path also has the file
            if target_transcript_path != cache_file:
                target_transcript_path.write_text(
                    transcript.model_dump_json(indent=2), encoding="utf-8"
                )

            if progress_callback:
                progress_callback(100.0, "Transcript loaded from cache.")
            return transcript
        except Exception as err:
            logger.warning("Failed to parse cached transcript, re-transcribing: %s", err)

    # 1. Audio extraction
    if progress_callback:
        progress_callback(8.0, "Extracting 16 kHz mono audio via FFmpeg...")

    temp_wav = job_dir / f"temp_audio_{uuid4().hex[:8]}.wav"
    try:
        extract_audio(video_path, temp_wav)
        audio_waveform = load_audio_waveform(temp_wav)

        # 2. Model loading
        if progress_callback:
            progress_callback(20.0, f"Loading Whisper model '{selected_model}' on CPU...")

        model = get_whisper_model(
            model_name=selected_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )

        # 3. Transcription with VAD and word-level timestamps
        if progress_callback:
            progress_callback(30.0, "Transcribing speech and extracting word timestamps...")

        transcribe_options: dict[str, Any] = {
            "language": selected_lang,
            "word_timestamps": True,
            "vad_filter": True,
            "vad_parameters": {
                "threshold": settings.whisper_vad_threshold,
                "min_silence_duration_ms": settings.whisper_vad_min_silence_ms,
                "speech_pad_ms": settings.whisper_vad_speech_pad_ms,
            },
        }
        if "multilingual" in inspect.signature(model.transcribe).parameters:
            transcribe_options["multilingual"] = True
        segments_iter, info = model.transcribe(
            audio_waveform,
            **transcribe_options,
        )

        total_duration = float(info.duration) if info.duration else 0.0
        detected_language = str(info.language) if info.language else (selected_lang or "en")

        segments: list[Segment] = []
        for seg in segments_iter:
            words: list[Word] = []
            if seg.words:
                for w in seg.words:
                    words.append(
                        Word(
                            text=w.word.strip(),
                            start=round(float(w.start), 3),
                            end=round(float(w.end), 3),
                            probability=round(float(w.probability), 3),
                        )
                    )

            segments.append(
                Segment(
                    id=int(seg.id),
                    text=seg.text.strip(),
                    start=round(float(seg.start), 3),
                    end=round(float(seg.end), 3),
                    words=words,
                )
            )

            # Report intermediate progress based on audio timestamp
            if total_duration > 0 and progress_callback:
                progress_pct = 30.0 + min(65.0, (seg.end / total_duration) * 65.0)
                progress_callback(
                    round(progress_pct, 1),
                    f"Transcribing... {round(seg.end, 1)}s / {round(total_duration, 1)}s",
                )

        if total_duration <= 0.0 and segments:
            total_duration = max(seg.end for seg in segments)

        transcript = Transcript(
            language=detected_language,
            duration=round(float(audio_waveform.size / 16000), 3),
            segments=segments,
        )
        transcript = _with_speech_coverage(transcript)
        logger.info(
            "Speech coverage: %.2f of %.2f seconds (%.1f%%)",
            transcript.speech_seconds or 0.0,
            transcript.duration,
            transcript.speech_coverage or 0.0,
        )

        # 4. Save transcript to job folder and cache
        if progress_callback:
            progress_callback(96.0, "Saving transcript JSON and updating cache...")

        serialized_json = transcript.model_dump_json(indent=2)
        target_transcript_path.write_text(serialized_json, encoding="utf-8")
        cache_file.write_text(serialized_json, encoding="utf-8")

        if progress_callback:
            progress_callback(100.0, "Transcription completed successfully.")

        return transcript

    finally:
        # 5. Clean up temporary audio files
        if temp_wav.exists():
            try:
                temp_wav.unlink(missing_ok=True)
            except OSError as err:
                logger.warning("Could not delete temporary WAV file: %s", err)


def _with_speech_coverage(transcript: Transcript) -> Transcript:
    """Compute voiced word-time coverage as a percentage of full video audio."""
    intervals = sorted(
        (word.start, word.end)
        for segment in transcript.segments
        for word in segment.words
        if word.end > word.start
    )
    speech_seconds = 0.0
    if intervals:
        start, end = intervals[0]
        for next_start, next_end in intervals[1:]:
            if next_start <= end:
                end = max(end, next_end)
            else:
                speech_seconds += end - start
                start, end = next_start, next_end
        speech_seconds += end - start
    coverage = (
        min(100.0, speech_seconds / transcript.duration * 100) if transcript.duration else 0.0
    )
    return transcript.model_copy(
        update={"speech_seconds": round(speech_seconds, 3), "speech_coverage": round(coverage, 1)}
    )


def main() -> None:
    """CLI runner for Stage 1 transcription."""
    parser = argparse.ArgumentParser(
        description="Transcribe video to word-level timestamps JSON using faster-whisper on CPU."
    )
    parser.add_argument("video_path", type=str, help="Path to input video (e.g. test.mp4)")
    parser.add_argument("--job-id", type=str, default=None, help="Optional job folder ID")
    parser.add_argument(
        "--model", type=str, default=None, help="Whisper model override (e.g. base)"
    )
    parser.add_argument(
        "--language", type=str, default=None, help="Language code override (e.g. en)"
    )
    args = parser.parse_args()

    video_file = Path(args.video_path)
    if not video_file.exists():
        print(f"[ERROR] Input video not found: {video_file}")
        sys.exit(1)

    print("=" * 65)
    print(" Clipper Transcribe - Stage 1")
    print(f" Input:  {video_file.name}")
    print("=" * 65)

    start_wall = time.perf_counter()

    def on_progress(pct: float, msg: str) -> None:
        elapsed = time.perf_counter() - start_wall
        print(f"[{pct:5.1f}%] {msg} ({elapsed:.1f}s)", flush=True)

    try:
        transcript = transcribe_video(
            video_file,
            job_id=args.job_id,
            model_name=args.model,
            language=args.language,
            progress_callback=on_progress,
        )
    except Exception as exc:
        print(f"\n[ERROR] Transcription failed: {exc}", flush=True)
        sys.exit(1)

    total_time = time.perf_counter() - start_wall
    all_words = [w for seg in transcript.segments for w in seg.words]

    print("\n" + "=" * 65, flush=True)
    print(" Transcription Summary", flush=True)
    print("=" * 65, flush=True)
    print(f" Total Processing Time: {total_time:.2f} seconds", flush=True)
    print(f" Detected Language:     {transcript.language}", flush=True)
    print(f" Audio Duration:        {transcript.duration:.2f} seconds", flush=True)
    print(f" Total Segments:        {len(transcript.segments)}", flush=True)
    print(f" Total Words:           {len(all_words)}", flush=True)
    print("\nFirst 5 Transcribed Words:", flush=True)
    for idx, word in enumerate(all_words[:5], 1):
        print(
            f"  {idx}. '{word.text}' [{word.start:.2f}s -> {word.end:.2f}s] "
            f"(probability: {word.probability:.2f})",
            flush=True,
        )
    print("=" * 65, flush=True)


if __name__ == "__main__":
    main()
