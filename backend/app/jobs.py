"""Persistent lightweight job state plus a single sequential pipeline worker."""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from backend.app.config import get_settings
from backend.app.schemas import JobStage, JobStatus, Moment, MomentItem

logger = logging.getLogger(__name__)
_REPLACE_ATTEMPTS = 8


class JobManager:
    """Stores job state in storage and exposes small update helpers."""

    def __init__(self, storage_dir: Path | None = None) -> None:
        self._jobs: dict[str, JobStatus] = {}
        self._job_data: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._dirty_jobs: set[str] = set()
        self._storage_dir = storage_dir or get_settings().storage_dir
        self._jobs_dir = self._storage_dir / "jobs"
        self._legacy_state_file = self._storage_dir / "jobs.json"
        self._load()

    def _job_file(self, job_id: str) -> Path:
        return self._jobs_dir / f"{uuid.UUID(job_id)}.json"

    def _load_row(self, row: dict[str, Any]) -> str:
        status = JobStatus.model_validate(row["status"])
        job_id = str(uuid.UUID(status.job_id))
        data = row.get("data", {})
        if not isinstance(data, dict):
            raise ValueError(f"Job {job_id} has invalid persisted data.")
        if status.status not in {JobStage.COMPLETED, JobStage.FAILED}:
            data["failed_stage"] = status.status.value
            status.status = JobStage.FAILED
            status.error = "Server restarted while this job was running. Please retry."
            status.current_action = status.error
        self._jobs[job_id] = status
        self._job_data[job_id] = data
        return job_id

    def _load(self) -> None:
        with self._lock:
            self._jobs_dir.mkdir(parents=True, exist_ok=True)
            if self._legacy_state_file.exists():
                try:
                    rows = json.loads(self._legacy_state_file.read_text(encoding="utf-8"))
                    for row in rows:
                        try:
                            job_id = self._load_row(row)
                            if not self._job_file(job_id).exists():
                                self._save_locked(job_id)
                        except (OSError, ValueError, KeyError, TypeError):
                            logger.exception(
                                "Could not migrate a job from %s", self._legacy_state_file
                            )
                except (OSError, ValueError, TypeError):
                    logger.exception(
                        "Could not read legacy job state from %s", self._legacy_state_file
                    )

            for path in sorted(self._jobs_dir.glob("*.json")):
                try:
                    row = json.loads(path.read_text(encoding="utf-8"))
                    job_id = self._load_row(row)
                    if path != self._job_file(job_id):
                        logger.warning("Ignoring job state with mismatched filename: %s", path)
                        self._jobs.pop(job_id, None)
                        self._job_data.pop(job_id, None)
                except (OSError, ValueError, KeyError, TypeError):
                    logger.exception("Could not load persisted job state from %s", path)

            self._recover_finished_outputs_locked()
            self._flush_dirty_locked()

    def _save_locked(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return True
        self._dirty_jobs.add(job_id)
        temporary = self._jobs_dir / f".{job_id}.{uuid.uuid4().hex}.tmp"
        payload = {
            "status": job.model_dump(mode="json"),
            "data": self._job_data.get(job_id, {}),
        }
        try:
            temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            for attempt in range(_REPLACE_ATTEMPTS):
                try:
                    os.replace(temporary, self._job_file(job_id))
                    self._dirty_jobs.discard(job_id)
                    return True
                except PermissionError:
                    if attempt + 1 == _REPLACE_ATTEMPTS:
                        logger.exception(
                            "Could not save job %s after %s replace attempts; "
                            "state remains in memory and will be retried",
                            job_id,
                            _REPLACE_ATTEMPTS,
                        )
                        return False
                    time.sleep(min(0.05 * (attempt + 1), 0.2))
        except OSError:
            logger.exception(
                "Could not write job %s; state remains in memory and will be retried", job_id
            )
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove temporary job state file %s", temporary)
        return False

    def _flush_dirty_locked(self) -> None:
        for job_id in tuple(self._dirty_jobs):
            self._save_locked(job_id)

    def _recover_finished_outputs_locked(self) -> None:
        outputs_path = self._storage_dir / "outputs"
        work_path = self._storage_dir / "work"
        if not outputs_path.is_dir():
            return

        for output_dir in outputs_path.iterdir():
            if not output_dir.is_dir():
                continue
            try:
                job_id = str(uuid.UUID(output_dir.name))
            except ValueError:
                continue

            clips_dir = output_dir / "clips"
            clip_files = sorted(path for path in clips_dir.glob("*.mp4") if path.is_file())
            moments_path = work_path / job_id / "moments.json"
            if not clip_files or not moments_path.is_file():
                continue
            try:
                payload = json.loads(moments_path.read_text(encoding="utf-8"))
                moments = [Moment.model_validate(item) for item in payload["moments"]]
            except (OSError, ValueError, KeyError, TypeError):
                logger.exception("Could not recover job %s from %s", job_id, moments_path)
                continue
            if len(moments) != len(clip_files):
                continue

            existing = self._jobs.get(job_id)
            if existing and existing.status == JobStage.COMPLETED:
                existing_clips = self._job_data.get(job_id, {}).get("clips", [])
                if len(existing_clips) == len(clip_files):
                    continue

            clip_rows: list[dict[str, Any]] = []
            legacy_clips: list[MomentItem] = []
            vertical_dir = output_dir / "vertical"
            for index, (moment, clip_path) in enumerate(zip(moments, clip_files, strict=True), 1):
                vertical_path = vertical_dir / clip_path.name
                clip_rows.append(
                    {
                        "title": moment.title,
                        "hook": moment.hook,
                        "reason": moment.reason,
                        "scores": moment.scores.model_dump(mode="json"),
                        "start": moment.start,
                        "end": moment.end,
                        "duration": moment.duration,
                        "url": (
                            f"/api/jobs/{job_id}/clips/{index}?variant=vertical"
                            if vertical_path.is_file()
                            else f"/api/jobs/{job_id}/clips/{index}?variant=horizontal"
                        ),
                        "download_url": (
                            f"/api/jobs/{job_id}/clips/{index}?variant=vertical&download=1"
                            if vertical_path.is_file()
                            else f"/api/jobs/{job_id}/clips/{index}?variant=horizontal&download=1"
                        ),
                        "horizontal_url": f"/api/jobs/{job_id}/clips/{index}?variant=horizontal",
                        "horizontal_download_url": (
                            f"/api/jobs/{job_id}/clips/{index}?variant=horizontal&download=1"
                        ),
                        "filename": clip_path.name,
                        "vertical_filename": vertical_path.name
                        if vertical_path.is_file()
                        else None,
                    }
                )
                legacy_clips.append(
                    MomentItem(
                        id=index,
                        title=moment.title,
                        start_time=moment.start,
                        end_time=moment.end,
                        virality_score=max(1, min(100, round(moment.overall_score * 10))),
                        reason=moment.reason,
                    )
                )

            job = existing or JobStatus(job_id=job_id)
            job.status = JobStage.COMPLETED
            job.stage_index = 4
            job.progress_percent = 100.0
            job.current_action = "All clips generated successfully"
            job.error = None
            job.clips = legacy_clips
            self._jobs[job_id] = job
            data = self._job_data.setdefault(job_id, {"filename": "", "input_path": ""})
            data["clips"] = clip_rows
            data.pop("failed_stage", None)
            self._save_locked(job_id)
            logger.info("Recovered completed job %s from %s clips", job_id, len(clip_files))

    def create_job(
        self,
        filename: str = "",
        input_path: str = "",
        *,
        template: str = "auto",
        caption_style: str = "bold_pop",
        show_hook: bool = False,
        manual_facecam_box: dict[str, float] | None = None,
        split_top_percent: int | None = None,
        split_bottom_mode: str = "fit",
        split_bottom_box: dict[str, float] | None = None,
        source_type: str = "upload",
        source_title: str = "",
        source_url: str = "",
        source_thumbnail: str | None = None,
    ) -> JobStatus:
        with self._lock:
            job_id = str(uuid.uuid4())
            job = JobStatus(
                job_id=job_id,
                current_action="Video received and queued for processing",
                source_type=source_type,
                source_title=source_title or filename,
            )
            self._jobs[job_id] = job
            self._job_data[job_id] = {
                "filename": filename,
                "input_path": input_path,
                "source_type": source_type,
                "source_title": source_title or filename,
                "source_url": source_url,
                "source_thumbnail": source_thumbnail,
                "template": template,
                "caption_style": caption_style,
                "show_hook": show_hook,
                "manual_facecam_box": copy.deepcopy(manual_facecam_box),
                "split_top_percent": split_top_percent,
                "split_bottom_mode": split_bottom_mode,
                "split_bottom_box": copy.deepcopy(split_bottom_box),
                "clips": [],
            }
            self._save_locked(job_id)
            return job.model_copy(deep=True)

    def get_job(self, job_id: str) -> JobStatus | None:
        with self._lock:
            self._flush_dirty_locked()
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job else None

    def list_jobs(self) -> list[tuple[JobStatus, dict[str, Any]]]:
        """Return job records newest first for the history screen."""
        with self._lock:
            self._flush_dirty_locked()
            rows = [
                (job.model_copy(deep=True), copy.deepcopy(self._job_data.get(job_id, {})))
                for job_id, job in self._jobs.items()
            ]
            return sorted(rows, key=lambda item: item[0].created_at, reverse=True)

    def delete_job(self, job_id: str) -> dict[str, Any] | None:
        """Remove persisted metadata and return its paths for API cleanup."""
        with self._lock:
            if job_id not in self._jobs:
                return None
            data = self._job_data.pop(job_id, {})
            self._jobs.pop(job_id, None)
            self._dirty_jobs.discard(job_id)
            self._job_file(job_id).unlink(missing_ok=True)
            return copy.deepcopy(data)

    def get_data(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._flush_dirty_locked()
            data = self._job_data.get(job_id)
            return copy.deepcopy(data) if data is not None else None

    def get_snapshot(self, job_id: str) -> tuple[JobStatus, dict[str, Any]] | None:
        with self._lock:
            self._flush_dirty_locked()
            job = self._jobs.get(job_id)
            data = self._job_data.get(job_id)
            if job is None or data is None:
                return None
            return job.model_copy(deep=True), copy.deepcopy(data)

    def update_stage(
        self, job_id: str, stage: JobStage, stage_index: int, progress: float, action: str
    ) -> JobStatus | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.status, job.stage_index = stage, stage_index
                job.progress_percent, job.current_action = (
                    max(0.0, min(100.0, progress)),
                    action,
                )
                self._save_locked(job_id)
                return job.model_copy(deep=True)
            return None

    def update_download_progress(
        self, job_id: str, percent: float, action: str, speed: float | None, eta: float | None
    ) -> JobStatus | None:
        """Persist source-download progress for polling clients."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job.status = JobStage.DOWNLOADING
            job.stage_index = 1
            job.progress_percent = max(0.0, min(25.0, percent * 0.25))
            job.download_percent = max(0.0, min(100.0, percent))
            job.current_action = action
            job.download_speed = max(0.0, speed) if speed is not None else None
            job.download_eta = max(0.0, eta) if eta is not None else None
            self._save_locked(job_id)
            return job.model_copy(deep=True)

    def set_error(self, job_id: str, error_message: str) -> JobStatus | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                if job.status != JobStage.COMPLETED:
                    data = self._job_data.get(job_id, {})
                    data["failed_stage"] = job.status.value
                    job.status, job.error, job.current_action = (
                        JobStage.FAILED,
                        error_message,
                        error_message,
                    )
                self._save_locked(job_id)
                return job.model_copy(deep=True)
            return None

    def retry_from_moments(self, job_id: str) -> JobStatus | None:
        with self._lock:
            job = self._jobs.get(job_id)
            data = self._job_data.get(job_id)
            if (
                job is None
                or data is None
                or job.status != JobStage.FAILED
                or data.get("failed_stage") != JobStage.SELECTING_MOMENTS.value
            ):
                return None

            data.pop("failed_stage", None)
            job.status = JobStage.SELECTING_MOMENTS
            job.stage_index = 2
            job.progress_percent = 40.0
            job.error = None
            job.current_action = "Resuming moment selection from the saved transcript"
            self._save_locked(job_id)
            return job.model_copy(deep=True)

    def complete_job(
        self,
        job_id: str,
        clips: list[MomentItem],
        *,
        action: str = "All clips generated successfully",
    ) -> JobStatus | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.status, job.stage_index = JobStage.COMPLETED, 6
                job.progress_percent, job.current_action, job.clips = (
                    100.0,
                    action,
                    clips,
                )
                self._job_data.get(job_id, {}).pop("failed_stage", None)
                self._save_locked(job_id)
                return job.model_copy(deep=True)
            return None

    def set_clip_results(self, job_id: str, clips: list[dict[str, Any]]) -> None:
        with self._lock:
            if job_id in self._job_data:
                self._job_data[job_id]["clips"] = copy.deepcopy(clips)
                self._save_locked(job_id)

    def update_job_data(self, job_id: str, updates: dict[str, Any]) -> bool:
        """Persist job-level transcription and rendering metadata."""
        with self._lock:
            data = self._job_data.get(job_id)
            if data is None:
                return False
            data.update(copy.deepcopy(updates))
            self._save_locked(job_id)
            return True

    def update_source_title(self, job_id: str, title: str) -> None:
        """Persist the title on job status and detail data after source preflight."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.source_title = title
            self._job_data[job_id]["source_title"] = title
            self._save_locked(job_id)

    def retry_download(self, job_id: str) -> JobStatus | None:
        """Reset a source-download failure for a user-triggered retry."""
        with self._lock:
            job = self._jobs.get(job_id)
            data = self._job_data.get(job_id)
            if (
                job is None
                or data is None
                or job.status != JobStage.FAILED
                or data.get("failed_stage") != JobStage.DOWNLOADING.value
                or data.get("source_type") != "youtube"
            ):
                return None
            data.pop("failed_stage", None)
            data.pop("source_error_details", None)
            job.status = JobStage.QUEUED
            job.progress_percent = 0
            job.download_speed = None
            job.download_eta = None
            job.error = None
            job.current_action = "YouTube download queued for retry"
            self._save_locked(job_id)
            return job.model_copy(deep=True)

    def retry_cached_source(self, job_id: str) -> JobStatus | None:
        """Resume a failed YouTube pipeline from its persisted local input."""
        with self._lock:
            job = self._jobs.get(job_id)
            data = self._job_data.get(job_id)
            if (
                job is None
                or data is None
                or job.status != JobStage.FAILED
                or data.get("source_type") != "youtube"
                or not Path(str(data.get("input_path", ""))).is_file()
            ):
                return None
            data.pop("failed_stage", None)
            data.pop("source_error_details", None)
            job.status = JobStage.QUEUED
            job.progress_percent = 0
            job.error = None
            job.current_action = "Resuming from the saved local video"
            self._save_locked(job_id)
            return job.model_copy(deep=True)

    def update_clip_row(self, job_id: str, clip_number: int, updates: dict[str, Any]) -> bool:
        """Persist updates to one clip without replacing other completed clips."""
        with self._lock:
            data = self._job_data.get(job_id)
            if data is None or clip_number < 1:
                return False
            clips = data.get("clips")
            if not isinstance(clips, list) or clip_number > len(clips):
                return False
            row = clips[clip_number - 1]
            if not isinstance(row, dict):
                return False
            row.update(copy.deepcopy(updates))
            self._save_locked(job_id)
            return True

    def start_clip_rerender(self, job_id: str, clip_number: int) -> bool:
        """Atomically mark one eligible clip as rerendering."""
        with self._lock:
            data = self._job_data.get(job_id)
            if data is None or clip_number < 1:
                return False
            clips = data.get("clips")
            if not isinstance(clips, list) or clip_number > len(clips):
                return False
            row = clips[clip_number - 1]
            if not isinstance(row, dict) or row.get("rerender_status") == "rendering":
                return False
            row.update(
                {
                    "rerender_status": "queued",
                    "rerender_percent": 0.0,
                    "rerender_message": "Queued for rendering",
                    "rerender_error": None,
                }
            )
            self._save_locked(job_id)
            return True


job_manager = JobManager()
