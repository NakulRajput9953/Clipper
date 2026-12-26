"""Job-level coordination for per-clip layout, captions, and rerendering."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from google.genai import errors as genai_errors
from pydantic import ValidationError

from backend.app.config import get_settings
from backend.app.jobs import job_manager
from backend.app.llm.provider import (
    LLMAuthError,
    LLMNetworkError,
    LLMParseError,
)
from backend.app.pipeline import caption_agent, layout_vision, reframe
from backend.app.pipeline.captions import burn_subtitles, generate_ass_subtitle
from backend.app.pipeline.cut import clip_output_path, cut_clip
from backend.app.pipeline.languages import language_name, uses_hinglish_flow
from backend.app.pipeline.layouts import auto, face_focus, fit_blur, split_screen
from backend.app.pipeline.layouts.layout import LayoutOptions, LayoutResult
from backend.app.pipeline.romanize import RomanTranscript, load_or_create_roman_transcript
from backend.app.pipeline.select_moments import select_moments
from backend.app.pipeline.transcribe import (
    AudioExtractionError,
    compute_file_hash,
    extract_audio,
    transcribe_video,
)
from backend.app.schemas import (
    CaptionStyleName,
    JobStage,
    Moment,
    MomentItem,
    RerenderRequest,
    TemplateOption,
    Transcript,
    Word,
)

logger = logging.getLogger(__name__)
settings = get_settings()


def _cleanup_finished_work(work_dir: Path) -> None:
    """Remove scratch artifacts while keeping every input needed for rerender."""
    preserved_root = {
        "transcript.json",
        "transcript_roman.json",
        "moments.json",
        "glossary.json",
        "layout_vision.json",
    }
    if not work_dir.is_dir():
        return
    for path in work_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(work_dir)
        keep = relative.parent == Path(".") and path.name in preserved_root
        if relative.parts and relative.parts[0] == "render":
            keep = path.name == "layout.mp4" or path.suffix == ".json"
        if not keep:
            path.unlink(missing_ok=True)
    for directory in sorted((p for p in work_dir.rglob("*") if p.is_dir()), reverse=True):
        with contextlib.suppress(OSError):
            directory.rmdir()


def _cleanup_old_downloads() -> None:
    """Expire cached YouTube source videos after their configured retention."""
    source_cache = settings.work_path / "youtube"
    retention_days = getattr(settings, "source_retention_days", 7)
    cutoff = time.time() - retention_days * 86400
    if not source_cache.is_dir():
        return
    for path in source_cache.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
            elif path.is_dir() and path.stat().st_mtime < cutoff:
                import shutil

                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            logger.warning("Could not expire old source cache item %s", path)


pipeline_lock = asyncio.Lock()
ProgressCallback = Callable[[float, str], None]


def _valid_layout(path: Path) -> bool:
    """Return whether a cached layout is non-empty and readable by ffprobe."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        probe = reframe._probe(path)
    except (OSError, reframe.ReframeError, subprocess.SubprocessError):
        return False
    return any(stream.get("codec_type") == "video" for stream in probe.get("streams", []))


def _replace_with_retry(source: Path, destination: Path) -> None:
    """Replace a render atomically, retrying transient Windows file locks."""
    for attempt in range(5):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1 * (attempt + 1))


class ClipProcessingError(RuntimeError):
    """Stage-specific failure while rendering one clip."""

    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage


def _progress(
    job_id: str, stage: JobStage, stage_index: int, base: float, span: float
) -> ProgressCallback:
    def callback(percent: float, message: str) -> None:
        job_manager.update_stage(job_id, stage, stage_index, base + span * percent / 100, message)

    return callback


def _clip_interval(moment: Moment, source_duration: float) -> tuple[float, float]:
    start = max(0.0, moment.start - settings.clip_padding_seconds)
    end = min(source_duration, moment.end + settings.clip_padding_seconds)
    if end <= start:
        raise ValueError(f"Clip interval is invalid for '{moment.title}'.")
    return start, end


def _roman_words_for_clip(
    roman_transcript: RomanTranscript,
    clip_start: float,
    clip_duration: float,
) -> list[Word]:
    clip_end = clip_start + clip_duration
    words = []
    for segment in roman_transcript.segments:
        for word in segment.words:
            if word.end <= clip_start or word.start >= clip_end:
                continue
            start = max(0.0, word.start - clip_start)
            end = min(clip_duration, max(start, word.end - clip_start))
            if end > start:
                words.append(word.model_copy(update={"start": start, "end": end}))
    return words


