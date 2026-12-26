"""Per-job Gemini vision guidance for layout selection."""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
from statistics import median
from threading import Lock
from typing import Literal
from uuid import uuid4

from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from backend.app.config import get_settings
from backend.app.llm.provider import (
    LLMAuthError,
    LLMNetworkError,
    LLMParseError,
    LLMProvider,
    call_llm_json,
)
from backend.app.pipeline.transcribe import compute_file_hash

logger = logging.getLogger(__name__)
PROMPT_VERSION = "layout-vision-v1"
_SAMPLE_COUNT = 6
_MAX_FRAME_SIDE = 640
_CACHE_LOCKS: dict[Path, Lock] = {}
_CACHE_LOCKS_GUARD = Lock()


class VisionFacecamBox(BaseModel):
    """A facecam box in [ymin, xmin, ymax, xmax] coordinates scaled to 0-1000."""

    frame_index: int = Field(ge=0, le=_SAMPLE_COUNT - 1)
    box_2d: list[float] = Field(min_length=4, max_length=4)

    @field_validator("box_2d")
    @classmethod
    def _clamp_box(cls, coordinates: list[float]) -> list[float]:
        return [max(0.0, min(1000.0, coordinate)) for coordinate in coordinates]

    @model_validator(mode="after")
    def _valid_box(self) -> VisionFacecamBox:
        ymin, xmin, ymax, xmax = self.box_2d
        if ymax <= ymin or xmax <= xmin:
            raise ValueError("Vision facecam box must have positive width and height.")
        return self


class LayoutVisionResult(BaseModel):
    """Validated per-video scene classification and layout recommendation."""

    content_type: Literal[
        "talking_head",
        "gameplay_with_facecam",
        "screen_share",
        "broadcast_mixed",
        "other",
    ]
    facecam_boxes: list[VisionFacecamBox] = Field(max_length=36)
    stability: float = Field(ge=0, le=1)
    recommended_template: Literal["face_focus", "fit_blur", "split_screen"]
    reason: str = Field(min_length=1, max_length=240)

    @field_validator("reason")
    @classmethod
    def _single_line_reason(cls, reason: str) -> str:
        normalized = " ".join(reason.split())
        if not normalized:
            raise ValueError("Vision layout reason must not be empty.")
        return normalized


class LayoutVisionOutcome(BaseModel):
    """Successful analysis or a cached failure that keeps fallback deterministic."""

    result: LayoutVisionResult | None = None
    failure_reason: str | None = None


class LayoutVisionCache(BaseModel):
    """Per-job cache identity plus the successful or failed analysis outcome."""

    video_hash: str
    model: str
    prompt_version: str
    outcome: LayoutVisionOutcome


def _cache_lock(path: Path) -> Lock:
    key = path.resolve()
    with _CACHE_LOCKS_GUARD:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _CACHE_LOCKS[key] = lock
        return lock


def _vision_prompt() -> str:
    return (
        "Analyze the six attached frames in order; they are evenly sampled from one video. "
        "Classify the video as talking_head, gameplay_with_facecam, screen_share, "
        "broadcast_mixed, or other. A facecam is a small secondary camera window, not the "
        "main speaker or a face in ordinary footage. Return one box for each sampled frame "
        "where the same facecam is visible, using frame_index 0-5 and box_2d "
        "[ymin, xmin, ymax, xmax] scaled to 0-1000; return an empty list if no facecam is "
        "visible. Report stability from 0 to 1 for whether the facecam remains in the same "
        "region. Recommend face_focus for a dominant talking head, split_screen for "
        "gameplay/content with a visible facecam, and fit_blur for screen shares, broadcasts, "
        "or other footage that does not suit those layouts. Give one short reason."
    )


