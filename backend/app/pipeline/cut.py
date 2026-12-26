"""Create browser-ready, frame-accurate MP4 clips from selected moments."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.app.config import get_settings
from backend.app.schemas import Moment

ProgressCallback = Callable[[float, str], None]


class ClipCutError(RuntimeError):
    """Raised when FFmpeg or output verification fails for a clip."""


def _probe(path: Path) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=get_settings().ffmpeg_timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClipCutError(f"ffprobe timed out while inspecting '{path.name}'") from exc
    return json.loads(result.stdout)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug[:64] or "clip"


def clip_output_path(output_dir: Path, index: int, moment: Moment) -> Path:
    """Return the stable numbered filename used for one moment's horizontal clip."""
    if index < 1:
        raise ValueError("Clip index must be positive.")
    return output_dir / f"{index:02d}_{_slug(moment.title)}.mp4"


def cut_clip(
    video_path: Path,
    moment: Moment,
    output_clip_path: Path,
    *,
    padding_seconds: float | None = None,
    tolerance_seconds: float = 1.0,
) -> Path:
    """Re-encode one moment and verify duration plus audio/video streams."""
    settings = get_settings()
    padding = settings.clip_padding_seconds if padding_seconds is None else padding_seconds
    source = _probe(video_path)
    source_duration = float(source.get("format", {}).get("duration", 0))
    start = max(0.0, moment.start - padding)
    end = min(source_duration, moment.end + padding)
    requested_duration = end - start
    if requested_duration <= 0:
        raise ClipCutError(f"Invalid clip interval {moment.start:.3f}-{moment.end:.3f}s")
    output_clip_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video_path),
        "-t",
        f"{requested_duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(output_clip_path),
    ]
    try:
        subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
            timeout=settings.ffmpeg_timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClipCutError(
            f"FFmpeg timed out while cutting '{moment.title}' after "
            f"{settings.ffmpeg_timeout_seconds} seconds"
        ) from exc
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout or str(exc)).strip()
        raise ClipCutError(f"FFmpeg failed for '{moment.title}': {message}") from exc
    except FileNotFoundError as exc:
        raise ClipCutError(
            "FFmpeg was not found. Install FFmpeg and ensure it is on PATH."
        ) from exc
    try:
        output = _probe(output_clip_path)
        streams = output.get("streams", [])
        kinds = {stream.get("codec_type") for stream in streams}
        duration = float(output.get("format", {}).get("duration", 0))
        if not {"video", "audio"}.issubset(kinds):
            raise ClipCutError(
                f"Bad clip '{output_clip_path.name}': audio and video are both required"
            )
        if abs(duration - requested_duration) > tolerance_seconds:
            raise ClipCutError(
                f"Bad clip '{output_clip_path.name}': duration {duration:.2f}s, "
                f"expected {requested_duration:.2f}s (tolerance {tolerance_seconds:.2f}s)"
            )
    except (subprocess.CalledProcessError, json.JSONDecodeError, ValueError) as exc:
        message = getattr(exc, "stderr", None) or str(exc)
        raise ClipCutError(f"Could not verify clip '{output_clip_path.name}': {message}") from exc
    return output_clip_path


def cut_moments(
    video_path: Path,
    moments_path: Path,
    output_dir: Path,
    *,
    padding_seconds: float | None = None,
    progress_callback: ProgressCallback | None = None,
) -> list[Path]:
    """Load selected moments, cut them sequentially, and report per-clip progress."""
    raw = json.loads(moments_path.read_text(encoding="utf-8"))
    values = raw.get("moments", raw) if isinstance(raw, dict) else raw
    moments = [Moment.model_validate(item) for item in values]
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    total = len(moments)
    for index, moment in enumerate(moments, 1):
        destination = clip_output_path(output_dir, index, moment)
        if progress_callback:
            progress_callback(
                (index - 1) / max(total, 1) * 100, f"Cutting clip {index}/{total}: {moment.title}"
            )
        paths.append(cut_clip(video_path, moment, destination, padding_seconds=padding_seconds))
        if progress_callback:
            progress_callback(
                index / max(total, 1) * 100, f"Finished clip {index}/{total}: {moment.title}"
            )
    return paths


def main() -> None:
    """CLI: python -m app.pipeline.cut <video> <moments.json>."""
    parser = argparse.ArgumentParser(description="Stage 3: cut selected moments to MP4 clips")
    parser.add_argument("video", type=Path)
    parser.add_argument("moments_json", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    destination = args.output_dir or get_settings().outputs_path / "cli" / "clips"
    try:
        paths = cut_moments(
            args.video,
            args.moments_json,
            destination,
            progress_callback=lambda pct, msg: print(f"[{pct:5.1f}%] {msg}", flush=True),
        )
        print(f"Created {len(paths)} clips in {destination}")
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