def _caption_document_for_clip(
    *,
    horizontal_path: Path,
    work_dir: Path,
    clip_number: int,
    moment: Moment,
    clip_start: float,
    clip_duration: float,
    transcript: Transcript,
    roman_transcript: RomanTranscript,
    glossary: caption_agent.Glossary,
    allow_agent: bool,
    force_agent: bool = False,
) -> caption_agent.CaptionDocument:
    """Create/reuse agent captions, or persist the basic Roman Whisper fallback."""
    clip_work_dir = work_dir / "render" / f"{clip_number:02d}"
    clip_work_dir.mkdir(parents=True, exist_ok=True)
    audio_path = clip_work_dir / "caption-audio.wav"
    cache_path = clip_work_dir / "captions.json"
    started = time.perf_counter()
    whisper_words = caption_agent.whisper_words_for_window(transcript, clip_start, clip_duration)
    roman_words = _roman_words_for_clip(roman_transcript, clip_start, clip_duration)
    is_hinglish = uses_hinglish_flow(
        transcript.language, " ".join(word.text for word in whisper_words)
    )
    caption_words = roman_words if is_hinglish else whisper_words
    audio_hash: str
    try:
        extract_audio(horizontal_path, audio_path)
        audio_hash = compute_file_hash(audio_path)
    except (AudioExtractionError, OSError) as exc:
        audio_path.unlink(missing_ok=True)
        audio_hash = compute_file_hash(horizontal_path)
        logger.warning(
            "Clip %d audio could not be prepared for captions (%s); using basic captions.",
            clip_number,
            type(exc).__name__,
        )
        document = caption_agent.make_basic_caption_document(
            audio_hash=audio_hash,
            clip_duration=clip_duration,
            glossary=glossary,
            roman_words=caption_words,
            speech_words=whisper_words,
            model=settings.gemini_model,
            fallback_reason=type(exc).__name__,
            elapsed_seconds=time.perf_counter() - started,
        )
        caption_agent.save_caption_document(cache_path, document)
        return document

    try:
        if allow_agent:
            return caption_agent.generate_caption_document(
                audio_path,
                audio_hash=audio_hash,
                clip_title=moment.title,
                clip_duration=clip_duration,
                whisper_words=whisper_words,
                glossary=glossary,
                cache_path=cache_path,
                language=transcript.language,
                force=force_agent,
            )
        if not force_agent:
            cached = caption_agent.load_caption_cache(
                cache_path,
                audio_hash=audio_hash,
                model=settings.gemini_model,
                glossary_hash=caption_agent.compute_glossary_hash(glossary),
            )
            if cached is not None:
                return cached
        document = caption_agent.make_basic_caption_document(
            audio_hash=audio_hash,
            clip_duration=clip_duration,
            glossary=glossary,
            roman_words=caption_words,
            speech_words=whisper_words,
            model=settings.gemini_model,
            fallback_reason="Caption cache missing; preserved basic Whisper captions.",
            elapsed_seconds=time.perf_counter() - started,
        )
        caption_agent.save_caption_document(cache_path, document)
        return document
    except (
        LLMAuthError,
        LLMNetworkError,
        LLMParseError,
        genai_errors.APIError,
        ValidationError,
        ValueError,
        OSError,
    ) as exc:
        logger.warning(
            "Caption agent failed for clip %d (%s); using basic captions.",
            clip_number,
            type(exc).__name__,
        )
        document = caption_agent.make_basic_caption_document(
            audio_hash=audio_hash,
            clip_duration=clip_duration,
            glossary=glossary,
            roman_words=caption_words,
            speech_words=whisper_words,
            model=settings.gemini_model,
            fallback_reason=type(exc).__name__,
            elapsed_seconds=time.perf_counter() - started,
        )
        caption_agent.save_caption_document(cache_path, document)
        return document
    finally:
        audio_path.unlink(missing_ok=True)


def _layout_vision_result(
    video_path: Path,
    work_dir: Path,
    template: TemplateOption,
) -> layout_vision.LayoutVisionResult | None:
    if template not in {"auto", "split_screen"}:
        return None
    if not video_path.is_file():
        logger.warning("Layout vision skipped because the original video is unavailable.")
        return None
    outcome = layout_vision.load_or_analyze_video(
        video_path,
        work_dir / "layout_vision.json",
    )
    return outcome.result


