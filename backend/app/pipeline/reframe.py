"""Stage 4: CPU face tracking and vertical H.264 reframing."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from backend.app.config import get_settings

ProgressCallback = Callable[[float, str], None]
FaceBox = tuple[float, float, float, float]
logger = logging.getLogger(__name__)
_YUNET_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/"
    "47534e27c9851bb1128ccc0102f1145e27f23f98/models/"
    "face_detection_yunet/face_detection_yunet_2026may.onnx"
)
_YUNET_SHA256 = "ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0"


class ReframeError(RuntimeError):
    """Raised when detection, FFmpeg rendering, or output validation fails."""


def smooth_positions(
    values: Sequence[float], *, dead_zone: float = 0.035, alpha: float = 0.28
) -> list[float]:
    """Apply a normalized dead zone and EMA to remove small camera movements."""
    if not values:
        return []
    if not 0 <= dead_zone < 1 or not 0 < alpha <= 1:
        raise ValueError("dead_zone must be in [0, 1) and alpha must be in (0, 1].")
    result = [float(values[0])]
    for target in values[1:]:
        current = result[-1]
        if abs(target - current) <= dead_zone:
            result.append(current)
        else:
            result.append(current + alpha * (float(target) - current))
    return result


def _ensure_model() -> Path:
    settings = get_settings()
    model_path = settings.storage_dir / "models" / "face_detection_yunet_2026may.onnx"
    if (
        model_path.is_file()
        and hashlib.sha256(model_path.read_bytes()).hexdigest() == _YUNET_SHA256
    ):
        return model_path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = settings.work_path / "face_detection_yunet_2026may.onnx.part"
    try:
        request = urllib.request.Request(_YUNET_URL, headers={"User-Agent": "Clipper/0.1"})
        with (
            urllib.request.urlopen(request, timeout=60) as response,
            temporary.open("wb") as target,
        ):
            while chunk := response.read(1024 * 1024):
                target.write(chunk)
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        if digest != _YUNET_SHA256:
            raise ReframeError("Downloaded YuNet model failed its SHA-256 check.")
        temporary.replace(model_path)
        return model_path
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        if isinstance(exc, ReframeError):
            raise
        raise ReframeError(f"Could not obtain the YuNet face model: {exc}") from exc


def _load_detector(width: int, height: int) -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise ReframeError(
            "OpenCV is missing. Run `uv sync` to install Stage 4 dependencies."
        ) from exc
    detector = cv2.FaceDetectorYN.create(
        str(_ensure_model()),
        "",
        (320, 320),
        get_settings().face_score_threshold,
        0.3,
        5000,
    )
    detector.setInputSize((width, height))
    return detector


def _probe(path: Path) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=get_settings().ffmpeg_timeout_seconds,
        )
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        detail = f"; ffprobe stderr: {stderr}" if stderr else ""
        raise ReframeError(
            f"Could not inspect '{path.name}' with ffprobe (exit status {exc.returncode}){detail}"
        ) from exc
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ReframeError(f"Could not inspect '{path.name}' with ffprobe: {exc}") from exc


def _sample_faces(
    video_path: Path,
    sample_fps: float,
    progress_callback: ProgressCallback | None,
) -> tuple[list[float], list[list[FaceBox]], int, int, float, float]:
    try:
        import cv2
    except ImportError as exc:
        raise ReframeError(
            "OpenCV is missing. Run `uv sync` to install Stage 4 dependencies."
        ) from exc
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ReframeError(f"Could not open video '{video_path}'.")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if width <= 0 or height <= 0 or fps <= 0 or frame_count <= 0:
        capture.release()
        raise ReframeError(f"Video metadata is invalid for '{video_path.name}'.")
    duration = frame_count / fps
    detection_scale = min(1.0, 1280 / max(width, height))
    detection_width = max(1, round(width * detection_scale))
    detection_height = max(1, round(height * detection_scale))
    detector = _load_detector(detection_width, detection_height)
    timestamps: list[float] = []
    detections: list[list[FaceBox]] = []
    no_face_samples = 0
    sample_count = max(1, math.ceil(duration * sample_fps))
    interval = 1.0 / sample_fps
    try:
        for index in range(sample_count):
            timestamp = min(index * interval, max(0.0, duration - 1.0 / fps))
            capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
            ok, frame = capture.read()
            if not ok:
                continue
            detection_frame = (
                frame
                if detection_scale == 1.0
                else cv2.resize(frame, (detection_width, detection_height))
            )
            _, faces = detector.detect(detection_frame)
            inverse_scale = 1.0 / detection_scale
            boxes = (
                [
                    (
                        float(row[0]) * inverse_scale,
                        float(row[1]) * inverse_scale,
                        float(row[2]) * inverse_scale,
                        float(row[3]) * inverse_scale,
                    )
                    for row in faces
                ]
                if faces is not None
                else []
            )
            timestamps.append(timestamp)
            detections.append(boxes)
            if not boxes:
                no_face_samples += 1
            if progress_callback and (index % max(1, sample_count // 20) == 0):
                progress_callback(
                    index / sample_count * 25, f"Finding faces ({index + 1}/{sample_count} samples)"
                )
    finally:
        capture.release()
    if not timestamps:
        raise ReframeError(f"No video frames could be sampled from '{video_path.name}'.")
    return timestamps, detections, no_face_samples, width, float(height), duration


def _target_centers(
    timestamps: Sequence[float],
    detections: Sequence[Sequence[FaceBox]],
    width: int,
    height: int,
    *,
    dead_zone: float,
    max_pan_per_second: float,
) -> tuple[list[float], list[float], list[FaceBox | None]]:
    centers_x: list[float] = []
    centers_y: list[float] = []
    chosen: list[FaceBox | None] = []
    previous_face: FaceBox | None = None
    previous_x, previous_y = width / 2, height / 2
    for timestamp, faces in zip(timestamps, detections, strict=True):
        selected: FaceBox | None = None
        if faces:
            selected = max(
                faces,
                key=lambda face: _face_score(face, previous_face, width, height),
            )
            x, y, w, h = selected
            desired_x, desired_y = x + w / 2, y + h / 2
            if abs(desired_x - previous_x) <= dead_zone * width:
                desired_x = previous_x
            if abs(desired_y - previous_y) <= dead_zone * height:
                desired_y = previous_y
            elapsed = max(0.0, timestamp - (timestamps[len(centers_x) - 1] if centers_x else 0.0))
            max_delta = max_pan_per_second * elapsed
            desired_x = previous_x + max(-max_delta, min(max_delta, desired_x - previous_x))
            desired_y = previous_y + max(-max_delta, min(max_delta, desired_y - previous_y))
            previous_face = selected
            previous_x, previous_y = desired_x, desired_y
        centers_x.append(previous_x)
        centers_y.append(previous_y)
        chosen.append(selected)
    return centers_x, centers_y, chosen


def _face_score(face: FaceBox, previous_face: FaceBox | None, width: int, height: int) -> float:
    x, y, w, h = face
    area = w * h / (width * height)
    centrality = 1 - min(
        1.0,
        math.hypot((x + w / 2 - width / 2) / width, (y + h / 2 - height / 2) / height),
    )
    continuity = 0.0
    if previous_face:
        px, py, pw, ph = previous_face
        continuity = 0.8 * math.hypot(
            (x + w / 2 - px - pw / 2) / width,
            (y + h / 2 - py - ph / 2) / height,
        )
    return area * 2.0 + centrality * 0.2 - continuity


def _interpolate(
    values: Sequence[float], timestamps: Sequence[float], duration: float, fps: float
) -> list[float]:
    frame_count = max(1, round(duration * fps))
    output: list[float] = []
    sample_index = 0
    for frame_index in range(frame_count):
        timestamp = frame_index / fps
        while sample_index + 1 < len(timestamps) and timestamps[sample_index + 1] < timestamp:
            sample_index += 1
        next_index = min(sample_index + 1, len(timestamps) - 1)
        start_time, end_time = timestamps[sample_index], timestamps[next_index]
        amount = (
            0.0 if end_time <= start_time else (timestamp - start_time) / (end_time - start_time)
        )
        amount = max(0.0, min(1.0, amount))
        output.append(values[sample_index] + (values[next_index] - values[sample_index]) * amount)
    return output


def _expression_path(values: Sequence[float], timestamps: Sequence[float]) -> str:
    if len(values) < 2:
        return f"{values[0]:.3f}"
    expression = f"{values[-1]:.3f}"
    for index in range(len(values) - 2, -1, -1):
        start, end = timestamps[index], timestamps[index + 1]
        delta = values[index + 1] - values[index]
        linear = f"{values[index]:.3f}+({delta:.3f})*(t-{start:.6f})/{end - start:.6f}"
        expression = f"if(lt(t\\,{end:.6f})\\,{linear}\\,{expression})"
    return expression


def _compact_keyframes(
    values: Sequence[float], timestamps: Sequence[float]
) -> tuple[list[float], list[float]]:
    """Keep FFmpeg expressions shallow while retaining sub-second camera glides."""
    max_segments = 75
    stride = max(1, math.ceil(len(values) / max_segments))
    indices = list(range(0, len(values), stride))
    if indices[-1] != len(values) - 1:
        indices.append(len(values) - 1)
    return [values[index] for index in indices], [timestamps[index] for index in indices]


def _make_debug_preview(
    source: Path,
    destination: Path,
    timestamps: Sequence[float],
    detections: Sequence[Sequence[FaceBox]],
    crop_rects: Sequence[tuple[float, float, float, float]],
) -> Path:
    import cv2

    capture = cv2.VideoCapture(str(source))
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    writer = cv2.VideoWriter(
        str(destination), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height)
    )
    if not writer.isOpened():
        capture.release()
        raise ReframeError(f"Could not create debug preview '{destination}'.")
    frame_index = 0
    sample_index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            timestamp = frame_index / fps
            while sample_index + 1 < len(timestamps) and timestamps[sample_index + 1] <= timestamp:
                sample_index += 1
            for x, y, w, h in detections[sample_index]:
                cv2.rectangle(
                    frame, (round(x), round(y)), (round(x + w), round(y + h)), (40, 220, 40), 2
                )
            crop_x, crop_y, crop_w, crop_h = crop_rects[min(frame_index, len(crop_rects) - 1)]
            cv2.rectangle(
                frame,
                (round(crop_x), round(crop_y)),
                (round(crop_x + crop_w), round(crop_y + crop_h)),
                (40, 80, 240),
                3,
            )
            writer.write(frame)
            frame_index += 1
    finally:
        capture.release()
        writer.release()
    return destination


def reframe_clip(
    clip_path: Path,
    output_vertical_path: Path | None = None,
    *,
    fit_mode: str | None = None,
    progress_callback: ProgressCallback | None = None,
    debug_preview: bool = False,
    stats: dict[str, int] | None = None,
) -> Path:
    """Create one vertical MP4 with CPU YuNet tracking, smooth crop, and source audio."""
    settings = get_settings()
    mode = fit_mode or settings.vertical_fit_mode
    if mode not in {"fill", "fit_blur"}:
        raise ValueError("fit_mode must be 'fill' or 'fit_blur'.")
    source = clip_path.resolve()
    vertical_parent = source.parent.parent if source.parent.name == "clips" else source.parent
    destination = output_vertical_path or vertical_parent / "vertical" / source.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_info = _probe(source)
    video_stream = next(
        (s for s in source_info.get("streams", []) if s.get("codec_type") == "video"), None
    )
    audio_stream = next(
        (s for s in source_info.get("streams", []) if s.get("codec_type") == "audio"), None
    )
    if video_stream is None or audio_stream is None:
        raise ReframeError("Input clip must contain both video and audio streams.")
    width = int(video_stream["width"])
    height = int(video_stream["height"])
    fps_text = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "30/1"
    numerator, denominator = (int(value) for value in fps_text.split("/", 1))
    fps = numerator / max(denominator, 1)
    duration = float(source_info.get("format", {}).get("duration", 0))
    if duration <= 0 or fps <= 0:
        raise ReframeError(f"Input clip '{source.name}' has invalid duration or frame rate.")
    started = time.perf_counter()
    last_progress = 0.0

    def report_progress(percent: float, message: str) -> None:
        nonlocal last_progress
        if progress_callback:
            last_progress = max(last_progress, min(100.0, percent))
            progress_callback(last_progress, message)

    if mode == "fill":
        sample_times, detections, no_face_samples, _, _, duration = _sample_faces(
            source,
            min(5.0, max(3.0, settings.face_sample_fps)),
            report_progress if progress_callback else None,
        )
    else:
        sample_times = [0.0, max(0.0, duration - 1 / fps)]
        detections = [[], []]
        no_face_samples = 0
    if stats is not None:
        stats["sampled_frames"] = len(sample_times)
        stats["no_face_frames"] = no_face_samples
    logger.info(
        "Face tracking %s: %d/%d sampled frames had no face",
        source.name,
        no_face_samples,
        len(sample_times),
    )
    center_x, center_y, chosen = _target_centers(
        sample_times,
        detections,
        width,
        height,
        dead_zone=settings.face_dead_zone,
        max_pan_per_second=settings.face_max_pan_per_second,
    )
    center_x = smooth_positions(
        [value / width for value in center_x], dead_zone=settings.face_dead_zone
    )
    center_x = [value * width for value in center_x]
    center_y = smooth_positions(
        [value / height for value in center_y], dead_zone=settings.face_dead_zone
    )
    center_y = [value * height for value in center_y]
    ratio = 1080 / 1920
    zoom_fraction = min(1.0, max(0.65, settings.face_zoom_fraction))
    crop_height = min(height, width / ratio) * zoom_fraction
    target_y_fraction = min(0.49, max(0.35, settings.face_vertical_position))
    tracked_y = [y for y, face in zip(center_y, chosen, strict=True) if face is not None]
    if tracked_y:
        required_height = (height - max(tracked_y)) / (1 - target_y_fraction)
        crop_height = min(crop_height, max(height * 0.48, required_height))
    crop_width = crop_height * ratio
    crop_x_samples = [max(0.0, min(width - crop_width, x - crop_width / 2)) for x in center_x]
    crop_y_samples = (
        [max(0.0, min(height - crop_height, y - crop_height * target_y_fraction)) for y in center_y]
        if tracked_y
        else [(height - crop_height) / 2] * len(center_y)
    )
    crop_x_values = _interpolate(crop_x_samples, sample_times, duration, fps)
    crop_y_values = _interpolate(crop_y_samples, sample_times, duration, fps)
    expression_x, expression_times = _compact_keyframes(crop_x_samples, sample_times)
    expression_y, _ = _compact_keyframes(crop_y_samples, sample_times)
    if mode == "fill":
        video_filter = (
            f"crop={crop_width:.3f}:{crop_height:.3f}:"
            f"x='{_expression_path(expression_x, expression_times)}':"
            f"y='{_expression_path(expression_y, expression_times)}',"
            "scale=1080:1920:flags=lanczos,setsar=1"
        )
    else:
        video_filter = (
            "split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,gblur=sigma=35[background];"
            "[fg]scale=1080:1920:force_original_aspect_ratio=decrease[foreground];"
            "[background][foreground]overlay=(W-w)/2:(H-h)/2,setsar=1[outv]"
        )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-filter_complex" if mode == "fit_blur" else "-vf",
        video_filter,
        "-map",
        "[outv]" if mode == "fit_blur" else "0:v:0",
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
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(destination),
    ]
    if progress_callback:
        report_progress(30.0, "Rendering vertical video")
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        assert process.stdout is not None
        output_tail: list[str] = []
        for line in process.stdout:
            if len(output_tail) < 20 and not line.startswith(("out_time_ms=", "progress=")):
                output_tail.append(line.strip())
            if line.startswith("out_time_ms=") and progress_callback:
                try:
                    seconds = int(line.split("=", 1)[1]) / 1_000_000
                    report_progress(30 + min(69.0, seconds / duration * 69), "Making vertical")
                except ValueError:
                    continue
        return_code = process.wait(timeout=settings.ffmpeg_timeout_seconds)
        if return_code:
            destination.unlink(missing_ok=True)
            raise ReframeError(f"FFmpeg failed for '{source.name}': {' '.join(output_tail)}")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReframeError(f"Could not render '{source.name}': {exc}") from exc
    if progress_callback:
        report_progress(99.0, "Verifying vertical video")
    rendered = _probe(destination)
    out_video = next((s for s in rendered.get("streams", []) if s.get("codec_type") == "video"), {})
    out_audio_stream = next(
        (s for s in rendered.get("streams", []) if s.get("codec_type") == "audio"), None
    )
    out_duration = float(rendered.get("format", {}).get("duration", 0))
    if (out_video.get("width"), out_video.get("height")) != (1080, 1920):
        raise ReframeError(f"FFmpeg produced an unexpected size for '{destination.name}'.")
    out_fps_text = out_video.get("avg_frame_rate", "0/1")
    out_fps_num, out_fps_den = (int(value) for value in out_fps_text.split("/", 1))
    out_fps = out_fps_num / max(out_fps_den, 1)
    if (
        out_video.get("codec_name") != "h264"
        or out_video.get("pix_fmt") != "yuv420p"
        or out_audio_stream is None
        or out_audio_stream.get("codec_name") != "aac"
        or abs(out_fps - fps) > max(0.01, fps * 0.001)
        or abs(out_duration - duration) > max(0.15, 2 / fps)
    ):
        raise ReframeError(
            f"Encoding validation failed (H.264/AAC, yuv420p, frame rate, or duration) "
            f"for '{destination.name}'."
        )
    if debug_preview:
        debug_path = destination.with_name(f"{destination.stem}_debug.mp4")
        rects = list(
            zip(
                crop_x_values,
                crop_y_values,
                [crop_width] * len(crop_x_values),
                [crop_height] * len(crop_y_values),
                strict=True,
            )
        )
        _make_debug_preview(source, debug_path, sample_times, detections, rects)
        if stats is not None:
            stats["debug_preview"] = 1
    if stats is not None:
        stats["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    logger.info("Reframed %s in %.2fs", source.name, time.perf_counter() - started)
    if progress_callback:
        report_progress(100.0, "Vertical video ready")
    return destination


def reframe_job_folder(
    job_folder: Path, *, fit_mode: str | None = None, debug_preview: bool = False
) -> list[Path]:
    """Reframe every MP4 in a job output folder's clips/ directory."""
    clips_dir = job_folder / "clips" if (job_folder / "clips").is_dir() else job_folder
    clips = sorted(path for path in clips_dir.glob("*.mp4") if "_debug" not in path.stem)
    results: list[Path] = []
    for index, clip in enumerate(clips, 1):
        stats: dict[str, int] = {}
        started = time.perf_counter()
        output = reframe_clip(
            clip,
            fit_mode=fit_mode,
            debug_preview=debug_preview,
            stats=stats,
            progress_callback=lambda percent, message: print(
                f"[{percent:5.1f}%] {message}", flush=True
            ),
        )
        elapsed = time.perf_counter() - started
        print(
            f"{clip.name}: {elapsed:.2f}s; no-face samples {stats.get('no_face_frames', 0)}"
            f"/{stats.get('sampled_frames', 0)}; output {output}",
            flush=True,
        )
        results.append(output)
        print(f"[{index}/{len(clips)}] done", flush=True)
    return results


