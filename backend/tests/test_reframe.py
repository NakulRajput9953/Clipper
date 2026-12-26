"""Stage 4 tests using a tiny FFmpeg-generated audio/video clip."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.pipeline import reframe


@pytest.fixture
def tiny_av_video(tmp_path: Path) -> Path:
    """Create a short horizontal clip with a sine-wave audio track."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required")
    source = tmp_path / "tiny.mp4"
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
            "color=c=blue:s=320x240:r=25:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return source


def _no_face_samples(
    _path: Path, _sample_fps: float, _callback: object
) -> tuple[list[float], list[list[reframe.FaceBox]], int, int, float, float]:
    return [0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75], [[] for _ in range(8)], 8, 320, 240.0, 2.0


def test_smoothing_removes_small_jitter() -> None:
    smoothed = reframe.smooth_positions([0.5, 0.51, 0.49, 0.8], dead_zone=0.03, alpha=0.25)
    assert smoothed[:3] == [0.5, 0.5, 0.5]
    assert smoothed[3] == pytest.approx(0.575)


def test_no_face_uses_center_then_holds_last_position() -> None:
    xs, ys, _ = reframe._target_centers(
        [0.0, 0.25, 0.5],
        [[], [(300.0, 100.0, 80.0, 80.0)], []],
        640,
        360,
        dead_zone=0.01,
        max_pan_per_second=10_000,
    )
    assert (xs[0], ys[0]) == (320, 180)
    assert (xs[2], ys[2]) == (xs[1], ys[1])


def test_reframe_output_is_vertical_with_audio_and_no_face_fallback(
    tiny_av_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reframe, "_sample_faces", _no_face_samples)
    stats: dict[str, int] = {}
    progress: list[float] = []
    output = reframe.reframe_clip(
        tiny_av_video,
        tmp_path / "vertical.mp4",
        stats=stats,
        fit_mode="fill",
        progress_callback=lambda percent, _message: progress.append(percent),
    )
    probe = json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
    stream_types = {stream["codec_type"] for stream in probe["streams"]}
    assert (video["width"], video["height"]) == (1080, 1920)
    assert video["codec_name"] == "h264"
    assert video["pix_fmt"] == "yuv420p"
    assert float(video["avg_frame_rate"].split("/")[0]) / float(
        video["avg_frame_rate"].split("/")[1]
    ) == pytest.approx(25.0)
    assert {"video", "audio"}.issubset(stream_types)
    assert (
        next(stream for stream in probe["streams"] if stream["codec_type"] == "audio")["codec_name"]
        == "aac"
    )
    assert abs(float(probe["format"]["duration"]) - 2.0) < 0.25
    assert stats["no_face_frames"] == stats["sampled_frames"] == 8
    assert progress == sorted(progress)
    assert progress[-1] == 100.0


def test_fit_blur_outputs_portrait_video_with_audio(
    tiny_av_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reframe, "_sample_faces", _no_face_samples)
    output = reframe.reframe_clip(tiny_av_video, tmp_path / "blur.mp4", fit_mode="fit_blur")
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(result.stdout)["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert any(stream["codec_type"] == "audio" for stream in streams)
