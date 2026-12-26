"""Template selection and rendering, kept separate from caption overlays."""

from __future__ import annotations

import logging
import math
import subprocess
from collections.abc import Callable
from pathlib import Path
from statistics import fmean, median
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.config import get_settings
from backend.app.pipeline import reframe
from backend.app.pipeline.layouts.split_spec import (
    BottomMode,
    split_layout_spec,
)

logger = logging.getLogger(__name__)
ProgressCallback = Callable[[float, str], None]
FaceBox = tuple[float, float, float, float]
TemplateName = Literal["auto", "face_focus", "fit_blur", "split_screen"]
_OUTPUT_WIDTH = 1080
_OUTPUT_HEIGHT = 1920
_FACECAM_HEIGHT = 640
_MAIN_HEIGHT = _OUTPUT_HEIGHT - _FACECAM_HEIGHT


def _scaled_progress_callback(
    callback: ProgressCallback | None, start_percent: float, span_percent: float
) -> ProgressCallback | None:
    if callback is None:
        return None

    def report(percent: float, message: str) -> None:
        callback(start_percent + percent * span_percent / 100, message)

    return report


class LayoutResult(BaseModel):
    """Rendered vertical clip and the template decision shown to the user."""

    output_path: Path
    template: Literal["face_focus", "fit_blur", "split_screen"]
    reason: str
    warning: str | None = None
    suitable: bool = True


class ClipAnalysis(BaseModel):
    """Sampled face and image statistics used by the explainable auto selector."""

    width: int
    height: int
    fps: float
    duration: float
    face_samples: list[list[FaceBox]] = Field(default_factory=list)
    motion_score: float
    edge_density: float


class LayoutOptions(BaseModel):
    """Shared render settings for every layout entry point."""

    output_path: Path
    template: TemplateName = "auto"
    top_percent: int | None = Field(default=None, ge=25, le=60)
    facecam_box: dict[str, float] | None = None
    vision_facecam_box: dict[str, float] | None = None
    bottom_box: dict[str, float] | None = None
    bottom_mode: BottomMode = "fit"
    vision_template: Literal["face_focus", "fit_blur", "split_screen"] | None = None
    vision_reason: str | None = None
    reason: str | None = None
    analysis: ClipAnalysis | None = None
    caption_style: str | None = None
    caption_size: str = "medium"
    caption_position: str = "lower"


class FacecamRegion(BaseModel):
    """Stable small face location and an expanded crop around it."""

    x: int
    y: int
    width: int
    height: int
    side: Literal["left", "right"]
    sample_fraction: float


def _video_info(source: Path) -> tuple[dict[str, object], int, int, float, float]:
    source_info = reframe._probe(source)
    video_stream = next(
        (
            stream
            for stream in source_info.get("streams", [])
            if stream.get("codec_type") == "video"
        ),
        None,
    )
    audio_stream = next(
        (
            stream
            for stream in source_info.get("streams", [])
            if stream.get("codec_type") == "audio"
        ),
        None,
    )
    if video_stream is None or audio_stream is None:
        raise reframe.ReframeError("Input clip must contain both video and audio streams.")
    width = int(video_stream["width"])
    height = int(video_stream["height"])
    fps_value = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "30/1"
    numerator, denominator = (int(value) for value in str(fps_value).split("/", 1))
    fps = numerator / max(denominator, 1)
    duration = float(source_info.get("format", {}).get("duration", 0))
    if width <= 0 or height <= 0 or fps <= 0 or duration <= 0:
        raise reframe.ReframeError(f"Input clip '{source.name}' has invalid video metadata.")
    return source_info, width, height, fps, duration