def main() -> None:
    """CLI: reframe one clip or every horizontal clip in a job folder."""
    parser = argparse.ArgumentParser(description="Stage 4: face-tracked 9:16 video reframing")
    parser.add_argument("clip", type=Path, nargs="?")
    parser.add_argument("--job-folder", type=Path, help="Process every clip in a job output folder")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--fit-mode", choices=("fill", "fit_blur"))
    parser.add_argument(
        "--debug-preview", action="store_true", help="Save face boxes and crop window preview"
    )
    args = parser.parse_args()
    try:
        if args.job_folder:
            outputs = reframe_job_folder(
                args.job_folder, fit_mode=args.fit_mode, debug_preview=args.debug_preview
            )
            print(f"Created {len(outputs)} vertical clips.")
        elif args.clip:
            stats: dict[str, int] = {}
            started = time.perf_counter()
            output = reframe_clip(
                args.clip,
                args.output,
                fit_mode=args.fit_mode,
                debug_preview=args.debug_preview,
                stats=stats,
                progress_callback=lambda percent, message: print(
                    f"[{percent:5.1f}%] {message}", flush=True
                ),
            )
            print(
                f"Created {output} in {time.perf_counter() - started:.2f}s; no-face samples "
                f"{stats.get('no_face_frames', 0)}/{stats.get('sampled_frames', 0)}"
            )
            if args.debug_preview:
                print(f"Debug preview: {output.with_name(output.stem + '_debug.mp4')}")
        else:
            parser.error("Pass a clip path or --job-folder.")
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
