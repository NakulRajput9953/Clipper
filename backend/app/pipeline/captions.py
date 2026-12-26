"""ASS caption generation and libass rendering, independent of layout templates."""

from __future__ import annotations

import logging
import math
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.config import get_settings
from backend.app.pipeline import reframe
from backend.app.schemas import Word

_PLAY_RES_X = 1080
_PLAY_RES_Y = 1920
_PRESET_NAMES = {"bold_pop", "clean_minimal", "highlight_box"}
logger = logging.getLogger(__name__)


class CaptionError(RuntimeError):
    """Raised when caption styles, ASS generation, or subtitle rendering fails."""


class CaptionStyle(BaseModel):
    """Editable appearance and timing settings for one caption preset."""

    font_name: str = Field(min_length=1)
    font_size: int = Field(gt=0, le=180)
    primary_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    active_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    box_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    bold: bool
    outline_width: float = Field(ge=0, le=20)
    shadow: float = Field(ge=0, le=20)
    active_scale: int = Field(ge=100, le=140)
    underline_active: bool
    highlight_box: bool
    min_display_seconds: float = Field(gt=0, le=2)
    margin_vertical: int = Field(ge=250, le=700)
    hook_margin_vertical: int = Field(ge=50, le=400)
    max_chars_per_line: int = Field(ge=8, le=80)
    glyph_width_factor: float = Field(gt=0, le=1)
    line_spacing: float = Field(gt=1, le=2)
    box_padding: int = Field(ge=0, le=80)
    box_radius: int = Field(ge=0, le=80)


class CaptionStyles(BaseModel):
    """The three supported caption presets from the editable config file."""

    styles: dict[str, CaptionStyle]
    sizes: dict[str, float] = Field(default_factory=dict)
    positions: dict[str, int] = Field(default_factory=dict)
    split_safe_positions: dict[str, int] = Field(default_factory=dict)
    script_fallbacks: dict[str, str] = Field(default_factory=dict)


class CaptionToken(BaseModel):
    """One visible word (or wrapped portion) and its source word index."""

    index: int = Field(ge=0)
    text: str = Field(min_length=1)


class CaptionCue(BaseModel):
    """A non-overlapping caption window with one active spoken word."""

    start: float = Field(ge=0)
    end: float = Field(gt=0)
    active_index: int = Field(ge=0)
    lines: list[list[CaptionToken]]


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_caption_styles(styles_path: Path | None = None) -> CaptionStyles:
    """Load and validate all three named presets from the project JSON file."""
    path = styles_path or _project_root() / "config" / "caption_styles.json"
    try:
        styles = CaptionStyles.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaptionError(f"Could not load caption styles from '{path.name}'.") from exc
    if set(styles.styles) != _PRESET_NAMES:
        raise CaptionError(
            "Caption style config must contain bold_pop, clean_minimal, and highlight_box."
        )
    return styles


def _wrap_window(
    words: Sequence[Word], start: int, end: int, max_chars: int
) -> list[list[CaptionToken]]:
    lines: list[list[CaptionToken]] = []
    current: list[CaptionToken] = []
    current_length = 0
    for index in range(start, end):
        text = words[index].text.strip()
        if not text:
            continue
        parts = [text[offset : offset + max_chars] for offset in range(0, len(text), max_chars)]
        if len(parts) > 1:
            if current:
                lines.append(current)
                current = []
                current_length = 0
            lines.extend([[CaptionToken(index=index, text=part)] for part in parts])
            continue
        required = len(text) + (1 if current else 0)
        if current and current_length + required > max_chars:
            lines.append(current)
            current = []
            current_length = 0
        if current:
            current_length += 1
        current.append(CaptionToken(index=index, text=text))
        current_length += len(text)
    if current:
        lines.append(current)
    if len(lines) > 2:
        flattened = [token for line in lines for token in line]
        lines = []
        current = []
        current_length = 0
        for token in flattened:
            required = len(token.text) + (1 if current else 0)
            if current and current_length + required > max_chars:
                lines.append(current)
                if len(lines) == 2:
                    break
                current = []
                current_length = 0
            if current:
                current_length += 1
            current.append(token)
            current_length += len(token.text)
        if current and len(lines) < 2:
            lines.append(current)
    return lines


