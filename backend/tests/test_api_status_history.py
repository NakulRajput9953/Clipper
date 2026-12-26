"""System status, job history, deletion, and finished-work cleanup checks."""

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app.api import routes
from backend.app.jobs import JobManager
from backend.app.pipeline.job_runner import _cleanup_finished_work
from backend.app.schemas import JobStage


def test_status_only_reports_secret_presence(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(
            storage_dir=tmp_path,
            low_disk_space_gb=10,
            gemini_api_key="not-returned-secret-value",
        ),
    )
    response = client.get("/api/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["gemini_key_present"] is True
    assert "not-returned-secret-value" not in response.text
    assert payload["free_disk_gb"] > 0


def test_history_lists_and_deletes_finished_job_files(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    storage = tmp_path / "storage"
    manager = JobManager(storage)
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(
            outputs_path=storage / "outputs",
            work_path=storage / "work",
            uploads_path=storage / "uploads",
        ),
    )
    job = manager.create_job(filename="sample.mp4", source_title="Sample video")
    manager.complete_job(job.job_id, [])
    for folder in (
        storage / "outputs" / job.job_id,
        storage / "work" / job.job_id,
        storage / "uploads" / job.job_id,
    ):
        folder.mkdir(parents=True)
        (folder / "sample.tmp").write_text("temporary", encoding="utf-8")

    history = client.get("/api/jobs/history")
    assert history.status_code == 200
    assert history.json()[0]["title"] == "Sample video"
    assert history.json()[0]["status"] == JobStage.COMPLETED.value
    deleted = client.delete(f"/api/jobs/{job.job_id}")
    assert deleted.status_code == 204
    assert manager.get_job(job.job_id) is None
    assert all(
        not path.exists()
        for path in (
            storage / "outputs" / job.job_id,
            storage / "work" / job.job_id,
            storage / "uploads" / job.job_id,
        )
    )


def test_finished_cleanup_preserves_rerender_inputs(tmp_path: Path) -> None:
    work = tmp_path / "job"
    render = work / "render" / "01"
    render.mkdir(parents=True)
    for relative in (
        "transcript.json",
        "moments.json",
        "glossary.json",
        "scratch.wav",
        "render/01/captions.json",
        "render/01/captions.original.json",
        "render/01/layout.mp4",
        "render/01/render-pass.ass",
    ):
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("data", encoding="utf-8")

    _cleanup_finished_work(work)

    assert (work / "transcript.json").is_file()
    assert (work / "moments.json").is_file()
    assert (work / "glossary.json").is_file()
    assert (render / "captions.json").is_file()
    assert (render / "captions.original.json").is_file()
    assert (render / "layout.mp4").is_file()
    assert not (work / "scratch.wav").exists()
    assert not (render / "render-pass.ass").exists()
