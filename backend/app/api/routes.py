"""Health and local upload-to-clips API for the minimal browser slice."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import ValidationError
from starlette.background import BackgroundTask

from backend.app.config import get_settings
from backend.app.jobs import job_manager
from backend.app.pipeline import caption_agent
from backend.app.pipeline.job_runner import rerender_clip as _rerender_clip
from backend.app.pipeline.job_runner import run_job as _run_job
from backend.app.pipeline.layouts.split_spec import split_layout_spec
from backend.app.schemas import (
    CaptionApplyRequest,
    CaptionApplyResponse,
    CaptionStyleName,
    FacecamBox,
    HealthResponse,
    JobStage,
    JobStatus,
    LoginRequest,
    RerenderRequest,
    SplitAreasRequest,
    TemplateOption,
)
from backend.app.sources.upload import UploadVideoSource
from backend.app.sources.youtube import (
    SourceError,
    YoutubePreview,
    YoutubePreviewRequest,
    YoutubeSourceStatus,
    YouTubeVideoSource,
    get_runtime_status,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_source_cancellations: dict[str, threading.Event] = {}
_source_cancellations_lock = threading.Lock()
_split_area_waiters: dict[str, asyncio.Event] = {}
settings = get_settings()
_login_attempts: dict[str, tuple[int, float]] = {}
_login_attempts_lock = threading.Lock()
_session_cookie = "clipper_session"
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


@router.get("/health", response_model=HealthResponse, tags=["Health"])
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok", app=settings.app_name, version=settings.app_version)


def _session_signature(timestamp: str) -> str:
    return hmac.new(
        settings.app_password.encode("utf-8"),
        f"{settings.app_name}:{timestamp}".encode(),
        hashlib.sha256,
    ).hexdigest()


def has_valid_session(cookie: str | None) -> bool:
    if not settings.app_password or not cookie:
        return not settings.app_password
    try:
        timestamp, signature = cookie.split(".", 1)
        issued = int(timestamp)
    except (ValueError, TypeError):
        return False
    if issued > int(time.time()) or int(time.time()) - issued > 8 * 60 * 60:
        return False
    return hmac.compare_digest(signature, _session_signature(timestamp))


@router.post("/auth/login", tags=["Auth"])
async def login(request: LoginRequest, response: Response, http_request: Request) -> dict[str, str]:
    if not settings.app_password:
        return {"status": "not_required"}
    client_host = http_request.client.host if http_request.client else "unknown"
    now = time.monotonic()
    with _login_attempts_lock:
        count, window_start = _login_attempts.get(client_host, (0, now))
        if now - window_start >= 900:
            count, window_start = 0, now
        if count >= 8:
            raise HTTPException(429, "Too many attempts. Wait 15 minutes and try again.")
        _login_attempts[client_host] = (count + 1, window_start)
    if not hmac.compare_digest(request.password, settings.app_password):
        raise HTTPException(401, "Password did not match.")
    with _login_attempts_lock:
        _login_attempts.pop(client_host, None)
    timestamp = str(int(time.time()))
    response.set_cookie(
        _session_cookie,
        f"{timestamp}.{_session_signature(timestamp)}",
        httponly=True,
        secure=False,
        samesite="strict",
        max_age=8 * 60 * 60,
        path="/",
    )
    return {"status": "ok"}


@router.post("/auth/logout", tags=["Auth"])
async def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(_session_cookie, path="/", httponly=True, samesite="strict")
    return {"status": "ok"}


@router.get("/status", tags=["System"])
async def system_status() -> dict[str, object]:
    """Return local tool readiness without exposing any secret values."""

    def version(command: str) -> str | None:
        executable = shutil.which(command)
        if executable is None:
            return None
        try:
            result = subprocess.run(
                [executable, "-version" if command in {"ffmpeg", "ffprobe"} else "--version"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            first_line = (result.stdout or result.stderr).splitlines()
            return first_line[0][:160] if result.returncode == 0 and first_line else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(settings.storage_dir)
    runtime = get_runtime_status()
    try:
        import yt_dlp

        yt_version: str | None = yt_dlp.version.__version__
    except ImportError:
        yt_version = None
    free_gb = round(disk.free / 1024**3, 2)
    return {
        "backend": "ok",
        "ffmpeg_version": version("ffmpeg"),
        "deno_version": runtime.deno_version,
        "yt_dlp_version": yt_version,
        "gemini_key_present": bool(settings.gemini_api_key.strip()),
        "free_disk_gb": free_gb,
        "low_disk": free_gb < settings.low_disk_space_gb,
        "low_disk_threshold_gb": settings.low_disk_space_gb,
    }


@router.get("/jobs/history", tags=["Jobs"])
async def list_job_history() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for job, data in job_manager.list_jobs():
        rows.append(
            {
                "job_id": job.job_id,
                "title": job.source_title or str(data.get("filename", "Video")),
                "date": job.created_at,
                "clip_count": len(data.get("clips", [])),
                "status": job.status.value,
            }
        )
    return rows


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Jobs"])
async def delete_job(job_id: str) -> Response:
    try:
        normalized_id = str(UUID(job_id))
    except ValueError as exc:
        raise HTTPException(404, "Job not found.") from exc
    current_job = job_manager.get_job(normalized_id)
    if current_job is None:
        raise HTTPException(404, "Job not found.")
    if current_job.status.value not in {"completed", "failed"}:
        raise HTTPException(409, "Wait for this job to finish before deleting it.")
    data = job_manager.delete_job(normalized_id)
    if data is None:
        raise HTTPException(404, "Job not found.")
    folders = (
        settings.outputs_path / normalized_id,
        settings.work_path / normalized_id,
        settings.uploads_path / normalized_id,
    )
    for folder in folders:
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    source = Path(str(data.get("input_path", "")))
    try:
        source_root = settings.uploads_path.resolve()
        if source.is_file() and source.resolve().is_relative_to(source_root):
            shutil.rmtree(source.resolve().parent, ignore_errors=True)
        elif source.is_file() and source.resolve().is_relative_to(
            settings.work_path.resolve() / "youtube"
        ):
            still_referenced = any(
                Path(str(other_data.get("input_path", ""))).resolve() == source.resolve()
                for _, other_data in job_manager.list_jobs()
            )
            if not still_referenced:
                source.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove uploaded source for deleted job %s", normalized_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _public_clip_url(job_id: str, index: int) -> str:
    return f"/api/jobs/{job_id}/clips/{index}"


@router.post("/sources/youtube/preview", response_model=YoutubePreview, tags=["Sources"])
async def preview_youtube_source(request: YoutubePreviewRequest) -> YoutubePreview:
    try:
        source = YouTubeVideoSource(request.url)
        return await asyncio.to_thread(source.preview)
    except SourceError as exc:
        logger.warning("YouTube preflight failed: %s", exc.details)
        raise HTTPException(422, {"message": exc.message, "details": exc.details}) from exc


@router.get("/sources/youtube/status", response_model=YoutubeSourceStatus, tags=["Sources"])
async def youtube_source_status() -> YoutubeSourceStatus:
    import yt_dlp

    runtime = get_runtime_status()
    return YoutubeSourceStatus(
        yt_dlp_version=yt_dlp.version.__version__,
        deno_version=runtime.deno_version,
        deno_ready=runtime.ready,
        deno_path=runtime.deno_path,
        checked_paths=list(runtime.checked_paths),
    )


async def _run_youtube_job(job_id: str, url: str) -> None:
    cancellation = threading.Event()
    with _source_cancellations_lock:
        _source_cancellations[job_id] = cancellation

    def report(percent: float, action: str, speed: float | None, eta: float | None) -> None:
        job_manager.update_download_progress(job_id, percent, action, speed, eta)

    try:
        job_manager.update_download_progress(job_id, 0, "Checking YouTube link", None, None)
        source = YouTubeVideoSource(
            url,
            work_dir=settings.work_path / "youtube",
            progress=report,
            cancel_event=cancellation,
        )
        result = await asyncio.to_thread(source.prepare)
        with _source_cancellations_lock:
            _source_cancellations.pop(job_id, None)
        job_manager.update_job_data(
            job_id,
            {
                "input_path": str(result.path),
                "filename": result.path.name,
                "source_title": result.metadata.title,
                "source_channel": result.metadata.channel,
                "source_thumbnail": result.metadata.thumbnail,
                "source_video_id": result.metadata.video_id,
                "source_duration_seconds": result.metadata.duration_seconds,
            },
        )
        job_manager.update_source_title(job_id, result.metadata.title)
        snapshot = job_manager.get_snapshot(job_id)
        if snapshot and snapshot[1].get("template") == "split_screen":
            waiter = asyncio.Event()
            _split_area_waiters[job_id] = waiter
            job_manager.update_stage(
                job_id,
                JobStage.AWAITING_SPLIT_AREAS,
                1,
                25,
                "Set split areas or skip to let AI choose",
            )
            await waiter.wait()
            _split_area_waiters.pop(job_id, None)
        await _run_job(job_id, result.path)
    except SourceError as exc:
        logger.error("YouTube job %s failed: %s", job_id, exc.details or exc.message)
        job_manager.update_job_data(job_id, {"source_error_details": exc.details})
        job_manager.set_error(job_id, exc.message)
    except Exception:
        logger.exception("YouTube job %s failed during source preparation", job_id)
        job_manager.set_error(job_id, "YouTube download failed. Open Details for the server log.")
    finally:
        with _source_cancellations_lock:
            _source_cancellations.pop(job_id, None)


@router.post("/jobs/{job_id}/cancel-download", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
async def cancel_download(job_id: str) -> dict[str, str]:
    if job_manager.get_job(job_id) is None:
        raise HTTPException(404, "Job not found.")
    with _source_cancellations_lock:
        cancellation = _source_cancellations.get(job_id)
    if cancellation is None:
        raise HTTPException(409, "This job is not downloading.")
    cancellation.set()
    return {"message": "Download cancellation requested."}


@router.post("/jobs/{job_id}/retry-download", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
async def retry_download(job_id: str) -> dict[str, str]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    job = job_manager.retry_download(job_id)
    if job is None:
        raise HTTPException(409, "This job has no failed YouTube download to retry.")
    asyncio.create_task(_run_youtube_job(job_id, str(snapshot[1].get("source_url", ""))))
    return {"job_id": job_id}


@router.post("/jobs/{job_id}/retry-cached", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
async def retry_cached_source(job_id: str) -> dict[str, str]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    if job_manager.retry_cached_source(job_id) is None:
        raise HTTPException(409, "This job has no saved YouTube input to resume.")
    video_path = Path(str(snapshot[1].get("input_path", "")))
    asyncio.create_task(_run_job(job_id, video_path))
    return {"job_id": job_id}


@router.post("/jobs/{job_id}/split-areas", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
async def set_split_areas(job_id: str, request: SplitAreasRequest) -> dict[str, str]:
    if job_manager.get_job(job_id) is None:
        raise HTTPException(404, "Job not found.")
    waiter = _split_area_waiters.get(job_id)
    if waiter is None:
        raise HTTPException(409, "This job is not waiting for split areas.")
    job_manager.update_job_data(
        job_id,
        {
            "manual_facecam_box": (
                request.manual_facecam_box.model_dump() if request.manual_facecam_box else None
            ),
            "split_bottom_box": (
                request.split_bottom_box.model_dump() if request.split_bottom_box else None
            ),
            "split_areas_skipped": request.skip_ai,
        },
    )
    waiter.set()
    return {
        "message": "Split areas saved." if not request.skip_ai else "AI will choose split areas."
    }


def _read_video_frame(video_path: Path, timestamp: float) -> bytes:
    """Decode one source frame with OpenCV for the split-area editor."""
    import cv2

    capture = cv2.VideoCapture(str(video_path))
    try:
        if not capture.isOpened():
            raise HTTPException(422, "Could not open the source video frame.")
        capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
        success, frame = capture.read()
        if not success or frame is None:
            raise HTTPException(422, "Could not read a frame at this time.")
        encoded, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 86])
        if not encoded:
            raise HTTPException(500, "Could not encode the source frame.")
        return image.tobytes()
    finally:
        capture.release()


@router.get("/jobs/{job_id}/frame", tags=["Jobs"])
async def get_job_frame(job_id: str, t: float = Query(default=0, ge=0)) -> Response:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    video_path = Path(str(snapshot[1].get("input_path", "")))
    if not video_path.is_file():
        raise HTTPException(409, "The source video is not ready yet.")
    image = await asyncio.to_thread(_read_video_frame, video_path, t)
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
async def create_job(
    file: Annotated[UploadFile | None, File()] = None,
    url: Annotated[str | None, Form()] = None,
    template: Annotated[TemplateOption, Form()] = "auto",
    caption_style: Annotated[CaptionStyleName, Form()] = "bold_pop",
    show_hook: Annotated[bool, Form()] = False,
    manual_facecam_box: Annotated[str | None, Form()] = None,
    split_top_percent: Annotated[int | None, Form()] = None,
    split_bottom_mode: Annotated[Literal["fit", "fill"] | None, Form()] = None,
    split_bottom_box: Annotated[str | None, Form()] = None,
) -> dict[str, str]:
    if (file is None) == (not (url or "").strip()):
        raise HTTPException(422, "Provide exactly one video file or YouTube URL.")
    if url:
        try:
            source = YouTubeVideoSource(url)
        except SourceError as exc:
            raise HTTPException(422, exc.message) from exc
        facecam_box = None
        bottom_box = None
        try:
            if manual_facecam_box:
                facecam_box = FacecamBox.model_validate_json(manual_facecam_box).model_dump()
            if split_bottom_box:
                bottom_box = FacecamBox.model_validate_json(split_bottom_box).model_dump()
        except ValidationError as exc:
            raise HTTPException(
                422, "Split boxes must contain normalized x, y, w, h values."
            ) from exc
        job = job_manager.create_job(
            filename=f"{source.video_id}.mp4",
            input_path="",
            template=template,
            caption_style=caption_style,
            show_hook=show_hook,
            source_type="youtube",
            source_url=source.url,
            manual_facecam_box=facecam_box,
            split_top_percent=split_top_percent,
            split_bottom_mode=(split_bottom_mode or ("fill" if bottom_box else "fit")),
            split_bottom_box=bottom_box,
        )
        asyncio.create_task(_run_youtube_job(job.job_id, source.url))
        return {"job_id": job.job_id}

    assert file is not None
    filename = Path(file.filename or "upload").name
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(415, "Unsupported video type. Upload MP4, MOV, MKV, WEBM, or M4V.")
    content_type = (file.content_type or "").lower()
    if not (
        content_type.startswith("video/")
        or content_type in {"application/octet-stream", "binary/octet-stream"}
    ):
        raise HTTPException(415, "The uploaded file type is not a supported video.")
    job_id = str(uuid4())
    upload_dir = settings.uploads_path / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    video_path = upload_dir / f"input{extension}"
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    size = 0
    try:
        with video_path.open("wb") as destination:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        413, f"Video exceeds the {settings.max_upload_size_mb} MB upload limit."
                    )
                destination.write(chunk)
    except Exception:
        video_path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    if size == 0:
        video_path.unlink(missing_ok=True)
        raise HTTPException(400, "Uploaded video is empty.")
    local_source = UploadVideoSource(video_path, filename).prepare()
    facecam_box = None
    if manual_facecam_box:
        try:
            parsed_box = json.loads(manual_facecam_box)
            facecam_box = FacecamBox.model_validate(parsed_box).model_dump()
        except (json.JSONDecodeError, ValidationError) as exc:
            video_path.unlink(missing_ok=True)
            raise HTTPException(
                422, "Manual facecam box must contain normalized x, y, w, h values."
            ) from exc
    bottom_box = None
    if split_bottom_box:
        try:
            parsed = json.loads(split_bottom_box)
            bottom_box = FacecamBox.model_validate(parsed).model_dump()
        except (json.JSONDecodeError, ValidationError) as exc:
            video_path.unlink(missing_ok=True)
            raise HTTPException(
                422, "Bottom box must contain normalized x, y, w, h values."
            ) from exc
    job = job_manager.create_job(
        filename=filename,
        input_path=str(local_source.path),
        template=template,
        caption_style=caption_style,
        show_hook=show_hook,
        manual_facecam_box=facecam_box,
        split_top_percent=split_top_percent,
        split_bottom_mode=(
            split_bottom_mode
            if split_bottom_mode is not None
            else ("fill" if bottom_box is not None else "fit")
        ),
        split_bottom_box=bottom_box,
        source_type="upload",
        source_title=local_source.metadata.title,
    )
    asyncio.create_task(_run_job(job.job_id, local_source.path))
    return {"job_id": job.job_id}


@router.get("/jobs/{job_id}", tags=["Jobs"])
async def get_job(job_id: str) -> dict[str, object]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    job, data = snapshot
    clips: list[dict[str, object]] = []
    for index, row in enumerate(data.get("clips", []), 1):
        clip = dict(row)
        horizontal_file = clip.get("filename")
        vertical_file = clip.get("vertical_filename")
        horizontal_exists = bool(
            horizontal_file
            and (settings.outputs_path / job_id / "clips" / str(horizontal_file)).is_file()
        )
        vertical_exists = bool(
            vertical_file
            and (settings.outputs_path / job_id / "vertical" / str(vertical_file)).is_file()
        )
        horizontal_url = (
            f"{_public_clip_url(job_id, index)}?variant=horizontal" if horizontal_exists else None
        )
        vertical_url = (
            f"{_public_clip_url(job_id, index)}?variant=vertical" if vertical_exists else None
        )
        clip.update(
            {
                "url": vertical_url,
                "download_url": f"{vertical_url}&download=1" if vertical_url else None,
                "horizontal_url": horizontal_url,
                "horizontal_download_url": (
                    f"{horizontal_url}&download=1" if horizontal_url else None
                ),
                "vertical_filename": str(vertical_file) if vertical_exists else None,
                "filename": str(horizontal_file) if horizontal_exists else None,
                "split_top_percent": clip.get(
                    "split_top_percent",
                    data.get("split_top_percent"),
                ),
                "split_bottom_mode": clip.get(
                    "split_bottom_mode",
                    data.get("split_bottom_mode", "fit"),
                ),
                "split_bottom_box": clip.get(
                    "split_bottom_box",
                    data.get("split_bottom_box"),
                ),
            }
        )
        clips.append(clip)
    return {
        "job_id": job.job_id,
        "filename": data.get("filename", ""),
        "source_type": data.get("source_type", "upload"),
        "source_title": data.get("source_title", ""),
        "source_thumbnail": data.get("source_thumbnail"),
        "source_url": data.get("source_url", ""),
        "download_speed": job.download_speed,
        "download_eta": job.download_eta,
        "download_percent": job.download_percent,
        "split_top_percent": data.get("split_top_percent"),
        "split_bottom_mode": data.get("split_bottom_mode", "fit"),
        "split_bottom_box": data.get("split_bottom_box"),
        "status": job.status.value,
        "stage": data.get("failed_stage", job.status.value),
        "percent": job.progress_percent,
        "message": job.current_action,
        "error": job.error,
        "error_details": data.get("source_error_details"),
        "speech_seconds": data.get("speech_seconds"),
        "speech_coverage": data.get("speech_coverage"),
        "detected_language": data.get("detected_language"),
        "language_name": data.get("language_name"),
        "manual_facecam_box": data.get("manual_facecam_box"),
        "clips": clips,
    }


@router.get("/jobs/{job_id}/status", response_model=JobStatus, tags=["Jobs"])
async def get_job_status(job_id: str) -> JobStatus:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    return job


@router.post(
    "/jobs/{job_id}/retry-from-moments",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Jobs"],
)
async def retry_job_from_moments(job_id: str) -> dict[str, str]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    job, data = snapshot
    if job.status != JobStage.FAILED or data.get("failed_stage") != JobStage.SELECTING_MOMENTS:
        raise HTTPException(409, "This job is not failed at Picking moments.")

    video_path = Path(str(data.get("input_path", "")))
    transcript_path = settings.work_path / job_id / "transcript.json"
    if not video_path.is_file() or not transcript_path.is_file():
        raise HTTPException(
            409,
            "The original video or saved transcript is missing. Upload the video again to retry.",
        )
    if job_manager.retry_from_moments(job_id) is None:
        raise HTTPException(409, "This job is already being retried.")

    asyncio.create_task(_run_job(job_id, video_path, resume_from_moments=True))
    return {"job_id": job_id}


@router.get(
    "/jobs/{job_id}/clips/{clip_number}/captions",
    tags=["Jobs"],
)
async def get_clip_captions(job_id: str, clip_number: int) -> dict[str, object]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    cache_path = settings.work_path / job_id / "render" / f"{clip_number:02d}" / "captions.json"
    if not cache_path.is_file():
        raise HTTPException(404, "Saved captions not found.")
    try:
        document = caption_agent.CaptionDocument.model_validate_json(
            cache_path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError, ValueError) as exc:
        raise HTTPException(404, "Saved captions are invalid.") from exc
    clip = clips[clip_number - 1]
    return {
        "lines": [
            {
                **line.model_dump(mode="json"),
                "original_start": line.start,
                "original_end": line.end,
            }
            for line in document.lines
        ],
        "words": [word.model_dump(mode="json") for word in document.words],
        "duration": float(clip.get("duration", 0)),
        "caption_size": clip.get("caption_size", "medium"),
        "caption_position": clip.get("caption_position", "lower"),
        "original_exists": (cache_path.with_name("captions.original.json")).is_file(),
    }


@router.get(
    "/jobs/{job_id}/clips/{clip_number}/split-spec",
    tags=["Jobs"],
)
async def get_split_spec(
    job_id: str,
    clip_number: int,
    top_percent: int | None = None,
    bottom_mode: Literal["fit", "fill"] = "fit",
    bottom_box: str | None = None,
) -> dict[str, object]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    row = clips[clip_number - 1]
    horizontal_path = settings.outputs_path / job_id / "clips" / str(row.get("filename", ""))
    if not horizontal_path.is_file():
        raise HTTPException(404, "Horizontal clip not found.")
    from backend.app.pipeline import reframe

    probe = reframe._probe(horizontal_path)
    video = next(
        (stream for stream in probe.get("streams", []) if stream.get("codec_type") == "video"),
        None,
    )
    if video is None:
        raise HTTPException(422, "Could not probe source video.")
    parsed_box = None
    if bottom_box:
        try:
            parsed_box = FacecamBox.model_validate_json(bottom_box).model_dump()
        except ValidationError as exc:
            raise HTTPException(422, "Invalid bottom box.") from exc
    spec = split_layout_spec(
        int(video["width"]),
        int(video["height"]),
        top_percent=top_percent,
        bottom_box=parsed_box,
        bottom_mode=bottom_mode,
    )
    return spec.model_dump(mode="json")


@router.post(
    "/jobs/{job_id}/clips/{clip_number}/captions/apply",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Jobs"],
)
async def apply_clip_captions(
    job_id: str,
    clip_number: int,
    request: CaptionApplyRequest,
) -> CaptionApplyResponse:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    row = clips[clip_number - 1]
    clip_work_dir = settings.work_path / job_id / "render" / f"{clip_number:02d}"
    cache_path = clip_work_dir / "captions.json"
    original_path = clip_work_dir / "captions.original.json"
    try:
        document = caption_agent.CaptionDocument.model_validate_json(
            cache_path.read_text(encoding="utf-8")
        )
        if not original_path.is_file():
            original_path.write_bytes(cache_path.read_bytes())
        horizontal_probe = __import__("backend.app.pipeline.reframe", fromlist=["_probe"])._probe(
            settings.outputs_path / job_id / "clips" / str(row.get("filename", ""))
        )
        duration = float(horizontal_probe.get("format", {}).get("duration", 0))
        edited = request.lines
        for line in edited:
            if line.end > duration:
                raise ValueError("Edited line exceeds clip duration.")
        document = caption_agent.apply_edited_caption_document(
            document,
            [line.model_dump(mode="json") for line in edited],
            duration,
        )
        caption_agent.save_caption_document(cache_path, document)
    except (OSError, ValidationError, ValueError) as exc:
        raise HTTPException(422, f"Invalid captions: {str(exc).strip()}") from exc

    clip_numbers = list(range(1, len(clips) + 1)) if request.apply_to_all else [clip_number]
    for number in clip_numbers:
        target = clips[number - 1]
        options = RerenderRequest(
            template=target.get("requested_template", "auto"),
            caption_style=target.get("caption_style", "bold_pop"),
            show_hook=target.get("show_hook", False),
            caption_size=request.caption_size,
            caption_position=request.caption_position,
            split_top_percent=request.split_top_percent,
            split_bottom_mode=(
                request.split_bottom_mode
                or target.get("split_bottom_mode", data.get("split_bottom_mode"))
                or ("fill" if request.split_bottom_box or target.get("split_bottom_box") else "fit")
            ),
            split_bottom_box=request.split_bottom_box or target.get("split_bottom_box"),
        )
        if not job_manager.start_clip_rerender(job_id, number):
            continue
        asyncio.create_task(_rerender_clip(job_id, number, options))
    for number in clip_numbers:
        job_manager.update_clip_row(
            job_id,
            number,
            {
                "caption_size": request.caption_size,
                "caption_position": request.caption_position,
                "split_top_percent": request.split_top_percent,
                "split_bottom_mode": (
                    request.split_bottom_mode
                    or target.get("split_bottom_mode", data.get("split_bottom_mode"))
                    or (
                        "fill"
                        if request.split_bottom_box or target.get("split_bottom_box")
                        else "fit"
                    )
                ),
                "split_bottom_box": request.split_bottom_box or target.get("split_bottom_box"),
            },
        )
    return CaptionApplyResponse(
        job_id=job_id,
        clip=clip_number,
        caption_size=request.caption_size,
        caption_position=request.caption_position,
    )


@router.post(
    "/jobs/{job_id}/clips/{clip_number}/captions/reset",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Jobs"],
)
async def reset_clip_captions(job_id: str, clip_number: int) -> dict[str, str]:
    clip_work_dir = settings.work_path / job_id / "render" / f"{clip_number:02d}"
    cache_path = clip_work_dir / "captions.json"
    original_path = clip_work_dir / "captions.original.json"
    if not original_path.is_file():
        raise HTTPException(404, "Original AI captions not found.")
    try:
        cache_path.write_bytes(original_path.read_bytes())
    except OSError as exc:
        raise HTTPException(500, "Could not restore original AI captions.") from exc
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    row = clips[clip_number - 1]
    options = RerenderRequest(
        template=row.get("requested_template", "auto"),
        caption_style=row.get("caption_style", "bold_pop"),
        show_hook=row.get("show_hook", False),
        caption_size=row.get("caption_size", "medium"),
        caption_position=row.get("caption_position", "lower"),
        split_top_percent=row.get("split_top_percent", data.get("split_top_percent")),
        split_bottom_mode=row.get("split_bottom_mode", data.get("split_bottom_mode", "fit")),
        split_bottom_box=row.get("split_bottom_box", data.get("split_bottom_box")),
    )
    if not job_manager.start_clip_rerender(job_id, clip_number):
        raise HTTPException(409, "This clip is already being rerendered.")
    asyncio.create_task(_rerender_clip(job_id, clip_number, options))
    return {"job_id": job_id, "clip": str(clip_number)}


@router.post(
    "/jobs/{job_id}/clips/{clip_number}/rerender",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Jobs"],
)
async def rerender_one_clip(
    job_id: str,
    clip_number: int,
    options: RerenderRequest,
) -> dict[str, str]:
    return _start_clip_rerender(job_id, clip_number, options)


@router.post(
    "/jobs/{job_id}/clips/{clip_number}/regenerate-captions",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Jobs"],
)
async def regenerate_clip_captions(job_id: str, clip_number: int) -> dict[str, str]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    row = clips[clip_number - 1]
    if not isinstance(row, dict):
        raise HTTPException(404, "Clip not found.")
    options = RerenderRequest(
        template=row.get("requested_template", "auto"),
        caption_style=row.get("caption_style", "bold_pop"),
        show_hook=row.get("show_hook", False),
        caption_size=row.get("caption_size", "medium"),
        caption_position=row.get("caption_position", "lower"),
    )
    return _start_clip_rerender(
        job_id,
        clip_number,
        options,
        regenerate_caption_text=True,
    )


def _start_clip_rerender(
    job_id: str,
    clip_number: int,
    options: RerenderRequest,
    *,
    regenerate_caption_text: bool = False,
) -> dict[str, str]:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    job, data = snapshot
    if job.status not in {JobStage.COMPLETED, JobStage.FAILED}:
        raise HTTPException(409, "Wait for the current job to finish before rerendering a clip.")
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    row = clips[clip_number - 1]
    stored_bottom_box = row.get("split_bottom_box", data.get("split_bottom_box"))
    options = options.model_copy(
        update={
            "split_top_percent": options.split_top_percent
            if options.split_top_percent is not None
            else row.get("split_top_percent", data.get("split_top_percent")),
            "split_bottom_box": options.split_bottom_box or stored_bottom_box,
            "split_bottom_mode": options.split_bottom_mode
            or row.get("split_bottom_mode", data.get("split_bottom_mode"))
            or ("fill" if options.split_bottom_box or stored_bottom_box else "fit"),
        }
    )
    filename = row.get("filename") if isinstance(row, dict) else None
    horizontal_path = settings.outputs_path / job_id / "clips" / str(filename or "")
    transcript_path = settings.work_path / job_id / "transcript.json"
    moments_path = settings.work_path / job_id / "moments.json"
    if not horizontal_path.is_file() or not transcript_path.is_file() or not moments_path.is_file():
        raise HTTPException(
            409,
            "The cached transcript, moments, or horizontal clip is missing; "
            "rerender is unavailable.",
        )
    if not job_manager.start_clip_rerender(job_id, clip_number):
        raise HTTPException(409, "This clip is already being rerendered.")
    asyncio.create_task(
        _rerender_clip(
            job_id,
            clip_number,
            options,
            regenerate_caption_text=regenerate_caption_text,
        )
    )
    return {"job_id": job_id, "clip": str(clip_number)}


@router.get("/jobs/{job_id}/clips/{clip_number}/rerender-status", tags=["Jobs"])
async def get_clip_rerender_status(job_id: str, clip_number: int) -> dict[str, object]:
    """Return the independent, persisted rerender status for one clip."""
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    clip = clips[clip_number - 1]
    if not isinstance(clip, dict):
        raise HTTPException(404, "Clip status is unavailable.")
    rerender_status = clip.get("rerender_status")
    if rerender_status == "completed":
        rerender_status = "done"
    return {
        "job_id": job_id,
        "clip": clip_number,
        "status": rerender_status or ("done" if clip.get("vertical_filename") else "queued"),
        "percent": clip.get("rerender_percent", 100.0 if clip.get("vertical_filename") else 0.0),
        "message": clip.get("rerender_message", "Ready"),
        "error": clip.get("rerender_error"),
        "render_seconds": clip.get("render_seconds"),
        "url": (
            f"{_public_clip_url(job_id, clip_number)}?variant=vertical"
            if clip.get("vertical_filename")
            else None
        ),
    }


@router.get("/jobs/{job_id}/clips/{clip_number}", tags=["Jobs"])
async def get_clip(
    job_id: str,
    clip_number: int,
    variant: Literal["vertical", "horizontal"] = "vertical",
    download: bool = False,
    range_header: str | None = Header(default=None, alias="Range"),
):
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if clip_number < 1 or clip_number > len(clips):
        raise HTTPException(404, "Clip not found.")
    clip = clips[clip_number - 1]
    filename = clip.get("vertical_filename") if variant == "vertical" else clip.get("filename")
    folder = "vertical" if variant == "vertical" else "clips"
    if not filename:
        raise HTTPException(404, f"{variant.capitalize()} clip is not available for this job.")
    path = settings.outputs_path / job_id / folder / str(filename)
    if not path.is_file():
        raise HTTPException(404, "Clip file not found.")
    if download or not range_header:
        return FileResponse(
            path,
            media_type="video/mp4",
            filename=path.name if download else None,
            content_disposition_type="attachment" if download else "inline",
        )
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not match:
        raise HTTPException(416, "Invalid byte range.")
    file_size = path.stat().st_size
    start = int(match.group(1) or 0)
    end = min(int(match.group(2) or file_size - 1), file_size - 1)
    if start > end or start >= file_size:
        raise HTTPException(416, "Requested byte range is unavailable.")

    def content():
        with path.open("rb") as source:
            source.seek(start)
            remaining = end - start + 1
            while remaining:
                block = source.read(min(1024 * 1024, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block

    return StreamingResponse(
        content(),
        status_code=206,
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(end - start + 1),
        },
    )


@router.get("/jobs/{job_id}/download", tags=["Jobs"])
async def download_all(job_id: str) -> FileResponse:
    snapshot = job_manager.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(404, "Job not found.")
    _, data = snapshot
    clips = data.get("clips", [])
    if not clips:
        raise HTTPException(409, "Clips are not ready yet.")
    zip_path = settings.work_path / job_id / "clips.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    included = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for clip in clips:
            filename = clip.get("vertical_filename")
            path = settings.outputs_path / job_id / "vertical" / str(filename) if filename else None
            if path and path.is_file():
                archive.write(path, path.name)
                included += 1
    if included == 0:
        zip_path.unlink(missing_ok=True)
        raise HTTPException(409, "No final captioned clips are available yet.")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"clipper-{job_id}.zip",
        background=BackgroundTask(zip_path.unlink, missing_ok=True),
    )
