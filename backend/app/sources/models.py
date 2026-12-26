"""Shared contracts for local and remote video sources."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field


class SourceMetadata(BaseModel):
    """Safe descriptive metadata attached to a source video."""

    source_type: str
    title: str = ""
    channel: str = ""
    duration_seconds: float | None = Field(default=None, ge=0)
    thumbnail: str | None = None
    video_id: str | None = None


class SourceResult(BaseModel):
    """A local file path and metadata, ready for the existing pipeline."""

    path: Path
    metadata: SourceMetadata


class VideoSource(Protocol):
    """Source adapter contract; pipeline consumers receive a local video path."""

    def prepare(self) -> SourceResult:
        """Return a prepared local video and its descriptive metadata."""


ProgressCallback = Callable[[float, str, float | None, float | None], None]
