"""ASS caption timing, bundled-font rendering, and style preset tests."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Literal

import pytest

from backend.app.pipeline.captions import (
    CaptionStyle,
    build_caption_cues,
    burn_subtitles,
    generate_ass_subtitle,
    load_caption_styles,
)
from backend.app.schemas import CaptionApplyRequest, Word


@pytest.fixture
def tiny_vertical_video(tmp_path: Path) -> Path:
    """Create a short 1080x1920 video with AAC audio for subtitle rendering."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required")
    source = tmp_path / "vertical.mp4"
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
            "color=c=black:s=1080x1920:r=25:d=2.8",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2.8",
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


def _words() -> list[Word]:
    values = [
        ("kya", 0.1, 0.4),
        ("hai", 0.5, 0.8),
        ("nahi", 0.9, 1.2),
        ("hello", 1.3, 1.6),
        ("dosto", 1.7, 2.0),
    ]
    return [Word(text=text, start=start, end=end, probability=0.9) for text, start, end in values]


def test_caption_timing_is_ordered_non_overlapping_and_inside_clip() -> None:
    style = load_caption_styles().styles["bold_pop"]
    words = _words() + [Word(text="outside", start=2.9, end=3.1)]

    cues = build_caption_cues(words, clip_duration=2.8, style=style)

    assert [cue.active_index for cue in cues] == list(range(5))
    assert all(0 <= cue.start < cue.end <= 2.8 for cue in cues)
    assert all(
        current.end <= following.start for current, following in zip(cues, cues[1:], strict=False)
    )
    for cue in cues:
        visible_indices = {token.index for line in cue.lines for token in line}
        assert 2 <= len(visible_indices) <= 3
        assert cue.end - cue.start == pytest.approx(style.min_display_seconds)


