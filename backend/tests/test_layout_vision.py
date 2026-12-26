"""Focused tests for per-job layout vision and explicit Split Screen priorities."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from google.genai import types
from pydantic import BaseModel

from backend.app.llm.provider import LLMParseError
from backend.app.pipeline import layout_vision
from backend.app.pipeline.layouts import layout

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)


class FakeVisionProvider:
    def __init__(self) -> None:
        self.calls: list[list[str | types.Part]] = []

    def generate_json(
        self,
        model: str,
        prompt: str | list[str | types.Part],
        response_schema: type[_SchemaT],
    ) -> _SchemaT:
        assert model
        assert isinstance(prompt, list)
        self.calls.append(prompt)
        return response_schema.model_validate(
            {
                "content_type": "gameplay_with_facecam",
                "facecam_boxes": [
                    {"frame_index": 0, "box_2d": [-10, 100, 400, 500]},
                    {"frame_index": 1, "box_2d": [0, 120, 420, 520]},
                ],
                "stability": 0.9,
                "recommended_template": "split_screen",
                "reason": "A stable facecam sits beside the gameplay.",
            }
        )


def test_layout_vision_caches_one_multiframe_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    cache_path = tmp_path / "layout_vision.json"
    parts = [types.Part.from_bytes(data=b"image", mime_type="image/jpeg") for _ in range(6)]
    monkeypatch.setattr(layout_vision, "_sample_frame_parts", lambda _path: parts)
    provider = FakeVisionProvider()

    first = layout_vision.load_or_analyze_video(source, cache_path, provider=provider)
    second = layout_vision.load_or_analyze_video(source, cache_path, provider=provider)

    assert first.result is not None
    assert second == first
    assert len(provider.calls) == 1
    assert len(provider.calls[0]) == 7
    box = layout_vision.normalized_facecam_box(first.result)
    assert box == pytest.approx({"x": 0.11, "y": 0.0, "w": 0.4, "h": 0.41})


def test_failed_vision_request_is_cached_for_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    parts = [types.Part.from_bytes(data=b"image", mime_type="image/jpeg") for _ in range(6)]
    monkeypatch.setattr(layout_vision, "_sample_frame_parts", lambda _path: parts)

    class FailedProvider:
        calls = 0

        def generate_json(
            self,
            _model: str,
            _prompt: str | list[str | types.Part],
            _response_schema: type[_SchemaT],
        ) -> _SchemaT:
            self.calls += 1
            raise LLMParseError("invalid test response")

    provider = FailedProvider()
    cache_path = tmp_path / "layout_vision.json"

    first = layout_vision.load_or_analyze_video(source, cache_path, provider=provider)
    second = layout_vision.load_or_analyze_video(source, cache_path, provider=provider)

    assert first.result is None
    assert first.failure_reason == "LLMParseError"
    assert second == first
    assert provider.calls == 1


@pytest.mark.parametrize(
    ("manual_box", "vision_box", "expected", "reason"),
    [
        (
            {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
            {"x": 0.5, "y": 0.2, "w": 0.25, "h": 0.4},
            (20, 20, 60, 40),
            "manual facecam area",
        ),
        (
            None,
            {"x": 0.5, "y": 0.2, "w": 0.25, "h": 0.4},
            (100, 20, 50, 40),
            "Gemini vision facecam area",
        ),
        (
            None,
            None,
            (8, 55, 64, 40),
            "bottom-left preset",
        ),
    ],
)
def test_explicit_split_screen_uses_manual_vision_then_preset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manual_box: dict[str, float] | None,
    vision_box: dict[str, float] | None,
    expected: tuple[int, int, int, int],
    reason: str,
) -> None:
    source = tmp_path / "clip.mp4"
    captured: list[layout.FacecamRegion] = []
    monkeypatch.setattr(
        layout,
        "_video_info",
        lambda _path: ({}, 200, 100, 30.0, 2.0),
    )

    def render(
        _clip: Path,
        output: Path,
        facecam: layout.FacecamRegion,
        *,
        progress_callback: layout.ProgressCallback | None,
        top_percent: int | None,
        bottom_mode: str,
        bottom_box: dict[str, float] | None,
    ) -> Path:
        assert top_percent is None
        assert bottom_mode == "fit"
        assert bottom_box is None
        captured.append(facecam)
        return output

    monkeypatch.setattr(layout, "_render_split_screen", render)
    result = layout.split_screen(
        source,
        layout.LayoutOptions(
            output_path=tmp_path / "split.mp4",
            template="split_screen",
            facecam_box=manual_box,
            vision_facecam_box=vision_box,
        ),
    )

    assert result.template == "split_screen"
    assert reason in result.reason
    facecam = captured[0]
    assert (facecam.x, facecam.y, facecam.width, facecam.height) == expected


def test_auto_uses_vision_recommendation_without_cpu_face_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    monkeypatch.setattr(
        layout,
        "analyze_clip",
        lambda *_args, **_kwargs: pytest.fail("Auto called the CPU detector despite vision data"),
    )
    monkeypatch.setattr(
        layout,
        "fit_blur",
        lambda _clip, options, _progress=None: layout.LayoutResult(
            output_path=options.output_path,
            template="fit_blur",
            reason=options.reason or "",
        ),
    )

    result = layout.auto(
        source,
        layout.LayoutOptions(
            output_path=tmp_path / "auto.mp4",
            template="auto",
            vision_template="fit_blur",
            vision_reason="Text-heavy slides are the main content.",
        ),
    )

    assert result.template == "fit_blur"
    assert "Gemini vision recommended fit_blur" in result.reason


def test_split_screen_preserves_explicit_fit_mode_with_a_bottom_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    captured_modes: list[str] = []
    monkeypatch.setattr(layout, "_video_info", lambda _path: ({}, 200, 100, 30.0, 2.0))

    def render(
        _clip: Path,
        output: Path,
        _facecam: layout.FacecamRegion,
        *,
        progress_callback: layout.ProgressCallback | None,
        top_percent: int | None,
        bottom_mode: str,
        bottom_box: dict[str, float] | None,
    ) -> Path:
        assert progress_callback is None
        assert top_percent == 40
        assert bottom_box is not None
        captured_modes.append(bottom_mode)
        return output

    monkeypatch.setattr(layout, "_render_split_screen", render)
    layout.split_screen(
        source,
        layout.LayoutOptions(
            output_path=tmp_path / "split.mp4",
            template="split_screen",
            facecam_box={"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
            bottom_box={"x": 0.25, "y": 0.2, "w": 0.5, "h": 0.7},
            top_percent=40,
            bottom_mode="fit",
        ),
    )

    assert captured_modes == ["fit"]