def _sample_frame_parts(video_path: Path) -> list[types.Part]:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is required to sample layout-vision frames.") from exc

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError(f"Could not open '{video_path.name}' for layout analysis.")
    try:
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if frame_count <= 0:
            raise RuntimeError(f"Could not determine frame count for '{video_path.name}'.")
        frame_indexes = [
            round(index * (frame_count - 1) / (_SAMPLE_COUNT - 1)) for index in range(_SAMPLE_COUNT)
        ]
        parts: list[types.Part] = []
        for frame_index in frame_indexes:
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
            success, frame = capture.read()
            if not success or frame is None:
                raise RuntimeError(
                    f"Could not read sampled frame {frame_index} from '{video_path.name}'."
                )
            height, width = frame.shape[:2]
            scale = min(1.0, _MAX_FRAME_SIDE / max(width, height))
            if scale < 1:
                frame = cv2.resize(
                    frame,
                    (max(1, round(width * scale)), max(1, round(height * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            encoded, image = cv2.imencode(
                ".jpg",
                frame,
                [cv2.IMWRITE_JPEG_QUALITY, 75],
            )
            if not encoded:
                raise RuntimeError(f"Could not encode sampled frame from '{video_path.name}'.")
            parts.append(types.Part.from_bytes(data=image.tobytes(), mime_type="image/jpeg"))
        return parts
    finally:
        capture.release()


def _read_cache(
    cache_path: Path,
    *,
    video_hash: str,
    model: str,
) -> LayoutVisionOutcome | None:
    if not cache_path.is_file():
        return None
    try:
        cache = LayoutVisionCache.model_validate_json(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as exc:
        logger.warning("Ignoring invalid layout vision cache (%s).", type(exc).__name__)
        return None
    if (
        cache.video_hash != video_hash
        or cache.model != model
        or cache.prompt_version != PROMPT_VERSION
    ):
        return None
    return cache.outcome


def _write_cache(
    cache_path: Path,
    *,
    video_hash: str,
    model: str,
    outcome: LayoutVisionOutcome,
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = LayoutVisionCache(
        video_hash=video_hash,
        model=model,
        prompt_version=PROMPT_VERSION,
        outcome=outcome,
    )
    temporary_path = cache_path.with_name(f"{cache_path.stem}-{uuid4().hex}.tmp")
    try:
        temporary_path.write_text(
            json.dumps(cache.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary_path, cache_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_or_analyze_video(
    video_path: Path,
    cache_path: Path,
    *,
    provider: LLMProvider | None = None,
) -> LayoutVisionOutcome:
    """Analyze and cache one six-frame vision request for a source video."""
    settings = get_settings()
    video_hash = compute_file_hash(video_path)
    model = settings.gemini_model
    with _cache_lock(cache_path):
        cached = _read_cache(cache_path, video_hash=video_hash, model=model)
        if cached is not None:
            return cached
        try:
            prompt = [_vision_prompt(), *_sample_frame_parts(video_path)]
            result = call_llm_json(prompt, LayoutVisionResult, provider=provider)
        except (
            LLMAuthError,
            LLMNetworkError,
            LLMParseError,
            genai_errors.APIError,
            ValidationError,
            ValueError,
            OSError,
            RuntimeError,
        ) as exc:
            outcome = LayoutVisionOutcome(failure_reason=type(exc).__name__)
            _write_cache(
                cache_path,
                video_hash=video_hash,
                model=model,
                outcome=outcome,
            )
            logger.warning(
                "Layout vision failed for %s (%s); using the layout fallback.",
                video_path.name,
                type(exc).__name__,
            )
            return outcome

        outcome = LayoutVisionOutcome(result=result)
        _write_cache(cache_path, video_hash=video_hash, model=model, outcome=outcome)
        return outcome


def normalized_facecam_box(result: LayoutVisionResult) -> dict[str, float] | None:
    """Return a median normalized xywh box across the frames with a detected facecam."""
    if not result.facecam_boxes:
        return None
    x_values: list[float] = []
    y_values: list[float] = []
    width_values: list[float] = []
    height_values: list[float] = []
    for facecam in result.facecam_boxes:
        ymin, xmin, ymax, xmax = facecam.box_2d
        x_values.append(xmin / 1000)
        y_values.append(ymin / 1000)
        width_values.append((xmax - xmin) / 1000)
        height_values.append((ymax - ymin) / 1000)
    x = max(0.0, min(1.0, median(x_values)))
    y = max(0.0, min(1.0, median(y_values)))
    width = max(0.0, min(1.0 - x, median(width_values)))
    height = max(0.0, min(1.0 - y, median(height_values)))
    if (
        not all(math.isfinite(value) for value in (x, y, width, height))
        or width <= 0
        or height <= 0
    ):
        return None
    return {"x": x, "y": y, "w": width, "h": height}
