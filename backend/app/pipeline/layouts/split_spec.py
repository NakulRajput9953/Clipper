"""Shared Split Screen slot math for backend rendering and API previews."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920
TOP_MIN_PERCENT = 25
TOP_MAX_PERCENT = 60
DEFAULT_TOP_PERCENT = 40
BottomMode = Literal["fit", "fill"]


class SplitLayoutSpec(BaseModel):
    """Validated geometry for one Split Screen stack."""

    top_height: int = Field(ge=480, le=1152)
    bottom_height: int = Field(ge=768, le=1440)
    bottom_y: int = Field(ge=0)
    top_y: int = Field(ge=0)
    content_width: int = OUTPUT_WIDTH
    content_height: int = OUTPUT_HEIGHT
    fit_height: int = Field(ge=1)
    leftover: int = Field(ge=0)
    bottom_mode: BottomMode


def split_layout_spec(
    source_width: int,
    source_height: int,
    *,
    top_percent: int | None = None,
    bottom_box: dict[str, float] | None = None,
    bottom_mode: BottomMode | None = None,
) -> SplitLayoutSpec:
    """Compute tight top/bottom slots and the bottom fitted height."""
    if source_width <= 0 or source_height <= 0:
        raise ValueError("Split Screen source dimensions must be positive.")

    natural_fit_height = round(OUTPUT_WIDTH * source_height / source_width)

    if bottom_mode is None:
        bottom_mode = "fill" if bottom_box is not None else "fit"

    if top_percent is None:
        top_height = OUTPUT_HEIGHT - natural_fit_height
        top_height = round(top_height)
    else:
        top_height = round(OUTPUT_HEIGHT * top_percent / 100)

    top_height = max(
        round(OUTPUT_HEIGHT * TOP_MIN_PERCENT / 100),
        min(round(OUTPUT_HEIGHT * TOP_MAX_PERCENT / 100), top_height),
    )
    bottom_height = OUTPUT_HEIGHT - top_height

    fit_height = min(bottom_height, natural_fit_height) if bottom_mode == "fit" else bottom_height
    leftover = bottom_height - fit_height
    top_extra = OUTPUT_HEIGHT - top_height - fit_height
    top_extra = max(0, top_extra)
    top_y = top_extra // 2
    bottom_y = top_height + top_extra // 2

    return SplitLayoutSpec(
        top_height=top_height,
        bottom_height=bottom_height,
        bottom_y=bottom_y,
        top_y=top_y,
        content_width=OUTPUT_WIDTH,
        content_height=OUTPUT_HEIGHT,
        fit_height=fit_height,
        leftover=leftover,
        bottom_mode=bottom_mode,
    )
