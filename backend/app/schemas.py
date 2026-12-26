"""Pydantic v2 data models and schemas for Clipper."""

import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class HealthResponse(BaseModel):
    """Health check response schema."""

    status: str = Field(default="ok", description="Service health status")
    app: str = Field(default="Clipper", description="Application name")
    version: str = Field(default="0.1.0", description="Application version")


class LoginRequest(BaseModel):
    """Password submitted to the local session login endpoint."""

    password: str = Field(min_length=1, max_length=1024)


class Word(BaseModel):
    """Word-level timestamp from speech recognition."""

    text: str = Field(..., description="Transcribed word text")
    start: float = Field(..., description="Start timestamp in seconds")
    end: float = Field(..., description="End timestamp in seconds")
    probability: float = Field(default=0.0, description="Confidence score")

    @model_validator(mode="before")
    @classmethod
    def _handle_legacy_word_key(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "text" not in data and "word" in data:
                data["text"] = data["word"]
            if data.get("probability") is None and "probability" in data:
                data["probability"] = 0.0
        return data

    @property
    def word(self) -> str:
        """Alias for backward compatibility."""
        return self.text


class Segment(BaseModel):
    """Segment grouping transcribed words."""

    id: int = Field(..., description="Segment sequential identifier")
    text: str = Field(..., description="Full text in this segment")
    start: float = Field(..., description="Segment start timestamp in seconds")
    end: float = Field(..., description="Segment end timestamp in seconds")
    words: list[Word] = Field(default_factory=list, description="Word-level timestamps")


class Transcript(BaseModel):
    """Complete video transcription payload."""

    language: str = Field(default="en", description="Detected language code")
    duration: float = Field(..., description="Total audio duration in seconds")
    segments: list[Segment] = Field(default_factory=list, description="Transcribed segments")
    speech_seconds: float | None = Field(default=None, ge=0)
    speech_coverage: float | None = Field(default=None, ge=0, le=100)


class FacecamBox(BaseModel):
    """Normalized user-selected facecam rectangle."""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def _fits_frame(self) -> "FacecamBox":
        if self.x + self.w > 1 or self.y + self.h > 1:
            raise ValueError("Facecam box must fit inside the normalized frame.")
        return self


# Backward compatibility aliases for Stage 0 imports
TranscriptWord = Word
TranscriptSegment = Segment
FullTranscript = Transcript


# ---------------------------------------------------------------------------
# Stage 2: Moment selection schemas
# ---------------------------------------------------------------------------


class MomentScores(BaseModel):
    """Detailed quality scores for a candidate clip, each 0-10."""

    hook_strength: float = Field(
        ..., ge=0.0, le=10.0, description="How strongly the first 3 seconds grab attention"
    )
    self_contained: float = Field(
        ..., ge=0.0, le=10.0, description="Understandable without prior context"
    )
    emotion: float = Field(
        ..., ge=0.0, le=10.0, description="Emotional or surprising content intensity"
    )
    overall: float = Field(
        ..., ge=0.0, le=10.0, description="Weighted overall viral potential score"
    )

    @field_validator("hook_strength", "self_contained", "emotion", "overall", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> float:
        try:
            return max(0.0, min(10.0, float(v)))
        except (TypeError, ValueError):
            return 0.0


class Moment(BaseModel):
    """A single high-impact clip candidate returned by the LLM and validated by code."""

    start: float = Field(..., description="Start timestamp in seconds (snapped to word boundary)")
    end: float = Field(..., description="End timestamp in seconds (snapped to word boundary)")
    title: str = Field(..., description="Short, punchy clip title")
    hook: str = Field(..., description="Opening hook line — the first sentence of the clip")
    reason: str = Field(..., description="One-line reason why this moment was chosen")
    scores: MomentScores = Field(..., description="Detailed quality scores")

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)

    @property
    def overall_score(self) -> float:
        return self.scores.overall


class MomentList(BaseModel):
    """Validated list of selected moment candidates from the LLM."""

    moments: list[Moment] = Field(
        ..., description="Candidate moments before post-processing filtering"
    )


# ---------------------------------------------------------------------------
# Legacy Stage 0 / Stage 1 schemas (kept for backward compatibility)
# ---------------------------------------------------------------------------


class MomentItem(BaseModel):
    """A single high-impact moment selected by Gemini (legacy schema for Job status)."""

    id: int = Field(..., description="Moment index (1-10)")
    title: str = Field(..., description="Punchy, engaging clip title")
    start_time: float = Field(..., description="Start time in seconds")
    end_time: float = Field(..., description="End time in seconds (30-60s window)")
    virality_score: int = Field(
        ...,
        ge=1,
        le=100,
        description="Estimated virality and engagement score between 1 and 100",
    )
    reason: str = Field(..., description="Concise reason why this moment hooks viewers")


class MomentsResponse(BaseModel):
    """Structured LLM response containing the 10 selected moments."""

    moments: list[MomentItem] = Field(
        ...,
        description="Exactly 10 selected high-retention moments from the video",
    )


class JobStage(StrEnum):
    """Pipeline stages."""

    QUEUED = "queued"
    DOWNLOADING = "downloading"
    AWAITING_SPLIT_AREAS = "awaiting_split_areas"
    TRANSCRIBING = "transcribing"
    SELECTING_MOMENTS = "selecting_moments"
    CUTTING = "cutting"
    REFRAMING = "reframing"
    BURNING_CAPTIONS = "burning_captions"
    EXPORTING = "exporting"
    COMPLETED = "completed"
    FAILED = "failed"


TemplateOption = Literal["auto", "face_focus", "fit_blur", "split_screen"]
CaptionStyleName = Literal["bold_pop", "clean_minimal", "highlight_box"]
BottomMode = Literal["fit", "fill"]
CaptionSize = Literal["small", "medium", "large"]
CaptionPosition = Literal["lower", "middle", "upper"]


class CaptionEditLine(BaseModel):
    """A user-edited caption line with clip-relative timing."""

    text: str = Field(min_length=1, max_length=1000)
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    original_start: float = Field(ge=0)
    original_end: float = Field(gt=0)
    unclear: bool = False

    @model_validator(mode="after")
    def _valid_line_window(self) -> "CaptionEditLine":
        if not math.isfinite(self.start) or not math.isfinite(self.end):
            raise ValueError("Caption timing must be finite.")
        if self.end <= self.start:
            raise ValueError("Caption line end must be after start.")
        if self.original_end <= self.original_start:
            raise ValueError("Original caption window end must be after start.")
        if self.start < self.original_start or self.end > self.original_end:
            raise ValueError("Edited timing must stay inside the original line window.")
        return self


class CaptionApplyRequest(BaseModel):
    """Validated caption editor changes and per-clip presentation settings."""

    lines: list[CaptionEditLine] = Field(max_length=1000)
    caption_size: CaptionSize = "medium"
    caption_position: CaptionPosition = "lower"
    apply_to_all: bool = False
    split_top_percent: int | None = Field(default=None, ge=25, le=60)
    split_bottom_mode: BottomMode | None = None
    split_bottom_box: dict[str, float] | None = None

    @model_validator(mode="after")
    def _valid_no_overlaps(self) -> "CaptionApplyRequest":
        previous_end = 0.0
        for line in sorted(self.lines, key=lambda item: item.start):
            if line.start < previous_end:
                raise ValueError("Caption lines must not overlap.")
            previous_end = line.end
        return self


class CaptionApplyResponse(BaseModel):
    """Result of a caption-only apply operation."""

    job_id: str
    clip: int = Field(ge=1)
    caption_size: CaptionSize
    caption_position: CaptionPosition


class SplitAreasRequest(BaseModel):
    """Manual source boxes or an explicit handoff to automatic selection."""

    manual_facecam_box: FacecamBox | None = None
    split_bottom_box: FacecamBox | None = None
    skip_ai: bool = False


class RerenderRequest(BaseModel):
    """Options for rendering one existing horizontal clip again."""

    template: TemplateOption = "auto"
    caption_style: CaptionStyleName = "bold_pop"
    show_hook: bool = False
    caption_size: CaptionSize = "medium"
    caption_position: CaptionPosition = "lower"
    split_top_percent: int | None = Field(default=None, ge=25, le=60)
    split_bottom_mode: BottomMode | None = None
    split_bottom_box: dict[str, float] | None = None


class JobStatus(BaseModel):
    """Live status of a video processing job."""

    job_id: str = Field(..., description="Unique job identifier")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: JobStage = Field(default=JobStage.QUEUED)
    stage_index: int = Field(default=0, ge=0, le=7)
    progress_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    current_action: str = Field(default="Job initialized")
    error: str | None = Field(default=None)
    source_type: str = Field(default="upload")
    source_title: str = Field(default="")
    download_speed: float | None = Field(default=None, ge=0)
    download_eta: float | None = Field(default=None, ge=0)
    download_percent: float = Field(default=0, ge=0, le=100)
    clips: list[MomentItem] = Field(default_factory=list)