def analyze_clip(
    clip_path: Path,
    *,
    progress_callback: ProgressCallback | None = None,
) -> ClipAnalysis:
    """Sample each clip on CPU for face size/stability, motion, and edge density."""
    try:
        import cv2
    except ImportError as exc:
        raise reframe.ReframeError(
            "OpenCV is missing. Run `uv sync` to install dependencies."
        ) from exc

    settings = get_settings()
    if settings.layout_sample_fps <= 0 or settings.layout_analysis_width <= 0:
        raise ValueError("Layout sampling FPS and analysis width must be positive.")
    capture = cv2.VideoCapture(str(clip_path))
    if not capture.isOpened():
        raise reframe.ReframeError(f"Could not open video '{clip_path}'.")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if width <= 0 or height <= 0 or fps <= 0 or frame_count <= 0:
        capture.release()
        raise reframe.ReframeError(f"Video metadata is invalid for '{clip_path.name}'.")

    duration = frame_count / fps
    sample_fps = max(settings.layout_sample_fps, settings.layout_corner_sample_fps)
    sample_count = max(1, math.ceil(duration * sample_fps))
    scale = min(1.0, settings.layout_analysis_width / width)
    detection_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    detector = reframe._load_detector(*detection_size)
    previous_gray = None
    motion_values: list[float] = []
    edge_values: list[float] = []
    face_samples: list[list[FaceBox]] = []
    try:
        for sample_index in range(sample_count):
            timestamp = min(sample_index / sample_fps, max(0.0, duration - 1 / fps))
            capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
            ok, frame = capture.read()
            if not ok:
                continue
            scaled = frame if scale == 1 else cv2.resize(frame, detection_size)
            gray = cv2.cvtColor(scaled, cv2.COLOR_BGR2GRAY)
            analysis_height = max(1, round(settings.layout_analysis_width * height / width))
            gray = cv2.resize(gray, (settings.layout_analysis_width, analysis_height))
            if previous_gray is not None:
                motion_values.append(float(cv2.absdiff(gray, previous_gray).mean()) / 255.0)
            previous_gray = gray
            edges = cv2.Canny(
                gray,
                settings.layout_edge_low_threshold,
                settings.layout_edge_high_threshold,
            )
            edge_values.append(float(cv2.countNonZero(edges)) / edges.size)

            detector.setInputSize((scaled.shape[1], scaled.shape[0]))
            _, faces = detector.detect(scaled)
            inverse_scale = 1.0 / scale
            sample_faces: list[FaceBox] = (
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
            corner_width = max(1, round(scaled.shape[1] * settings.layout_facecam_crop_fraction))
            corner_height = max(1, round(scaled.shape[0] * settings.layout_facecam_crop_fraction))
            corner_origins = (
                (0, 0),
                (scaled.shape[1] - corner_width, 0),
                (0, scaled.shape[0] - corner_height),
                (scaled.shape[1] - corner_width, scaled.shape[0] - corner_height),
            )
            for crop_x, crop_y in corner_origins:
                crop = scaled[crop_y : crop_y + corner_height, crop_x : crop_x + corner_width]
                upscaled = cv2.resize(
                    crop,
                    (
                        corner_width * settings.layout_facecam_upscale,
                        corner_height * settings.layout_facecam_upscale,
                    ),
                )
                detector.setInputSize((upscaled.shape[1], upscaled.shape[0]))
                _, corner_faces = detector.detect(upscaled)
                if corner_faces is None:
                    continue
                for row in corner_faces:
                    face = (
                        (crop_x + float(row[0]) / settings.layout_facecam_upscale) * inverse_scale,
                        (crop_y + float(row[1]) / settings.layout_facecam_upscale) * inverse_scale,
                        float(row[2]) / settings.layout_facecam_upscale * inverse_scale,
                        float(row[3]) / settings.layout_facecam_upscale * inverse_scale,
                    )
                    duplicate = any(
                        math.hypot(
                            (face[0] + face[2] / 2 - other[0] - other[2] / 2) / width,
                            (face[1] + face[3] / 2 - other[1] - other[3] / 2) / height,
                        )
                        < settings.layout_facecam_stability_radius
                        for other in sample_faces
                    )
                    if not duplicate:
                        sample_faces.append(face)
            face_samples.append(sample_faces)
            if progress_callback:
                progress_callback(
                    (sample_index + 1) / sample_count * 25.0,
                    f"Analyzing frames ({sample_index + 1}/{sample_count})",
                )
    finally:
        capture.release()

    if not face_samples:
        raise reframe.ReframeError(f"No video frames could be sampled from '{clip_path.name}'.")
    return ClipAnalysis(
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        face_samples=face_samples,
        motion_score=fmean(motion_values) if motion_values else 0.0,
        edge_density=fmean(edge_values) if edge_values else 0.0,
    )


def _face_is_in_corner(face: FaceBox, width: int, height: int, fraction: float) -> bool:
    x, y, face_width, face_height = face
    center_x = (x + face_width / 2) / width
    center_y = (y + face_height / 2) / height
    return (center_x <= fraction or center_x >= 1 - fraction) and (
        center_y <= fraction or center_y >= 1 - fraction
    )


def _expand_facecam_crop(
    center_x: float, center_y: float, face_width: float, face_height: float, width: int, height: int
) -> tuple[int, int, int, int]:
    settings = get_settings()
    target_aspect = _OUTPUT_WIDTH / _FACECAM_HEIGHT
    crop_height = max(
        face_height * settings.layout_facecam_crop_scale,
        face_width * settings.layout_facecam_crop_scale / target_aspect,
    )
    crop_height = min(float(height), crop_height)
    crop_width = min(float(width), crop_height * target_aspect)
    crop_height = min(float(height), crop_width / target_aspect)
    crop_width = max(1.0, crop_width)
    crop_height = max(1.0, crop_height)
    x = max(0, min(width - round(crop_width), round(center_x - crop_width / 2)))
    y = max(0, min(height - round(crop_height), round(center_y - crop_height / 2)))
    return x, y, round(crop_width), round(crop_height)


def find_facecam_region(
    analysis: ClipAnalysis, *, allow_unstable: bool = False
) -> FacecamRegion | None:
    """Find a small face that remains stable in one corner across sampled frames."""
    settings = get_settings()
    candidates: list[tuple[int, FaceBox]] = []
    frame_area = analysis.width * analysis.height
    for frame_index, faces in enumerate(analysis.face_samples):
        for face in faces:
            area_fraction = face[2] * face[3] / frame_area
            if not (
                settings.layout_facecam_min_area_fraction
                <= area_fraction
                <= settings.layout_facecam_max_area_fraction
            ):
                continue
            if _face_is_in_corner(
                face,
                analysis.width,
                analysis.height,
                settings.layout_facecam_corner_fraction,
            ):
                candidates.append((frame_index, face))

    clusters: list[list[tuple[int, FaceBox]]] = []
    for candidate in candidates:
        frame_index, face = candidate
        center = (face[0] + face[2] / 2, face[1] + face[3] / 2)
        cluster = next(
            (
                group
                for group in clusters
                if all(
                    frame_index != item[0]
                    and math.hypot(
                        (center[0] - (item[1][0] + item[1][2] / 2)) / analysis.width,
                        (center[1] - (item[1][1] + item[1][3] / 2)) / analysis.height,
                    )
                    <= settings.layout_facecam_stability_radius
                    for item in group
                )
            ),
            None,
        )
        if cluster is None:
            clusters.append([candidate])
        else:
            cluster.append(candidate)

    if not clusters or not analysis.face_samples:
        return None
    stable_cluster = max(clusters, key=len)
    sample_fraction = len(stable_cluster) / len(analysis.face_samples)
    if not allow_unstable and sample_fraction < settings.layout_facecam_min_sample_fraction:
        return None

    faces = [item[1] for item in stable_cluster]
    center_x = median(face[0] + face[2] / 2 for face in faces)
    center_y = median(face[1] + face[3] / 2 for face in faces)
    face_width = median(face[2] for face in faces)
    face_height = median(face[3] for face in faces)
    crop_x, crop_y, crop_width, crop_height = _expand_facecam_crop(
        center_x,
        center_y,
        face_width,
        face_height,
        analysis.width,
        analysis.height,
    )
    return FacecamRegion(
        x=crop_x,
        y=crop_y,
        width=crop_width,
        height=crop_height,
        side="left" if center_x / analysis.width <= 0.5 else "right",
        sample_fraction=sample_fraction,
    )


def _result_from_reframe(
    clip_path: Path,
    output_path: Path,
    *,
    template: Literal["face_focus", "fit_blur"],
    fit_mode: Literal["fill", "fit_blur"],
    reason: str,
    progress_callback: ProgressCallback | None,
) -> LayoutResult:
    output = reframe.reframe_clip(
        clip_path,
        output_path,
        fit_mode=fit_mode,
        progress_callback=progress_callback,
    )
    return LayoutResult(output_path=output, template=template, reason=reason)


def face_focus(
    clip_path: Path,
    options: LayoutOptions,
    progress: ProgressCallback | None = None,
) -> LayoutResult:
    """Render the existing face-tracked crop as the face_focus template."""
    return _result_from_reframe(
        clip_path,
        options.output_path,
        template="face_focus",
        fit_mode="fill",
        reason=options.reason or "Using the existing Stage 4 face-tracked crop.",
        progress_callback=progress,
    )


def fit_blur(
    clip_path: Path,
    options: LayoutOptions,
    progress: ProgressCallback | None = None,
) -> LayoutResult:
    """Fit the full source frame over a blurred, scaled background."""
    return _result_from_reframe(
        clip_path,
        options.output_path,
        template="fit_blur",
        fit_mode="fit_blur",
        reason=options.reason or "The full frame is fitted over a blurred background.",
        progress_callback=progress,
    )


def _render_split_screen(
    clip_path: Path,
    output_path: Path,
    facecam: FacecamRegion,
    *,
    progress_callback: ProgressCallback | None,
    top_percent: int | None = None,
    bottom_mode: BottomMode = "fit",
    bottom_box: dict[str, float] | None = None,
) -> Path:
    source = clip_path.resolve()
    destination = output_path.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    _, width, height, fps, duration = _video_info(source)
    if bottom_box is not None:
        bx = round(float(bottom_box["x"]) * width)
        by = round(float(bottom_box["y"]) * height)
        bw = max(1, round(float(bottom_box["w"]) * width))
        bh = max(1, round(float(bottom_box["h"]) * height))
        bx = max(0, min(width - 1, bx))
        by = max(0, min(height - 1, by))
        bw = max(1, min(width - bx, bw))
        bh = max(1, min(height - by, bh))
        main_x, main_width, main_y, main_height = bx, bw, by, bh
    elif facecam.side == "left":
        main_x = min(width - 1, facecam.x + facecam.width)
        main_width = width - main_x
        main_y, main_height = 0, height
    else:
        main_x = 0
        main_width = max(1, facecam.x)
        main_y, main_height = 0, height

    if main_width < width * get_settings().layout_main_min_width_fraction:
        raise reframe.ReframeError("The main-content crop would be too narrow.")
    spec = split_layout_spec(
        main_width,
        main_height,
        top_percent=top_percent,
        bottom_box=bottom_box,
        bottom_mode=bottom_mode,
    )
    top_slot_height = spec.top_height
    bottom_slot_height = spec.bottom_height
    fit_height = spec.fit_height
    bottom_width = spec.content_width

    if bottom_mode == "fit":
        bottom_stream = (
            f"[main]crop={main_width}:{main_height}:{main_x}:{main_y},"
            f"scale={bottom_width}:{fit_height}:"
            "force_original_aspect_ratio=decrease,"
            f"setsar=1[mainout]"
        )
    else:
        bottom_stream = (
            f"[main]crop={main_width}:{main_height}:{main_x}:{main_y},"
            f"scale={bottom_width}:{bottom_slot_height}:"
            "force_original_aspect_ratio=increase,"
            f"crop={bottom_width}:{bottom_slot_height},setsar=1[mainout]"
        )
    face_filter = (
        f"[0:v]split=3[face][main][back];"
        f"[face]crop={facecam.width}:{facecam.height}:{facecam.x}:{facecam.y},"
        f"scale={_OUTPUT_WIDTH}:{top_slot_height}:force_original_aspect_ratio=increase,"
        f"crop={_OUTPUT_WIDTH}:{top_slot_height},setsar=1[faceout];"
        f"{bottom_stream};"
        f"[back]scale={_OUTPUT_WIDTH}:{_OUTPUT_HEIGHT}:"
        "force_original_aspect_ratio=increase,"
        f"crop={_OUTPUT_WIDTH}:{_OUTPUT_HEIGHT},"
        "gblur=sigma=45,"
        "boxblur=20:5,setsar=1[backout];"
        f"[backout][faceout]overlay=x=0:y={spec.top_y}:shortest=1[topout];"
        f"[topout][mainout]overlay=x=0:y={spec.bottom_y}:shortest=1[vout]"
    )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-filter_complex",
        face_filter,
        "-map",
        "[vout]",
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
        "-fps_mode",
        "passthrough",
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
        progress_callback(5.0, "Making split-screen layout")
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
                    progress_callback(
                        5.0 + min(90.0, seconds / duration * 90.0), "Making split-screen layout"
                    )
                except ValueError:
                    continue
        return_code = process.wait(timeout=get_settings().ffmpeg_timeout_seconds)
        if return_code:
            destination.unlink(missing_ok=True)
            raise reframe.ReframeError(
                f"FFmpeg failed for '{source.name}': {' '.join(output_tail)}"
            )
    except (OSError, subprocess.SubprocessError) as exc:
        destination.unlink(missing_ok=True)
        raise reframe.ReframeError(f"Could not render '{source.name}': {exc}") from exc

    rendered, _, _, output_fps, output_duration = _video_info(destination)
    output_stream = next(
        stream for stream in rendered["streams"] if stream.get("codec_type") == "video"
    )
    audio_stream = next(
        (stream for stream in rendered["streams"] if stream.get("codec_type") == "audio"),
        None,
    )
    if (
        (output_stream.get("width"), output_stream.get("height")) != (_OUTPUT_WIDTH, _OUTPUT_HEIGHT)
        or output_stream.get("codec_name") != "h264"
        or output_stream.get("pix_fmt") != "yuv420p"
        or audio_stream is None
        or audio_stream.get("codec_name") != "aac"
        or abs(output_fps - fps) > max(0.01, fps * 0.001)
        or abs(output_duration - duration) > max(0.15, 2 / fps)
    ):
        destination.unlink(missing_ok=True)
        raise reframe.ReframeError(
            "Split-screen output failed size, audio, fps, or duration checks."
        )
    return destination


def split_screen(
    clip_path: Path,
    options: LayoutOptions,
    progress: ProgressCallback | None = None,
) -> LayoutResult:
    """Render a facecam above the fitted main-content region using explicit priorities."""
    settings = get_settings()
    analysis = options.analysis
    if analysis is None:
        _, width, height, _, _ = _video_info(clip_path)
    else:
        width, height = analysis.width, analysis.height
    reason = options.reason or "A stable small face was found in a corner."
    if options.facecam_box is not None:
        x, y, box_width, box_height = (options.facecam_box[key] for key in ("x", "y", "w", "h"))
        facecam = FacecamRegion(
            x=round(x * width),
            y=round(y * height),
            width=max(1, round(box_width * width)),
            height=max(1, round(box_height * height)),
            side="left" if x + box_width / 2 <= 0.5 else "right",
            sample_fraction=0.0,
        )
        reason = "Split Screen used your manual facecam area."
    elif options.vision_facecam_box is not None:
        x, y, box_width, box_height = (
            options.vision_facecam_box[key] for key in ("x", "y", "w", "h")
        )
        facecam = FacecamRegion(
            x=round(x * width),
            y=round(y * height),
            width=max(1, round(box_width * width)),
            height=max(1, round(box_height * height)),
            side="left" if x + box_width / 2 <= 0.5 else "right",
            sample_fraction=0.0,
        )
        reason = "Split Screen used the Gemini vision facecam area."
    elif analysis is not None:
        facecam = find_facecam_region(analysis, allow_unstable=True)
        if facecam is not None:
            reason = "Split Screen used the facecam region found by the CPU fallback."
        else:
            facecam = None
    else:
        facecam = None

    if facecam is None:
        x = settings.layout_default_facecam_x
        y = settings.layout_default_facecam_y
        box_width = settings.layout_default_facecam_w
        box_height = settings.layout_default_facecam_h
        facecam = FacecamRegion(
            x=round(x * width),
            y=round(y * height),
            width=max(1, round(box_width * width)),
            height=max(1, round(box_height * height)),
            side="left" if x + box_width / 2 <= 0.5 else "right",
            sample_fraction=0.0,
        )
        reason = "Split Screen used the bottom-left preset; no manual or vision box was available."

    if options.vision_reason:
        reason = f"{reason} Gemini vision: {options.vision_reason}"

    try:
        output = _render_split_screen(
            clip_path,
            options.output_path,
            facecam,
            progress_callback=progress,
            top_percent=options.top_percent,
            bottom_mode=options.bottom_mode,
            bottom_box=options.bottom_box,
        )
    except reframe.ReframeError:
        raise
    return LayoutResult(output_path=output, template="split_screen", reason=reason)


def auto(
    clip_path: Path,
    options: LayoutOptions,
    progress: ProgressCallback | None = None,
) -> LayoutResult:
    """Use per-job vision guidance, falling back to the existing CPU rules on failure."""
    if options.facecam_box is not None:
        return split_screen(
            clip_path, options.model_copy(update={"template": "split_screen"}), progress
        )
    if options.vision_template is not None:
        recommended_options = options.model_copy(update={"template": options.vision_template})
        recommended_options.reason = (
            f"Gemini vision recommended {options.vision_template}: "
            f"{options.vision_reason or 'no reason given'}"
        )
        renderer = {
            "face_focus": face_focus,
            "fit_blur": fit_blur,
            "split_screen": split_screen,
        }[options.vision_template]
        return renderer(clip_path, recommended_options, progress)

    analysis = analyze_clip(
        clip_path,
        progress_callback=_scaled_progress_callback(progress, 0, 25),
    )
    render_progress = _scaled_progress_callback(progress, 25, 75)
    settings = get_settings()
    face_area = analysis.width * analysis.height
    large_face_samples = sum(
        sum(
            1
            for face in faces
            if face[2] * face[3] / face_area >= settings.layout_large_face_area_threshold
        )
        == 1
        for faces in analysis.face_samples
    )
    has_large_face = (
        large_face_samples / len(analysis.face_samples)
        >= settings.layout_min_large_face_sample_fraction
    )
    screen_like = (
        analysis.motion_score <= settings.layout_screen_static_motion_threshold
        or analysis.edge_density >= settings.layout_screen_text_edge_threshold
    )
    facecam = find_facecam_region(analysis)

    if has_large_face and not screen_like:
        return face_focus(
            clip_path,
            options.model_copy(
                update={
                    "template": "face_focus",
                    "reason": "One large face was found in a mostly natural-video frame.",
                }
            ),
            render_progress,
        )
    if facecam is not None:
        try:
            return split_screen(
                clip_path,
                options.model_copy(
                    update={
                        "template": "split_screen",
                        "analysis": analysis,
                        "reason": (
                            "A small stable corner facecam and a separate main-content area "
                            "were found."
                        ),
                    }
                ),
                render_progress,
            )
        except reframe.ReframeError as exc:
            logger.warning("Auto split-screen failed for %s: %s", clip_path.name, exc)
            logger.warning(
                "Auto selected Fit + Blur because split-screen rendering failed: %s", exc
            )
            return fit_blur(
                clip_path,
                options.model_copy(
                    update={
                        "template": "fit_blur",
                        "reason": (
                            f"Auto selected Fit + Blur because split-screen rendering failed: {exc}"
                        ),
                    }
                ),
                render_progress,
            )
    if screen_like:
        reason = "No dominant face was found and the frames look static or text-heavy."
    else:
        reason = "No reliable large face or stable corner facecam was found; using fit_blur."
    logger.info("Auto layout selected fit_blur for %s: %s", clip_path.name, reason)
    return fit_blur(
        clip_path,
        options.model_copy(update={"template": "fit_blur", "reason": reason}),
        render_progress,
    )
