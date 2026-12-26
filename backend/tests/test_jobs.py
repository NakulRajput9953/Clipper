"""Checks that several threads can safely save and read a job at the same time.
It also checks old-state migration, Windows lock retries, and finished-clip recovery.
"""

from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.app import jobs as jobs_module
from backend.app.jobs import JobManager
from backend.app.schemas import JobStage, JobStatus, MomentItem


def test_concurrent_job_saves_are_serialized_with_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path)
    job = manager.create_job(filename="test.mp4")
    original_replace = jobs_module.os.replace
    active_replaces = 0
    maximum_active_replaces = 0
    counter_lock = threading.Lock()
    start = threading.Barrier(5)

    def slow_replace(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        nonlocal active_replaces, maximum_active_replaces
        with counter_lock:
            active_replaces += 1
            maximum_active_replaces = max(maximum_active_replaces, active_replaces)
        try:
            time.sleep(0.002)
            original_replace(source, destination)
        finally:
            with counter_lock:
                active_replaces -= 1

    monkeypatch.setattr(jobs_module.os, "replace", slow_replace)

    def writer(writer_id: int) -> None:
        start.wait()
        for iteration in range(30):
            manager.update_stage(
                job.job_id,
                JobStage.TRANSCRIBING,
                1,
                float(iteration),
                f"writer {writer_id}",
            )

    def reader() -> None:
        start.wait()
        for _ in range(120):
            snapshot = manager.get_snapshot(job.job_id)
            assert snapshot is not None
            assert snapshot[0].job_id == job.job_id
            assert isinstance(snapshot[1]["clips"], list)

    with ThreadPoolExecutor(max_workers=5) as executor:
        writers = [executor.submit(writer, index) for index in range(4)]
        reader_future = executor.submit(reader)
        for future in [*writers, reader_future]:
            future.result()

    state_file = tmp_path / "jobs" / f"{job.job_id}.json"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["status"]["job_id"] == job.job_id
    assert maximum_active_replaces == 1
    assert list((tmp_path / "jobs").glob("*.tmp")) == []


def test_replace_retries_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = JobManager(tmp_path)
    original_replace = jobs_module.os.replace
    replace_calls = 0

    def temporarily_locked_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls < 3:
            raise PermissionError("temporarily locked")
        original_replace(source, destination)

    monkeypatch.setattr(jobs_module.os, "replace", temporarily_locked_replace)
    job = manager.create_job(filename="test.mp4")

    assert replace_calls == 3
    assert (tmp_path / "jobs" / f"{job.job_id}.json").is_file()


def test_failed_save_keeps_completed_job_and_retries_on_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    manager = JobManager(tmp_path)
    job = manager.create_job(filename="test.mp4")
    replace_calls = 0

    def locked_replace(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        nonlocal replace_calls
        replace_calls += 1
        raise PermissionError("file is still locked")

    monkeypatch.setattr(jobs_module.os, "replace", locked_replace)
    clips = [
        MomentItem(
            id=1,
            title="Completed clip",
            start_time=0,
            end_time=30,
            virality_score=90,
            reason="A complete clip.",
        )
    ]

    with caplog.at_level("ERROR"):
        completed = manager.complete_job(job.job_id, clips)
        snapshot = manager.get_snapshot(job.job_id)

    assert completed is not None
    assert completed.status == JobStage.COMPLETED
    assert len(completed.clips) == 1
    assert snapshot is not None
    assert snapshot[0].status == JobStage.COMPLETED
    assert replace_calls == 2 * 8
    assert "state remains in memory and will be retried" in caplog.text


def test_legacy_state_migrates_and_finished_outputs_are_recovered(tmp_path: Path) -> None:
    job_id = "7e8d36bb-e825-47ae-bcc9-07b1d3cb5c04"
    old_job = JobStatus(job_id=job_id, status=JobStage.FAILED, error="state save failed")
    (tmp_path / "jobs.json").write_text(
        json.dumps(
            [
                {
                    "status": old_job.model_dump(mode="json"),
                    "data": {"filename": "test.mp4", "input_path": "", "clips": []},
                }
            ]
        ),
        encoding="utf-8",
    )
    moment = {
        "start": 2.0,
        "end": 32.0,
        "title": "Recovered clip",
        "hook": "A strong opening.",
        "reason": "It stands alone.",
        "scores": {
            "hook_strength": 8.0,
            "self_contained": 8.0,
            "emotion": 7.0,
            "overall": 8.0,
        },
    }
    moments_path = tmp_path / "work" / job_id / "moments.json"
    moments_path.parent.mkdir(parents=True)
    moments_path.write_text(json.dumps({"moments": [moment]}), encoding="utf-8")
    clips_path = tmp_path / "outputs" / job_id / "clips"
    clips_path.mkdir(parents=True)
    (clips_path / "01_recovered_clip.mp4").write_bytes(b"clip")

    manager = JobManager(tmp_path)

    recovered = manager.get_snapshot(job_id)
    assert recovered is not None
    status, data = recovered
    assert status.status == JobStage.COMPLETED
    assert [clip["filename"] for clip in data["clips"]] == ["01_recovered_clip.mp4"]
    assert (tmp_path / "jobs" / f"{job_id}.json").is_file()
