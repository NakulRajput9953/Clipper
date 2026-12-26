"""Command-line and module alias for Stage 1 transcription.

Re-exports transcribe_video and provides the main CLI entrypoint when running
as 'uv run python -m app.pipeline.transcribe <video_path>'.
"""

from backend.app.pipeline.transcribe import (
    AudioExtractionError,
    NoAudioTrackError,
    check_audio_stream,
    compute_file_hash,
    extract_audio,
    get_whisper_model,
    load_audio_waveform,
    main,
    transcribe_video,
)

__all__ = [
    "AudioExtractionError",
    "NoAudioTrackError",
    "check_audio_stream",
    "compute_file_hash",
    "extract_audio",
    "get_whisper_model",
    "load_audio_waveform",
    "main",
    "transcribe_video",
]

if __name__ == "__main__":
    main()