def _clip_url(job_id: str, clip_number: int) -> str:
    return f"/api/jobs/{job_id}/clips/{clip_number}"


def _clip_row(
    job_id: str,
    index: int,
    moment: Moment,
    filename: str,
    cut_start: float,
    cut_end: float,
    template: TemplateOption,
    caption_style: CaptionStyleName,
    show_hook: bool,
) -> dict[str, object]:
    url = _clip_url(job_id, index)
    return {
        "title": moment.title,
        "hook": moment.hook,
        "reason": moment.reason,
        "scores": moment.scores.model_dump(),
        "start": moment.start,
        "end": moment.end,
        "duration": moment.duration,
        "filename": filename,
        "vertical_filename": None,
        "url": None,
        "download_url": None,
        "horizontal_url": f"{url}?variant=horizontal",
        "horizontal_download_url": f"{url}?variant=horizontal&download=1",
        "requested_template": template,
        "template": None,
        "template_reason": None,
        "layout_warning": None,
        "caption_style": caption_style,
        "show_hook": show_hook,
        "cut_start": cut_start,
        "cut_end": cut_end,
        "cut_seconds": None,
        "render_seconds": None,
        "caption_basic": False,
        "caption_coverage_percent": None,
        "caption_agent_seconds": None,
        "caption_word_count": 0,
        "caption_warning": None,
        "clip_status": "queued",
        "clip_error": None,
    }


def _clip_failed(job_id: str, clip_number: int, stage: str, exc: Exception) -> None:
    message = str(exc).strip() or type(exc).__name__
    logger.exception("Clip %d in job %s failed during %s", clip_number, job_id, stage)
    job_manager.update_clip_row(
        job_id,
        clip_number,
        {"clip_status": "failed", "clip_error": f"{stage}: {message}"},
    )


def _render_clip_pipeline(
    *,
    job_id: str,
    clip_number: int,
    horizontal_path: Path,
    final_path: Path,
    work_dir: Path,
    moment: Moment,
    caption_document: caption_agent.CaptionDocument,
    template: TemplateOption,
    caption_style: CaptionStyleName,
    show_hook: bool,
    caption_size: str = "medium",
    caption_position: str = "lower",
    vision_result: layout_vision.LayoutVisionResult | None = None,
    render_layout: bool = True,
    is_rerender: bool = False,
    manual_facecam_box: dict[str, float] | None = None,
    split_top_percent: int | None = None,
    split_bottom_mode: str = "fit",
    split_bottom_box: dict[str, float] | None = None,
    layout_progress: ProgressCallback | None = None,
    caption_progress: ProgressCallback | None = None,
) -> LayoutResult:
    work_clip_dir = work_dir / "render" / f"{clip_number:02d}"
    work_clip_dir.mkdir(parents=True, exist_ok=True)
    layout_path = work_clip_dir / "layout.mp4"
    layout_candidate = work_clip_dir / f"layout-{uuid4().hex}.mp4"
    layout_metadata_path = work_clip_dir / "layout.json"
    ass_path = work_clip_dir / "captions.ass"
    temporary_final = work_clip_dir / f"final-{uuid4().hex}.mp4"
    try:
        try:
            renderers = {
                "auto": auto,
                "face_focus": face_focus,
                "fit_blur": fit_blur,
                "split_screen": split_screen,
            }
            if not _valid_layout(layout_path):
                layout_path.unlink(missing_ok=True)
                render_layout = True
            if render_layout:
                layout_started = time.perf_counter()
                layout_options = LayoutOptions(
                    output_path=layout_candidate,
                    template=template,
                    top_percent=split_top_percent,
                    facecam_box=manual_facecam_box,
                    bottom_box=split_bottom_box,
                    bottom_mode=split_bottom_mode,
                    vision_facecam_box=(
                        layout_vision.normalized_facecam_box(vision_result)
                        if vision_result is not None
                        else None
                    ),
                    vision_reason=vision_result.reason if vision_result is not None else None,
                    vision_template=(
                        vision_result.recommended_template
                        if template == "auto" and vision_result is not None
                        else None
                    ),
                    caption_style=caption_style,
                    caption_size=caption_size,
                    caption_position=caption_position,
                )
                layout_result = renderers[template](
                    horizontal_path, layout_options, layout_progress
                )
                if not _valid_layout(layout_candidate):
                    raise reframe.ReframeError(
                        f"Generated layout '{layout_candidate.name}' is empty or unreadable."
                    )
                _replace_with_retry(layout_candidate, layout_path)
                layout_result.output_path = layout_path
                layout_metadata_candidate = work_clip_dir / f"layout-{uuid4().hex}.json"
                layout_metadata_candidate.write_text(
                    json.dumps(
                        {
                            "requested_template": template,
                            "template": layout_result.template,
                            "reason": layout_result.reason,
                            "warning": layout_result.warning,
                        }
                    ),
                    encoding="utf-8",
                )
                _replace_with_retry(layout_metadata_candidate, layout_metadata_path)
                logger.info(
                    "%s clip %d layout step finished in %.2fs",
                    "Rerender" if is_rerender else "Initial render",
                    clip_number,
                    time.perf_counter() - layout_started,
                )
            else:
                layout_metadata = json.loads(layout_metadata_path.read_text(encoding="utf-8"))
                layout_result = LayoutResult(
                    output_path=layout_path,
                    template=layout_metadata["template"],
                    reason=layout_metadata["reason"],
                    warning=layout_metadata.get("warning"),
                )
        except Exception as exc:
            raise ClipProcessingError("layout", str(exc).strip() or type(exc).__name__) from exc

        try:
            caption_started = time.perf_counter()
            probe = reframe._probe(horizontal_path)
            clip_duration = float(probe.get("format", {}).get("duration", 0))
            if clip_duration <= 0:
                raise ValueError("Horizontal clip duration is invalid.")
            generate_ass_subtitle(
                caption_document.words,
                ass_path,
                style_name=caption_style,
                clip_duration=clip_duration,
                hook_text=moment.hook,
                show_hook=show_hook,
                caption_size=caption_size,
                caption_position=caption_position,
                split_layout=layout_result.template == "split_screen",
            )
            final_path.parent.mkdir(parents=True, exist_ok=True)
            burn_subtitles(
                layout_result.output_path,
                ass_path,
                temporary_final,
                progress_callback=caption_progress,
            )
            _replace_with_retry(temporary_final, final_path)
            logger.info(
                "%s clip %d captions step finished in %.2fs",
                "Rerender" if is_rerender else "Initial render",
                clip_number,
                time.perf_counter() - caption_started,
            )
        except Exception as exc:
            raise ClipProcessingError("captions", str(exc).strip() or type(exc).__name__) from exc
        return layout_result
    finally:
        ass_path.unlink(missing_ok=True)
        layout_candidate.unlink(missing_ok=True)
        if "layout_metadata_candidate" in locals():
            layout_metadata_candidate.unlink(missing_ok=True)
        temporary_final.unlink(missing_ok=True)


