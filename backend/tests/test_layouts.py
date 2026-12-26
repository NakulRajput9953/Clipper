"""Synthetic FFmpeg coverage for vertical layout templates and auto selection."""

from __future__ import annotations

import inspect
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.pipeline import reframe
from backend.app.pipeline.layouts import layout
from backend.app.pipeline.layouts.split_spec import split_layout_spec


@pytest.fixture
def tiny_av_video(tmp_path: Path) -> Path:
    """Create a two-second horizontal video with audio."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required")
    source = tmp_path / "synthetic.mp4"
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
            "testsrc2=size=320x240:rate=25:duration=2",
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
    path: Path, sample_fps: float, callback: reframe.ProgressCallback | None
) -> tuple[list[float], list[list[reframe.FaceBox]], int, int, float, float]:
    assert path.is_file()
    assert sample_fps > 0
    if callback:
        callback(0.0, "Finding faces (test samples)")
    samples = [[] for _ in range(8)]
    return [index / 4 for index in range(8)], samples, 8, 320, 240.0, 2.0


def _analysis(kind: str) -> layout.ClipAnalysis:
    if kind == "talking-head":
        faces = [[(110.0, 40.0, 100.0, 110.0)] for _ in range(8)]
        motion, edges = 0.06, 0.04
    elif kind == "corner-facecam":
        faces = [[(15.0, 15.0, 30.0, 30.0)] for _ in range(8)]
        motion, edges = 0.06, 0.04
    else:
        faces = [[] for _ in range(8)]
        motion, edges = 0.0, 0.08
    return layout.ClipAnalysis(
        width=320,
        height=240,
        fps=25.0,
        duration=2.0,
        face_samples=faces,
        motion_score=motion,
        edge_density=edges,
    )


def _probe_output(path: Path) -> dict[str, object]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def _assert_vertical_with_audio(path: Path) -> None:
    probe = _probe_output(path)
    streams = probe["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next(stream for stream in streams if stream["codec_type"] == "audio")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert video["codec_name"] == "h264"
    assert audio["codec_name"] == "aac"
    assert float(video["avg_frame_rate"].split("/")[0]) / float(
        video["avg_frame_rate"].split("/")[1]
    ) == pytest.approx(25.0)


def _assert_no_near_black_band(path: Path) -> None:
    import cv2

    capture = cv2.VideoCapture(str(path))
    try:
        ok, frame = capture.read()
    finally:
        capture.release()
    assert ok and frame is not None
    row_means = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).mean(axis=1)
    assert sum(mean < 8 for mean in row_means) < 192


def test_layout_renderers_share_one_signature() -> None:
    signatures = {
        inspect.signature(renderer)
        for renderer in (layout.auto, layout.face_focus, layout.fit_blur, layout.split_screen)
    }
    assert len(signatures) == 1
    assert tuple(next(iter(signatures)).parameters) == ("clip_path", "options", "progress")


@pytest.mark.parametrize("template", ["auto", "face_focus", "fit_blur", "split_screen"])
@pytest.mark.parametrize("with_boxes", [False, True])
@pytest.mark.parametrize("bottom_mode", ["fit", "fill"])
def test_all_layouts_share_options_contract(
    tiny_av_video: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    template: layout.TemplateName,
    with_boxes: bool,
    bottom_mode: str,
) -> None:
    manual_box = {"x": 0.08, "y": 0.1, "w": 0.3, "h": 0.35} if with_boxes else None
    bottom_box = {"x": 0.25, "y": 0.3, "w": 0.5, "h": 0.5} if with_boxes else None
    options = layout.LayoutOptions(
        output_path=tmp_path / f"{template}-{with_boxes}-{bottom_mode}.mp4",
        template=template,
        top_percent=40,
        facecam_box=manual_box,
        bottom_box=bottom_box,
        bottom_mode=bottom_mode,
        vision_template="split_screen" if template == "auto" and not with_boxes else None,
    )
    renderer = getattr(layout, template)
    result = renderer(tiny_av_video, options, None)

    _assert_vertical_with_audio(result.output_path)
    _assert_no_near_black_band(result.output_path)


def test_face_focus_fit_blur_and_split_screen_render_vertical_with_audio(
    tiny_av_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reframe, "_sample_faces", _no_face_samples)

    def fake_analysis(
        path: Path, *, progress_callback: layout.ProgressCallback | None = None
    ) -> layout.ClipAnalysis:
        assert path.is_file()
        if progress_callback:
            progress_callback(100, "Synthetic analysis complete")
        return _analysis("corner-facecam")

    monkeypatch.setattr(layout, "analyze_clip", fake_analysis)

    face_focus = layout.face_focus(
        tiny_av_video,
        layout.LayoutOptions(output_path=tmp_path / "face-focus.mp4", template="face_focus"),
    )
    fit_blur = layout.fit_blur(
        tiny_av_video,
        layout.LayoutOptions(output_path=tmp_path / "fit-blur.mp4", template="fit_blur"),
    )
    split = layout.split_screen(
        tiny_av_video,
        layout.LayoutOptions(output_path=tmp_path / "split-screen.mp4", template="split_screen"),
    )

    for result in (face_focus, fit_blur, split):
        _assert_vertical_with_audio(result.output_path)
        assert result.suitable
        assert result.reason
    assert face_focus.template == "face_focus"
    assert fit_blur.template == "fit_blur"
    assert split.template == "split_screen"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("talking-head", "face_focus"),
        ("screen", "fit_blur"),
        ("corner-facecam", "split_screen"),
    ],
)
def test_auto_selects_template_for_synthetic_scenes(
    tiny_av_video: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    expected: str,
) -> None:
    monkeypatch.setattr(reframe, "_sample_faces", _no_face_samples)
    input_path = tmp_path / f"{kind}-input.mp4"
    shutil.copyfile(tiny_av_video, input_path)

    def fake_analysis(
        path: Path, *, progress_callback: layout.ProgressCallback | None = None
    ) -> layout.ClipAnalysis:
        if progress_callback:
            progress_callback(100, "Synthetic analysis complete")
        return _analysis(path.stem.removesuffix("-input"))

    monkeypatch.setattr(layout, "analyze_clip", fake_analysis)

    result = layout.auto(
        input_path,
        layout.LayoutOptions(output_path=tmp_path / f"{kind}.mp4", template="auto"),
    )

    assert result.template == expected
    assert result.reason
    _assert_vertical_with_audio(result.output_path)


def test_facecam_must_be_small_stable_and_in_a_corner() -> None:
    stable = _analysis("corner-facecam")
    assert layout.find_facecam_region(stable) is not None

    moving = stable.model_copy(
        update={"face_samples": [[(15.0 + index * 30, 15.0, 30.0, 30.0)] for index in range(8)]}
    )
    assert layout.find_facecam_region(moving) is None


def test_split_layout_spec_is_tight_and_slider_clamped() -> None:
    default_spec = split_layout_spec(320, 240)
    boxed_default_spec = split_layout_spec(
        320, 240, bottom_box={"x": 0.2, "y": 0.1, "w": 0.6, "h": 0.8}
    )
    assert default_spec.top_height == 1110
    assert default_spec.bottom_height == 810
    assert default_spec.fit_height == 810
    assert default_spec.leftover == 0
    assert default_spec.bottom_mode == "fit"
    assert boxed_default_spec.bottom_mode == "fill"

    slider_spec = split_layout_spec(320, 240, top_percent=50)
    assert slider_spec.top_height == 960
    assert slider_spec.bottom_height == 960
    assert slider_spec.fit_height == 810
    assert slider_spec.top_y == 75
    assert slider_spec.bottom_y == 1035

    fill_spec = split_layout_spec(
        320,
        240,
        top_percent=40,
        bottom_box={"x": 0.2, "y": 0.1, "w": 0.6, "h": 0.8},
        bottom_mode="fill",
    )
    assert fill_spec.bottom_mode == "fill"
    assert fill_spec.fit_height == 1152
    assert fill_spec.leftover == 0


@pytest.mark.parametrize("bottom_mode", ["fit", "fill"])
def test_split_render_has_no_black_side_or_horizontal_padding(
    tiny_av_video: Path,
    tmp_path: Path,
    bottom_mode: str,
) -> None:
    facecam = layout.FacecamRegion(
        x=0,
        y=0,
        width=80,
        height=80,
        side="left",
        sample_fraction=1.0,
    )
    output = layout._render_split_screen(
        tiny_av_video,
        tmp_path / f"split-{bottom_mode}.mp4",
        facecam,
        progress_callback=None,
        top_percent=40,
        bottom_mode=bottom_mode,
        bottom_box=({"x": 0.25, "y": 0.1, "w": 0.5, "h": 0.8} if bottom_mode == "fill" else None),
    )
    _assert_vertical_with_audio(output)
    probe = reframe._probe(output)
    video = next(stream for stream in probe["streams"] if stream.get("codec_type") == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    still = tmp_path / f"{bottom_mode}-still.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(output),
            "-frames:v",
            "1",
            str(still),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    import cv2

    frame = cv2.imread(str(still))
    assert frame is not None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    row_means = gray.mean(axis=1)
    near_black_rows = [index for index, mean in enumerate(row_means) if mean < 8]
    assert len(near_black_rows) < 192


def test_split_screen_without_facecam_uses_bottom_left_preset(
    tiny_av_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = layout.split_screen(
        tiny_av_video,
        layout.LayoutOptions(output_path=tmp_path / "preset.mp4", template="split_screen"),
    )

    assert result.template == "split_screen"
    assert "bottom-left preset" in result.reason
    assert result.warning is None
    _assert_vertical_with_audio(result.output_path)