def build_caption_cues(
    words: Sequence[Word],
    *,
    clip_duration: float,
    style: CaptionStyle,
) -> list[CaptionCue]:
    """Build word-synchronized context windows without overlap or clip overrun."""
    if not math.isfinite(clip_duration) or clip_duration <= 0:
        raise ValueError("clip_duration must be a positive finite number.")
    previous_start = -1.0
    for word in words:
        if not math.isfinite(word.start) or not math.isfinite(word.end):
            raise ValueError("Caption word timestamps must be finite.")
        if word.start < previous_start:
            raise ValueError("Caption words must be ordered by start time.")
        previous_start = word.start

    cues: list[CaptionCue] = []
    for index, word in enumerate(words):
        start = max(0.0, word.start)
        if start >= clip_duration or not word.text.strip():
            continue
        next_start = words[index + 1].start if index + 1 < len(words) else clip_duration
        requested_end = max(word.end, start + style.min_display_seconds)
        end = min(clip_duration, requested_end, max(start, next_start))
        if end <= start:
            continue
        window_start = max(0, index - 1)
        window_end = min(len(words), index + 2)
        lines = _wrap_window(words, window_start, window_end, style.max_chars_per_line)
        if lines:
            cues.append(
                CaptionCue(
                    start=start,
                    end=end,
                    active_index=index,
                    lines=lines,
                )
            )
    return cues


def _ass_time(seconds: float) -> str:
    centiseconds = max(0, round(seconds * 100))
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    whole_seconds, fractional = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fractional:02d}"


def _ass_color(color: str, *, alpha: int = 0) -> str:
    red, green, blue = (int(color[index : index + 2], 16) for index in (1, 3, 5))
    return f"&H{alpha:02X}{blue:02X}{green:02X}{red:02X}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def _style_line(
    name: str,
    *,
    font_name: str,
    font_size: int,
    primary_color: str,
    secondary_color: str,
    outline_color: str,
    back_color: str,
    bold: bool,
    border_style: int,
    outline: float,
    shadow: float,
    alignment: int,
    margin_vertical: int,
) -> str:
    fields = [
        name,
        font_name,
        str(font_size),
        primary_color,
        secondary_color,
        outline_color,
        back_color,
        "-1" if bold else "0",
        "0",
        "0",
        "0",
        "100",
        "100",
        "0",
        "0",
        str(border_style),
        f"{outline:g}",
        f"{shadow:g}",
        str(alignment),
        "40",
        "40",
        str(margin_vertical),
        "1",
    ]
    return "Style: " + ",".join(fields)