async def run_job(job_id: str, video_path: Path, *, resume_from_moments: bool = False) -> None:
    """Run transcription/moments/cutting, then independently render each clip."""
    async with pipeline_lock:
        work_dir = settings.work_path / job_id
        output_dir = settings.outputs_path / job_id / "clips"
        vertical_dir = settings.outputs_path / job_id / "vertical"
        try:
            job_data = job_manager.get_data(job_id) or {}
            options = RerenderRequest.model_validate(job_data)
            template = options.template
            caption_style = options.caption_style
            show_hook = options.show_hook
            manual_facecam_box = job_data.get("manual_facecam_box")
            split_top_percent = job_data.get("split_top_percent")
            split_bottom_mode = job_data.get("split_bottom_mode", "fit")
            split_bottom_box = job_data.get("split_bottom_box")
            if resume_from_moments:
                transcript_path = work_dir / "transcript.json"
                if not transcript_path.is_file():
                    raise FileNotFoundError(
                        "Saved transcript is missing. Upload the video again to retry."
                    )
                transcript = Transcript.model_validate_json(
                    transcript_path.read_text(encoding="utf-8")
                )
            else:
                transcript = await asyncio.to_thread(
                    transcribe_video,
                    video_path,
                    job_id=job_id,
                    model_name=settings.whisper_model,
                    language=settings.whisper_language,
                    progress_callback=_progress(job_id, JobStage.TRANSCRIBING, 1, 0, 35),
                )
            job_manager.update_job_data(
                job_id,
                {
                    "speech_seconds": transcript.speech_seconds,
                    "speech_coverage": transcript.speech_coverage,
                    "detected_language": transcript.language,
                    "language_name": language_name(transcript.language),
                },
            )
            transcript_is_hinglish = uses_hinglish_flow(
                transcript.language,
                " ".join(segment.text for segment in transcript.segments),
            )
            moments = await asyncio.to_thread(
                select_moments,
                transcript,
                output_dir=work_dir,
                top_n=10,
                progress_callback=_progress(job_id, JobStage.SELECTING_MOMENTS, 2, 35, 20),
            )
            if not moments:
                raise RuntimeError(
                    "No suitable moments were found. Try a longer video with clear speech."
                )
            moments_path = work_dir / "moments.json"
            moments_path.write_text(
                json.dumps({"moments": [moment.model_dump() for moment in moments]}, indent=2),
                encoding="utf-8",
            )
            source_probe = reframe._probe(video_path)
            source_duration = float(source_probe.get("format", {}).get("duration", 0))
            if source_duration <= 0:
                raise RuntimeError("Uploaded video has an invalid duration.")
            output_dir.mkdir(parents=True, exist_ok=True)
            vertical_dir.mkdir(parents=True, exist_ok=True)

            total = len(moments)
            clip_intervals: list[tuple[int, Moment, Path, float]] = []
            clip_rows: list[dict[str, object]] = []
            for index, moment in enumerate(moments, 1):
                cut_start, cut_end = _clip_interval(moment, source_duration)
                path = clip_output_path(output_dir, index, moment)
                clip_rows.append(
                    _clip_row(
                        job_id,
                        index,
                        moment,
                        path.name,
                        cut_start,
                        cut_end,
                        template,
                        caption_style,
                        show_hook,
                    )
                )
                clip_intervals.append((index, moment, path, cut_start))
            job_manager.set_clip_results(job_id, clip_rows)

            cut_clips: list[tuple[int, Moment, Path, float]] = []
            for index, moment, path, cut_start in clip_intervals:
                cut_base = 55 + 15 * (index - 1) / total
                job_manager.update_stage(
                    job_id, JobStage.CUTTING, 3, cut_base, f"Cutting clip {index}/{total}"
                )
                cut_started = time.perf_counter()
                try:
                    await asyncio.to_thread(cut_clip, video_path, moment, path)
                except Exception as exc:
                    path.unlink(missing_ok=True)
                    job_manager.update_clip_row(
                        job_id, index, {"cut_seconds": round(time.perf_counter() - cut_started, 2)}
                    )
                    _clip_failed(job_id, index, "Cutting clip", exc)
                    job_manager.update_stage(
                        job_id,
                        JobStage.CUTTING,
                        3,
                        cut_base + 15 / total,
                        f"Clip {index}/{total} could not be cut; continuing",
                    )
                    continue
                cut_seconds = round(time.perf_counter() - cut_started, 2)
                cut_clips.append((index, moment, path, cut_start))
                job_manager.update_clip_row(
                    job_id,
                    index,
                    {
                        "clip_status": "making_layout",
                        "caption_language": (
                            None if transcript_is_hinglish else language_name(transcript.language)
                        ),
                        "clip_error": None,
                        "cut_seconds": cut_seconds,
                    },
                )
                job_manager.update_stage(
                    job_id, JobStage.CUTTING, 3, cut_base + 15 / total, f"Cut clip {index}/{total}"
                )

            def roman_progress(message: str) -> None:
                job_manager.update_stage(
                    job_id,
                    JobStage.BURNING_CAPTIONS,
                    5,
                    70.0,
                    f"Adding captions: {message}",
                )

            roman_transcript = await asyncio.to_thread(
                load_or_create_roman_transcript,
                work_dir / "transcript.json",
                progress_callback=roman_progress,
            )
            transcript_path = work_dir / "transcript.json"
            try:
                glossary = await asyncio.to_thread(
                    caption_agent.load_or_create_glossary,
                    transcript_path,
                )
            except (
                LLMAuthError,
                LLMNetworkError,
                LLMParseError,
                genai_errors.APIError,
                ValidationError,
                ValueError,
                OSError,
            ) as exc:
                logger.warning(
                    "Glossary agent failed for job %s (%s); continuing without terms.",
                    job_id,
                    type(exc).__name__,
                )
                glossary = await asyncio.to_thread(
                    caption_agent.save_glossary_fallback,
                    transcript_path,
                )
            vision_result = await asyncio.to_thread(
                _layout_vision_result,
                video_path,
                work_dir,
                template,
            )
            legacy: list[MomentItem] = []
            for index, moment, path, cut_start in cut_clips:
                caption_base = 70 + 30 * (index - 1) / total
                job_manager.update_stage(
                    job_id,
                    JobStage.BURNING_CAPTIONS,
                    5,
                    caption_base,
                    f"Preparing captions for clip {index}/{total}",
                )
                horizontal_probe = reframe._probe(path)
                clip_duration = float(horizontal_probe.get("format", {}).get("duration", 0))
                if clip_duration <= 0:
                    _clip_failed(
                        job_id,
                        index,
                        "Caption text",
                        ValueError("Horizontal clip duration is invalid."),
                    )
                    continue
                try:
                    caption_document = await asyncio.to_thread(
                        _caption_document_for_clip,
                        horizontal_path=path,
                        work_dir=work_dir,
                        clip_number=index,
                        moment=moment,
                        clip_start=cut_start,
                        clip_duration=clip_duration,
                        transcript=transcript,
                        roman_transcript=roman_transcript,
                        glossary=glossary,
                        allow_agent=True,
                    )
                except Exception as exc:
                    _clip_failed(job_id, index, "Caption text", exc)
                    continue
                job_manager.update_clip_row(
                    job_id,
                    index,
                    {
                        "caption_basic": caption_document.basic,
                        "caption_coverage_percent": caption_document.coverage_percent,
                        "caption_agent_seconds": round(caption_document.elapsed_seconds, 2),
                        "caption_word_count": len(caption_document.words),
                        "caption_warning": (
                            f"Captions cover {caption_document.coverage_percent}% "
                            "of detected speech."
                            if caption_document.coverage_percent < 70
                            else None
                        ),
                        "clip_status": "making_layout",
                    },
                )

                def layout_progress(
                    percent: float, message: str, *, clip_index: int = index
                ) -> None:
                    base = 70 + 30 * (clip_index - 1) / total
                    job_manager.update_stage(
                        job_id,
                        JobStage.REFRAMING,
                        4,
                        base + 15 / total * percent / 100,
                        f"Making layout for clip {clip_index}/{total}: {message}",
                    )

                def caption_progress(
                    percent: float, message: str, *, clip_index: int = index
                ) -> None:
                    base = 70 + 30 * (clip_index - 1) / total + 15 / total
                    job_manager.update_stage(
                        job_id,
                        JobStage.BURNING_CAPTIONS,
                        5,
                        base + 15 / total * percent / 100,
                        f"Adding captions for clip {clip_index}/{total}: {message}",
                    )

                render_started = time.perf_counter()
                try:
                    result = await asyncio.to_thread(
                        _render_clip_pipeline,
                        job_id=job_id,
                        clip_number=index,
                        horizontal_path=path,
                        final_path=vertical_dir / path.name,
                        work_dir=work_dir,
                        moment=moment,
                        caption_document=caption_document,
                        template=template,
                        caption_style=caption_style,
                        show_hook=show_hook,
                        vision_result=vision_result,
                        manual_facecam_box=manual_facecam_box,
                        split_top_percent=split_top_percent,
                        split_bottom_mode=split_bottom_mode,
                        split_bottom_box=split_bottom_box,
                        layout_progress=layout_progress,
                        caption_progress=caption_progress,
                    )
                except ClipProcessingError as exc:
                    job_manager.update_clip_row(
                        job_id,
                        index,
                        {"render_seconds": round(time.perf_counter() - render_started, 2)},
                    )
                    _clip_failed(job_id, index, exc.stage, exc)
                    continue
                except Exception as exc:
                    job_manager.update_clip_row(
                        job_id,
                        index,
                        {"render_seconds": round(time.perf_counter() - render_started, 2)},
                    )
                    _clip_failed(job_id, index, "Rendering clip", exc)
                    continue
                render_seconds = round(time.perf_counter() - render_started, 2)
                job_manager.update_clip_row(
                    job_id,
                    index,
                    {
                        "vertical_filename": path.name,
                        "template": result.template,
                        "template_reason": result.reason,
                        "layout_warning": result.warning,
                        "caption_style": caption_style,
                        "caption_language": (
                            None if transcript_is_hinglish else language_name(transcript.language)
                        ),
                        "show_hook": show_hook,
                        "clip_status": "completed",
                        "clip_error": None,
                        "render_seconds": render_seconds,
                        "url": f"{_clip_url(job_id, index)}?variant=vertical",
                        "download_url": f"{_clip_url(job_id, index)}?variant=vertical&download=1",
                    },
                )
                logger.info(
                    "Clip %d in job %s finished layout and captions in %.2f seconds",
                    index,
                    job_id,
                    render_seconds,
                )
                legacy.append(
                    MomentItem(
                        id=index,
                        title=moment.title,
                        start_time=moment.start,
                        end_time=moment.end,
                        virality_score=round(moment.overall_score * 10),
                        reason=moment.reason,
                    )
                )

            finished_data = job_manager.get_data(job_id) or {}
            finished_clips = finished_data.get("clips", [])
            succeeded = sum(
                row.get("clip_status") == "completed"
                for row in finished_clips
                if isinstance(row, dict)
            )
            failed = total - succeeded
            action = (
                f"Finished {succeeded}/{total} clips; {failed} clip(s) failed"
                if failed
                else f"All {succeeded} captioned clips generated successfully"
            )
            job_manager.complete_job(job_id, legacy, action=action)
            _cleanup_finished_work(work_dir)
            _cleanup_old_downloads()
        except Exception as exc:
            snapshot = job_manager.get_snapshot(job_id)
            if (
                snapshot is not None
                and snapshot[0].status == JobStage.SELECTING_MOMENTS
                and isinstance(exc, LLMNetworkError)
            ):
                error_message = (
                    "Gemini is temporarily unavailable after all configured retries. "
                    "Your transcript is saved; retry from this step."
                )
            else:
                error_message = str(exc).strip() or "Processing failed"
            job_manager.set_error(job_id, error_message)
            _cleanup_finished_work(work_dir)
            _cleanup_old_downloads()


