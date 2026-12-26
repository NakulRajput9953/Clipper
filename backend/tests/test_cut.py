"""Small FFmpeg-generated fixtures exercise clip encoding and validation."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.pipeline.cut import cut_clip, cut_moments
from backend.app.schemas import Moment, MomentScores


@pytest.fixture
def tiny_av_video(tmp_path: Path) -> Path:
    """Generate a five-second test file with both video and audio streams."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required")
    path = tmp_path / "tiny.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:r=25:d=5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=5",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return path


def _moment(start: float = 1.0, end: float = 3.0) -> Moment:
    return Moment(
        start=start,
        end=end,
        title="A clear test hook",
        hook="Here is the hook",
        reason="Short generated fixture",
        scores=MomentScores(hook_strength=8, self_contained=8, emotion=7, overall=8),
    )


def test_cut_clip_reencodes_and_has_audio_video(tiny_av_video: Path, tmp_path: Path) -> None:
    result = cut_clip(tiny_av_video, _moment(), tmp_path / "01_test.mp4", padding_seconds=0)
    assert result.is_file()
    probe = json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(result)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert {stream["codec_type"] for stream in probe["streams"]} >= {"audio", "video"}
    assert probe["format"]["format_name"].startswith("mov")
    assert abs(float(probe["format"]["duration"]) - 2.0) < 0.25


def test_cut_moments_saves_numbered_slugged_outputs(tiny_av_video: Path, tmp_path: Path) -> None:
    moments_path = tmp_path / "moments.json"
    moments_path.write_text(json.dumps({"moments": [_moment().model_dump()]}), encoding="utf-8")
    progress: list[float] = []
    paths = cut_moments(
        tiny_av_video,
        moments_path,
        tmp_path / "clips",
        padding_seconds=0,
        progress_callback=lambda percent, _message: progress.append(percent),
    )
    assert paths[0].name == "01_a_clear_test_hook.mp4"
    assert progress == [0.0, 100.0]