def _ass_header(style: CaptionStyle) -> str:
    primary = _ass_color(style.primary_color)
    active = _ass_color(style.active_color)
    outline = _ass_color(style.outline_color)
    background = _ass_color(style.box_color)
    return "\n".join(
        [
            "[Script Info]",
            "Title: Clipper word captions",
            "ScriptType: v4.00+",
            f"PlayResX: {_PLAY_RES_X}",
            f"PlayResY: {_PLAY_RES_Y}",
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            _style_line(
                "Default",
                font_name=style.font_name,
                font_size=style.font_size,
                primary_color=primary,
                secondary_color=active,
                outline_color=outline,
                back_color=background,
                bold=style.bold,
                border_style=1,
                outline=style.outline_width,
                shadow=style.shadow,
                alignment=2,
                margin_vertical=style.margin_vertical,
            ),
            _style_line(
                "Hook",
                font_name=style.font_name,
                font_size=max(24, round(style.font_size * 0.72)),
                primary_color=primary,
                secondary_color=active,
                outline_color=outline,
                back_color=background,
                bold=True,
                border_style=1,
                outline=style.outline_width,
                shadow=style.shadow,
                alignment=8,
                margin_vertical=style.hook_margin_vertical,
            ),
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )


def _rounded_box_dialogue(
    cue: CaptionCue,
    style: CaptionStyle,
    *,
    line_index: int,
    token_index: int,
    line: list[CaptionToken],
) -> str:
    token = next(token for token in line if token.index == cue.active_index)
    line_units = (
        sum(max(0.25, len(item.text) * style.glyph_width_factor) for item in line)
        + max(0, len(line) - 1) * 0.3
    )
    before_units = 0.0
    for item in line[:token_index]:
        before_units += max(0.25, len(item.text) * style.glyph_width_factor) + 0.3
    word_units = max(0.25, len(token.text) * style.glyph_width_factor)
    line_width = line_units * style.font_size
    word_width = word_units * style.font_size
    word_center_x = (_PLAY_RES_X - line_width) / 2 + before_units * style.font_size + word_width / 2
    line_center_y = (
        _PLAY_RES_Y
        - style.margin_vertical
        - style.font_size / 2
        + (line_index - (len(cue.lines) - 1) / 2) * style.font_size * style.line_spacing
    )
    padding = style.box_padding
    width = max(1, round(word_width + 2 * padding))
    height = style.font_size + 2 * padding
    radius = min(style.box_radius, width // 2, height // 2)
    x = round(word_center_x - width / 2)
    y = round(line_center_y - height / 2)
    shape = (
        f"m {radius} 0 l {width - radius} 0 "
        f"b {width - radius // 2} 0 {width} {radius // 2} {width} {radius} "
        f"l {width} {height - radius} "
        f"b {width} {height - radius // 2} {width - radius // 2} {height} "
        f"{width - radius} {height} l {radius} {height} "
        f"b {radius // 2} {height} 0 {height - radius // 2} 0 {height - radius} "
        f"l 0 {radius} b 0 {radius // 2} {radius // 2} 0 {radius} 0"
    )
    drawing = (
        f"{{\\an7\\pos({x},{y})\\p1\\bord0\\shad0\\1c{_ass_color(style.box_color)}}}{shape}{{\\p0}}"
    )
    return f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,{drawing}"


def _cue_text(cue: CaptionCue, style: CaptionStyle) -> str:
    rendered_lines: list[str] = []
    for line in cue.lines:
        rendered_tokens: list[str] = []
        for token in line:
            text = _ass_escape(token.text)
            if token.index == cue.active_index:
                if style.highlight_box:
                    text = f"{{\\rDefault\\1c{_ass_color(style.primary_color)}}}{text}"
                else:
                    underline = "\\u1" if style.underline_active else "\\u0"
                    text = (
                        f"{{\\1c{_ass_color(style.active_color)}{underline}"
                        "\\fscx100\\fscy100"
                        f"\\t(0,120,\\fscx{style.active_scale}\\fscy{style.active_scale})}}"
                        f"{text}{{\\rDefault}}"
                    )
            else:
                text = f"{{\\rDefault}}{text}"
            rendered_tokens.append(text)
        rendered_lines.append(" ".join(rendered_tokens))
    return "\\N".join(rendered_lines)


def generate_ass_subtitle(
    words: Sequence[Word],
    output_ass_path: Path,
    *,
    style_name: Literal["bold_pop", "clean_minimal", "highlight_box"] = "bold_pop",
    clip_duration: float | None = None,
    hook_text: str | None = None,
    show_hook: bool = False,
    styles_path: Path | None = None,
    caption_size: Literal["small", "medium", "large"] = "medium",
    caption_position: Literal["lower", "middle", "upper"] = "lower",
    split_layout: bool = False,
) -> Path:
    """Write an ASS overlay with active-word styling and safe-area positioning."""
    styles = load_caption_styles(styles_path)
    if style_name not in styles.styles:
        raise CaptionError(f"Unknown caption style '{style_name}'.")
    style = styles.styles[style_name]
    size_scale = styles.sizes.get(caption_size)
    if size_scale is None:
        raise CaptionError(f"Unknown caption size '{caption_size}'.")
    position_map = styles.split_safe_positions if split_layout else styles.positions
    margin_vertical = position_map.get(caption_position)
    if margin_vertical is None:
        raise CaptionError(f"Unknown caption position '{caption_position}'.")
    style = style.model_copy(
        update={
            "font_size": max(1, round(style.font_size * size_scale)),
            "margin_vertical": margin_vertical,
            "max_chars_per_line": min(
                style.max_chars_per_line,
                26 if caption_size == "large" else 32,
            ),
        }
    )
    text = " ".join(word.text for word in words)
    if any("\u0400" <= character <= "\u052f" for character in text):
        fallback_font = styles.script_fallbacks.get("cyrillic")
        if fallback_font:
            style = style.model_copy(update={"font_name": fallback_font})
    duration = (
        clip_duration
        if clip_duration is not None
        else max((word.end for word in words), default=0.0)
    )
    cues = build_caption_cues(words, clip_duration=duration, style=style)
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [_ass_header(style)]
    for cue in cues:
        if style.highlight_box:
            for line_index, line in enumerate(cue.lines):
                if any(token.index == cue.active_index for token in line):
                    token_index = next(
                        index for index, token in enumerate(line) if token.index == cue.active_index
                    )
                    lines.append(
                        _rounded_box_dialogue(
                            cue,
                            style,
                            line_index=line_index,
                            token_index=token_index,
                            line=line,
                        )
                    )
        lines.append(
            f"Dialogue: 1,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,"
            f"{_cue_text(cue, style)}"
        )
    if show_hook and hook_text and hook_text.strip():
        hook_end = min(3.0, duration)
        lines.append(
            f"Dialogue: 2,0:00:00.00,{_ass_time(hook_end)},Hook,,0,0,0,,"
            f"{{\\fad(350,450)}}{_ass_escape(hook_text.strip())}"
        )
    output_ass_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_ass_path


def _filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's filter-option parser."""
    return str(path.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def burn_subtitles(
    video_path: Path,
    ass_path: Path,
    output_video_path: Path,
    *,
    progress_callback: reframe.ProgressCallback | None = None,
) -> Path:
    """Render the ASS overlay with bundled fonts and preserve source audio."""
    if not ass_path.is_file():
        raise CaptionError(f"ASS subtitle file does not exist: {ass_path.name}")
    fonts_dir = _project_root() / "backend" / "assets" / "fonts"
    if (
        not (fonts_dir / "Anton-Regular.ttf").is_file()
        or not (fonts_dir / "Inter-Variable.ttf").is_file()
    ):
        raise CaptionError("Bundled caption fonts are missing.")

    source_info = reframe._probe(video_path)
    source_video = next(
        (
            stream
            for stream in source_info.get("streams", [])
            if stream.get("codec_type") == "video"
        ),
        None,
    )
    source_audio = next(
        (
            stream
            for stream in source_info.get("streams", [])
            if stream.get("codec_type") == "audio"
        ),
        None,
    )
    if source_video is None or source_audio is None:
        raise CaptionError("Caption input must contain both video and audio streams.")
    source_duration = float(source_info.get("format", {}).get("duration", 0))
    source_fps_text = source_video.get("avg_frame_rate", "0/1")
    source_fps_num, source_fps_den = (int(value) for value in source_fps_text.split("/", 1))
    source_fps = source_fps_num / max(source_fps_den, 1)
    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    subtitles_filter = (
        f"subtitles=filename='{_filter_path(ass_path)}':"
        f"fontsdir='{_filter_path(fonts_dir)}':original_size={_PLAY_RES_X}x{_PLAY_RES_Y}"
    )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-vf",
        subtitles_filter,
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
        "-fps_mode",
        "passthrough",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(output_video_path),
    ]
    if progress_callback:
        progress_callback(5.0, "Adding captions")
    logger.info("Running caption FFmpeg command: %s", subprocess.list2cmdline(command))
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        assert process.stdout is not None
        output_tail: list[str] = []
        for line in process.stdout:
            if len(output_tail) < 20 and not line.startswith(("out_time_ms=", "progress=")):
                output_tail.append(line.strip())
            if line.startswith("out_time_ms=") and progress_callback and source_duration > 0:
                try:
                    seconds = int(line.split("=", 1)[1]) / 1_000_000
                    progress_callback(
                        5.0 + min(90.0, seconds / source_duration * 90.0), "Adding captions"
                    )
                except ValueError:
                    continue
        return_code = process.wait(timeout=get_settings().ffmpeg_timeout_seconds)
        if return_code:
            output_video_path.unlink(missing_ok=True)
            raise CaptionError(f"FFmpeg subtitle rendering failed: {' '.join(output_tail)}")
    except (OSError, subprocess.SubprocessError) as exc:
        output_video_path.unlink(missing_ok=True)
        raise CaptionError(f"Could not render captions: {exc}") from exc

    rendered = reframe._probe(output_video_path)
    video_stream = next(
        (stream for stream in rendered.get("streams", []) if stream.get("codec_type") == "video"),
        None,
    )
    audio_stream = next(
        (stream for stream in rendered.get("streams", []) if stream.get("codec_type") == "audio"),
        None,
    )
    rendered_duration = float(rendered.get("format", {}).get("duration", 0))
    if video_stream is None or audio_stream is None:
        output_video_path.unlink(missing_ok=True)
        raise CaptionError("Caption output is missing its video or audio stream.")
    output_fps_text = video_stream.get("avg_frame_rate", "0/1")
    output_fps_num, output_fps_den = (int(value) for value in output_fps_text.split("/", 1))
    output_fps = output_fps_num / max(output_fps_den, 1)
    if (
        (video_stream.get("width"), video_stream.get("height")) != (_PLAY_RES_X, _PLAY_RES_Y)
        or video_stream.get("codec_name") != "h264"
        or video_stream.get("pix_fmt") != "yuv420p"
        or abs(output_fps - source_fps) > max(0.01, source_fps * 0.001)
        or abs(rendered_duration - source_duration) > max(0.15, 2 / source_fps)
    ):
        output_video_path.unlink(missing_ok=True)
        raise CaptionError("Caption output failed size, fps, or duration validation.")
    return output_video_path