async def rerender_clip(
    job_id: str,
    clip_number: int,
    options: RerenderRequest,
    *,
    regenerate_caption_text: bool = False,
) -> None:
    """Rerender one horizontal clip using saved transcript, moments, and clip files."""
    try:
        work_dir = settings.work_path / job_id
        snapshot = job_manager.get_snapshot(job_id)
        if snapshot is None or clip_number < 1:
            return
        _, data = snapshot
        clips = data.get("clips", [])
        row = clips[clip_number - 1] if clip_number <= len(clips) else {}
        horizontal_name = row.get("filename") if isinstance(row, dict) else None
        horizontal_path = settings.outputs_path / job_id / "clips" / str(horizontal_name or "")
        transcript_path = work_dir / "transcript.json"
        moments_path = work_dir / "moments.json"
        render_started: float | None = None
        try:
            if not horizontal_path.is_file():
                raise FileNotFoundError("The saved horizontal clip is missing.")
            if not transcript_path.is_file() or not moments_path.is_file():
                raise FileNotFoundError("The saved transcript or moments are missing.")
            payload = json.loads(moments_path.read_text(encoding="utf-8"))
            moment_values = (
                payload.get("moments", payload) if isinstance(payload, dict) else payload
            )
            moment = Moment.model_validate(moment_values[clip_number - 1])
            roman_transcript = await asyncio.to_thread(
                load_or_create_roman_transcript, transcript_path
            )
            transcript = Transcript.model_validate_json(transcript_path.read_text(encoding="utf-8"))
            transcript_is_hinglish = uses_hinglish_flow(
                transcript.language,
                " ".join(segment.text for segment in transcript.segments),
            )
            clip_start = float(
                row.get(
                    "cut_start",
                    max(0.0, moment.start - settings.clip_padding_seconds),
                )
            )
            horizontal_probe = reframe._probe(horizontal_path)
            clip_duration = float(horizontal_probe.get("format", {}).get("duration", 0))
            if clip_duration <= 0:
                raise ValueError("Horizontal clip duration is invalid.")
            glossary = await asyncio.to_thread(caption_agent.load_cached_glossary, transcript_path)
            caption_document = await asyncio.to_thread(
                _caption_document_for_clip,
                horizontal_path=horizontal_path,
                work_dir=work_dir,
                clip_number=clip_number,
                moment=moment,
                clip_start=clip_start,
                clip_duration=clip_duration,
                transcript=transcript,
                roman_transcript=roman_transcript,
                glossary=glossary or caption_agent.Glossary(),
                allow_agent=regenerate_caption_text,
                force_agent=regenerate_caption_text,
            )
            job_manager.update_clip_row(
                job_id,
                clip_number,
                {
                    "caption_basic": caption_document.basic,
                    "caption_coverage_percent": caption_document.coverage_percent,
                    "caption_agent_seconds": round(caption_document.elapsed_seconds, 2),
                    "caption_word_count": len(caption_document.words),
                    "caption_warning": (
                        f"Captions cover {caption_document.coverage_percent}% of detected speech."
                        if caption_document.coverage_percent < 70
                        else None
                    ),
                },
            )
            vertical_path = settings.outputs_path / job_id / "vertical" / horizontal_path.name
            layout_path = work_dir / "render" / f"{clip_number:02d}" / "layout.mp4"
            layout_metadata_path = layout_path.with_name("layout.json")
            cached_template_option: str | None = None
            if layout_metadata_path.is_file():
                try:
                    layout_metadata = json.loads(layout_metadata_path.read_text(encoding="utf-8"))
                    cached_template_option = layout_metadata.get("requested_template")
                except (OSError, ValueError, AttributeError):
                    cached_template_option = None
            render_layout = (
                options.template != row.get("requested_template", "auto")
                or not layout_path.is_file()
                or cached_template_option != options.template
            )
            input_video = Path(str(data.get("input_path", "")))
            vision_result = (
                await asyncio.to_thread(
                    _layout_vision_result,
                    input_video,
                    work_dir,
                    options.template,
                )
                if render_layout
                else None
            )
            manual_facecam_box = data.get("manual_facecam_box")

            job_manager.update_clip_row(
                job_id,
                clip_number,
                {"rerender_status": "rendering", "rerender_message": "Starting render"},
            )

            def layout_progress(percent: float, message: str) -> None:
                job_manager.update_clip_row(
                    job_id,
                    clip_number,
                    {
                        "rerender_percent": percent * (0.5 if render_layout else 0.0),
                        "rerender_message": f"Making layout: {message}",
                    },
                )

            def caption_progress(percent: float, message: str) -> None:
                job_manager.update_clip_row(
                    job_id,
                    clip_number,
                    {
                        "rerender_percent": (50 + percent * 0.5) if render_layout else percent,
                        "rerender_message": f"Adding captions: {message}",
                    },
                )

            render_started = time.perf_counter()
            result = await asyncio.to_thread(
                _render_clip_pipeline,
                job_id=job_id,
                clip_number=clip_number,
                horizontal_path=horizontal_path,
                final_path=vertical_path,
                work_dir=work_dir,
                moment=moment,
                caption_document=caption_document,
                template=options.template,
                caption_style=options.caption_style,
                show_hook=options.show_hook,
                caption_size=options.caption_size,
                caption_position=options.caption_position,
                vision_result=vision_result,
                manual_facecam_box=manual_facecam_box,
                split_top_percent=options.split_top_percent,
                split_bottom_mode=options.split_bottom_mode,
                split_bottom_box=options.split_bottom_box,
                render_layout=render_layout,
                is_rerender=True,
                layout_progress=layout_progress,
                caption_progress=caption_progress,
            )
            render_seconds = round(time.perf_counter() - render_started, 2)
            job_manager.update_clip_row(
                job_id,
                clip_number,
                {
                    "requested_template": options.template,
                    "template": result.template,
                    "template_reason": result.reason,
                    "layout_warning": result.warning,
                    "caption_style": options.caption_style,
                    "show_hook": options.show_hook,
                    "caption_size": options.caption_size,
                    "caption_position": options.caption_position,
                    "caption_language": (
                        None if transcript_is_hinglish else language_name(transcript.language)
                    ),
                    "split_top_percent": options.split_top_percent,
                    "split_bottom_mode": options.split_bottom_mode,
                    "split_bottom_box": options.split_bottom_box,
                    "vertical_filename": vertical_path.name,
                    "clip_status": "completed",
                    "clip_error": None,
                    "render_seconds": render_seconds,
                    "rerender_status": "completed",
                    "rerender_percent": 100.0,
                    "rerender_message": "Re-render complete",
                    "rerender_error": None,
                    "url": f"{_clip_url(job_id, clip_number)}?variant=vertical",
                    "download_url": (
                        f"{_clip_url(job_id, clip_number)}?variant=vertical&download=1"
                    ),
                },
            )
        except Exception as exc:
            message = str(exc).strip() or type(exc).__name__
            logger.exception("Rerender failed for clip %d in job %s", clip_number, job_id)
            updates: dict[str, object] = {
                "rerender_status": "failed",
                "rerender_message": "Re-render failed",
                "rerender_error": message,
            }
            if render_started is not None:
                updates["render_seconds"] = round(time.perf_counter() - render_started, 2)
            job_manager.update_clip_row(job_id, clip_number, updates)
    except Exception:
        logger.exception("Could not start rerender for clip %d in job %s", clip_number, job_id)
