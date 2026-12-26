"""API checks for Stage 5 job options and per-clip rerendering."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from backend.app.api import routes
from backend.app.jobs import JobManager
from backend.app.schemas import JobStage


def test_upload_persists_template_and_caption_options(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(
            uploads_path=tmp_path / "uploads",
            outputs_path=tmp_path / "outputs",
            work_path=tmp_path / "work",
            max_upload_size_mb=5,
        ),
    )

    async def idle_job(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(routes, "_run_job", idle_job)
    response = client.post(
        "/api/jobs",
        data={
            "template": "split_screen",
            "caption_style": "highlight_box",
            "show_hook": "true",
            "manual_facecam_box": '{"x":0.1,"y":0.5,"w":0.3,"h":0.4}',
        },
        files={"file": ("sample.mp4", b"video", "video/mp4")},
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    data = manager.get_data(job_id)
    assert data is not None
    assert data["template"] == "split_screen"
    assert data["caption_style"] == "highlight_box"
    assert data["show_hook"] is True
    assert "transcript_language" not in data
    assert "glossary" not in data
    assert data["manual_facecam_box"] == {"x": 0.1, "y": 0.5, "w": 0.3, "h": 0.4}


def test_jobs_api_accepts_youtube_url_and_persists_source_metadata(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(work_path=tmp_path / "work"),
    )

    async def idle_job(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(routes, "_run_youtube_job", idle_job)
    response = client.post(
        "/api/jobs",
        data={"url": "https://youtu.be/abcdefghijk?list=PL123", "template": "split_screen"},
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    job, data = manager.get_snapshot(job_id)  # type: ignore[misc]
    assert job.source_type == "youtube"
    assert data["source_type"] == "youtube"
    assert data["source_url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert data["template"] == "split_screen"


def test_youtube_preview_endpoint_returns_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.sources.youtube import YoutubePreview

    class FakeSource:
        def __init__(self, url: str) -> None:
            assert url == "https://youtu.be/abcdefghijk"

        def preview(self) -> YoutubePreview:
            return YoutubePreview(
                video_id="abcdefghijk",
                url="https://www.youtube.com/watch?v=abcdefghijk",
                title="Test title",
                channel="Test channel",
                duration_seconds=42,
            )

    monkeypatch.setattr(routes, "YouTubeVideoSource", FakeSource)
    response = client.post(
        "/api/sources/youtube/preview", json={"url": "https://youtu.be/abcdefghijk"}
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Test title"
    assert response.json()["channel"] == "Test channel"


def test_job_frame_uses_persisted_local_video_path(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    monkeypatch.setattr(routes, "job_manager", manager)
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"source")
    job = manager.create_job(input_path=str(video_path))
    monkeypatch.setattr(routes, "_read_video_frame", lambda path, timestamp: b"jpeg-data")

    response = client.get(f"/api/jobs/{job.job_id}/frame?t=3.5")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == b"jpeg-data"


def test_failed_youtube_download_exposes_safe_error_and_retry_details(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    monkeypatch.setattr(routes, "job_manager", manager)
    job = manager.create_job(
        filename="abcdefghijk.mp4",
        source_type="youtube",
        source_url="https://www.youtube.com/watch?v=abcdefghijk",
    )
    manager.update_download_progress(job.job_id, 35, "Downloading video", 1200, 8)
    manager.update_job_data(job.job_id, {"source_error_details": "HTTP Error 403"})
    manager.set_error(
        job.job_id, "YouTube refused this download (403). Update yt-dlp and try again."
    )

    status = client.get(f"/api/jobs/{job.job_id}").json()
    assert status["error"].startswith("YouTube refused this download")
    assert status["error_details"] == "HTTP Error 403"
    assert status["stage"] == "downloading"
    assert manager.retry_download(job.job_id) is not None
    assert manager.get_job(job.job_id).status == JobStage.QUEUED  # type: ignore[union-attr]


def test_failed_youtube_pipeline_can_resume_from_saved_local_source(tmp_path: Path) -> None:
    manager = JobManager(tmp_path / "state")
    video_path = tmp_path / "cached-source.mp4"
    video_path.write_bytes(b"local cached video")
    job = manager.create_job(
        filename="cached-source.mp4",
        input_path=str(video_path),
        source_type="youtube",
        source_url="https://www.youtube.com/watch?v=abcdefghijk",
    )
    manager.update_stage(job.job_id, JobStage.TRANSCRIBING, 1, 10, "Transcribing")
    manager.set_error(job.job_id, "Transcription failed")

    assert manager.retry_cached_source(job.job_id) is not None
    _, data = manager.get_snapshot(job.job_id)  # type: ignore[misc]
    assert data["input_path"] == str(video_path)


def test_upload_schema_hides_transcription_controls() -> None:
    from backend.app.schemas import RerenderRequest

    assert "transcript_language" not in RerenderRequest.model_fields
    assert "glossary" not in RerenderRequest.model_fields


def test_zip_download_contains_vertical_outputs_and_cleans_work_archive(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    output_dir = tmp_path / "outputs"
    work_dir = tmp_path / "work"
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(outputs_path=output_dir, work_path=work_dir),
    )
    job = manager.create_job(filename="sample.mp4")
    vertical_dir = output_dir / job.job_id / "vertical"
    vertical_dir.mkdir(parents=True)
    (vertical_dir / "01_vertical.mp4").write_bytes(b"vertical output")
    manager.set_clip_results(job.job_id, [{"vertical_filename": "01_vertical.mp4"}])
    manager.complete_job(job.job_id, [])

    response = client.get(f"/api/jobs/{job.job_id}/download")

    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.namelist() == ["01_vertical.mp4"]
        assert archive.read("01_vertical.mp4") == b"vertical output"
    assert not (work_dir / job.job_id / "clips.zip").exists()


def test_single_clip_download_and_browser_range_response(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    output_dir = tmp_path / "outputs"
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(outputs_path=output_dir),
    )
    job = manager.create_job(filename="sample.mp4")
    vertical_dir = output_dir / job.job_id / "vertical"
    vertical_dir.mkdir(parents=True)
    (vertical_dir / "01_vertical.mp4").write_bytes(b"0123456789")
    manager.set_clip_results(
        job.job_id,
        [{"vertical_filename": "01_vertical.mp4", "clip_status": "completed"}],
    )
    manager.complete_job(job.job_id, [])

    response = client.get(f"/api/jobs/{job.job_id}/clips/1?variant=vertical&download=true")
    ranged = client.get(
        f"/api/jobs/{job.job_id}/clips/1?variant=vertical",
        headers={"Range": "bytes=0-3"},
    )

    assert response.status_code == 200
    assert response.content == b"0123456789"
    assert ranged.status_code == 206
    assert ranged.content == b"0123"
    assert ranged.headers["content-range"] == "bytes 0-3/10"


def test_rerender_endpoint_requires_cached_inputs_and_marks_clip(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "state")
    monkeypatch.setattr(routes, "job_manager", manager)
    work_dir = tmp_path / "work"
    output_dir = tmp_path / "outputs"
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(work_path=work_dir, outputs_path=output_dir),
    )

    async def idle_rerender(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(routes, "_rerender_clip", idle_rerender)
    job = manager.create_job(filename="sample.mp4")
    clip_name = "01_sample.mp4"
    horizontal_dir = output_dir / job.job_id / "clips"
    horizontal_dir.mkdir(parents=True)
    (horizontal_dir / clip_name).write_bytes(b"horizontal")
    job_work_dir = work_dir / job.job_id
    job_work_dir.mkdir(parents=True)
    (job_work_dir / "transcript.json").write_text("{}", encoding="utf-8")
    (job_work_dir / "moments.json").write_text("{}", encoding="utf-8")
    manager.set_clip_results(
        job.job_id,
        [{"filename": clip_name, "clip_status": "completed"}],
    )
    manager.complete_job(job.job_id, [])

    response = client.post(
        f"/api/jobs/{job.job_id}/clips/1/rerender",
        json={
            "template": "fit_blur",
            "caption_style": "clean_minimal",
            "show_hook": False,
        },
    )

    assert response.status_code == 202
    snapshot = manager.get_snapshot(job.job_id)
    assert snapshot is not None
    assert snapshot[0].status == JobStage.COMPLETED
    assert snapshot[1]["clips"][0]["rerender_status"] == "queued"

    status_url = f"/api/jobs/{job.job_id}/clips/1/rerender-status"
    assert client.get(status_url).json()["status"] == "queued"
    manager.update_clip_row(
        job.job_id, 1, {"rerender_status": "rendering", "rerender_percent": 42.0}
    )
    rendering = client.get(status_url).json()
    assert rendering["status"] == "rendering"
    assert rendering["percent"] == 42.0
    manager.update_clip_row(job.job_id, 1, {"rerender_status": "completed"})
    assert client.get(status_url).json()["status"] == "done"
    manager.update_clip_row(
        job.job_id, 1, {"rerender_status": "failed", "rerender_error": "codec error"}
    )
    failed = client.get(status_url).json()
    assert failed["status"] == "failed"
    assert failed["error"] == "codec error"

    caption_response = client.post(f"/api/jobs/{job.job_id}/clips/1/regenerate-captions")
    assert caption_response.status_code == 202
    snapshot = manager.get_snapshot(job.job_id)
    assert snapshot is not None
    assert snapshot[1]["clips"][0]["rerender_status"] == "queued"


def test_job_api_does_not_advertise_transcription_inputs(client: TestClient) -> None:
    job_schema = client.get("/openapi.json").json()["paths"]["/api/jobs"]["post"]

    assert "transcript_language" not in str(job_schema)
    assert "glossary" not in str(job_schema)