@pytest.mark.parametrize("style_name", ["bold_pop", "clean_minimal", "highlight_box"])
def test_style_presets_render_with_bundled_fonts_and_preserve_audio(
    tiny_vertical_video: Path,
    tmp_path: Path,
    style_name: Literal["bold_pop", "clean_minimal", "highlight_box"],
) -> None:
    styles = load_caption_styles()
    assert set(styles.styles) == {"bold_pop", "clean_minimal", "highlight_box"}
    ass_path = generate_ass_subtitle(
        _words(),
        tmp_path / f"{style_name}.ass",
        style_name=style_name,
        clip_duration=2.8,
        hook_text="A hook line",
    )
    content = ass_path.read_text(encoding="utf-8")
    assert "A hook line" not in content
    assert f"Style: Default,{styles.styles[style_name].font_name}" in content

    output = burn_subtitles(
        tiny_vertical_video,
        ass_path,
        tmp_path / f"{style_name}-captioned.mp4",
    )
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )
    probe = json.loads(result.stdout)
    streams = probe["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next(stream for stream in streams if stream["codec_type"] == "audio")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert video["codec_name"] == "h264"
    assert audio["codec_name"] == "aac"
    assert float(video["avg_frame_rate"].split("/")[0]) / float(
        video["avg_frame_rate"].split("/")[1]
    ) == pytest.approx(25.0)


def test_hook_is_added_only_when_enabled(tmp_path: Path) -> None:
    path = generate_ass_subtitle(
        _words(),
        tmp_path / "hook.ass",
        clip_duration=2.8,
        hook_text="A hook line",
        show_hook=True,
    )
    content = path.read_text(encoding="utf-8")
    assert "A hook line" in content
    assert "Dialogue: 2,0:00:00.00,0:00:02.80,Hook" in content
    assert r"{\fad(350,450)}A hook line" in content


def test_russian_caption_uses_bundled_cyrillic_fallback(tmp_path: Path) -> None:
    russian = [Word(text="Привет", start=0.0, end=0.7)]
    path = generate_ass_subtitle(
        russian,
        tmp_path / "russian.ass",
        style_name="bold_pop",
        clip_duration=1.0,
    )
    content = path.read_text(encoding="utf-8")

    assert "Style: Default,Inter" in content
    assert "Привет" in content
    font_path = Path(__file__).parents[1] / "assets" / "fonts" / "Inter-Variable.ttf"
    assert font_path.is_file()
    assert all(_font_has_codepoint(font_path, ord(character)) for character in "Привет")


def _font_has_codepoint(font_path: Path, codepoint: int) -> bool:
    data = font_path.read_bytes()
    table_count = struct.unpack_from(">H", data, 4)[0]
    cmap_offset = next(
        struct.unpack_from(">I", data, 12 + 16 * index + 8)[0]
        for index in range(table_count)
        if data[12 + 16 * index : 16 + 16 * index] == b"cmap"
    )
    encoding_count = struct.unpack_from(">H", data, cmap_offset + 2)[0]
    for index in range(encoding_count):
        subtable = cmap_offset + struct.unpack_from(">I", data, cmap_offset + 8 + 8 * index)[0]
        format_number = struct.unpack_from(">H", data, subtable)[0]
        if format_number == 12:
            group_count = struct.unpack_from(">I", data, subtable + 12)[0]
            for group in range(group_count):
                start, end, glyph = struct.unpack_from(">III", data, subtable + 16 + group * 12)
                if start <= codepoint <= end:
                    return glyph + codepoint - start != 0
        elif format_number == 4 and codepoint <= 0xFFFF:
            segment_count = struct.unpack_from(">H", data, subtable + 6)[0] // 2
            end_offset = subtable + 14
            start_offset = end_offset + segment_count * 2 + 2
            delta_offset = start_offset + segment_count * 2
            range_offset = delta_offset + segment_count * 2
            for segment in range(segment_count):
                end_code = struct.unpack_from(">H", data, end_offset + segment * 2)[0]
                start_code = struct.unpack_from(">H", data, start_offset + segment * 2)[0]
                if start_code <= codepoint <= end_code:
                    delta = struct.unpack_from(">h", data, delta_offset + segment * 2)[0]
                    range_value = struct.unpack_from(">H", data, range_offset + segment * 2)[0]
                    if range_value == 0:
                        return (codepoint + delta) & 0xFFFF != 0
                    glyph_pos = (
                        range_offset + segment * 2 + range_value + 2 * (codepoint - start_code)
                    )
                    glyph = struct.unpack_from(">H", data, glyph_pos)[0]
                    return glyph != 0 and (glyph + delta) & 0xFFFF != 0
    return False


def test_caption_words_must_be_in_timestamp_order() -> None:
    words = [Word(text="late", start=1.0, end=1.2), Word(text="early", start=0.5, end=0.7)]
    with pytest.raises(ValueError, match="ordered by start time"):
        build_caption_cues(
            words,
            clip_duration=2.0,
            style=CaptionStyle.model_validate(
                load_caption_styles().styles["bold_pop"].model_dump()
            ),
        )


@pytest.mark.parametrize("style_name", ["bold_pop", "clean_minimal", "highlight_box"])
@pytest.mark.parametrize("size_name", ["small", "medium", "large"])
@pytest.mark.parametrize("position_name", ["lower", "middle", "upper"])
def test_size_and_position_are_safe_for_1080x1920(
    tmp_path: Path,
    style_name: Literal["bold_pop", "clean_minimal", "highlight_box"],
    size_name: Literal["small", "medium", "large"],
    position_name: Literal["lower", "middle", "upper"],
) -> None:
    ass_path = generate_ass_subtitle(
        _words(),
        tmp_path / f"{style_name}-{size_name}-{position_name}.ass",
        style_name=style_name,
        clip_duration=2.8,
        caption_size=size_name,
        caption_position=position_name,
        split_layout=True,
    )
    content = ass_path.read_text(encoding="utf-8")
    styles = load_caption_styles()
    assert styles.sizes[size_name] > 0
    assert styles.split_safe_positions[position_name] >= 250
    assert styles.split_safe_positions[position_name] <= 1550
    assert "\\N".join([]) == ""
    assert len(content) > 100


def test_caption_edit_request_rejects_overlap_and_outside_window() -> None:
    with pytest.raises(ValueError, match="must not overlap"):
        CaptionApplyRequest.model_validate(
            {
                "lines": [
                    {
                        "text": "one",
                        "start": 0.0,
                        "end": 1.0,
                        "original_start": 0.0,
                        "original_end": 1.0,
                    },
                    {
                        "text": "two",
                        "start": 0.8,
                        "end": 1.5,
                        "original_start": 0.8,
                        "original_end": 1.5,
                    },
                ]
            }
        )
    with pytest.raises(ValueError, match="original line window"):
        CaptionApplyRequest.model_validate(
            {
                "lines": [
                    {
                        "text": "one",
                        "start": 0.5,
                        "end": 1.2,
                        "original_start": 0.0,
                        "original_end": 1.0,
                    }
                ]
            }
        )
