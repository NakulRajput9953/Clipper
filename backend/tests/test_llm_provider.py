"""Tests for LLM retries, model fallbacks, and moment-step recovery.
All provider responses are fake; these tests never call Gemini.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from google.genai.errors import APIError, ClientError

from backend.app.api import routes
from backend.app.jobs import JobManager
from backend.app.llm import provider as provider_module
from backend.app.llm.provider import call_llm_json
from backend.app.pipeline import job_runner
from backend.app.pipeline.layouts import LayoutResult
from backend.app.schemas import (
    JobStage,
    Moment,
    MomentList,
    MomentScores,
    Segment,
    Transcript,
    Word,
)


class FakeLLMProvider:
    def __init__(self, outcomes: dict[str, list[object]]) -> None:
        self.outcomes = outcomes
        self.calls: list[str] = []

    def generate_json(
        self, model: str, prompt: str, response_schema: type[MomentList]
    ) -> MomentList:
        self.calls.append(model)
        outcome = self.outcomes[model].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return response_schema.model_validate(outcome)


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        gemini_model="main-model",
        gemini_fallback_models="fallback-model",
        gemini_api_key="not-used-by-fake-provider",
    )


def _busy_error(status: int = 503, retry_after: str | None = None) -> APIError:
    response = SimpleNamespace(headers={"Retry-After": retry_after} if retry_after else {})
    return APIError(status, {"error": {"message": "temporary", "status": "UNAVAILABLE"}}, response)


def _fake_result() -> MomentList:
    return MomentList(moments=[])


def _set_fast_retries(monkeypatch: pytest.MonkeyPatch) -> Mock:
    sleep = Mock()
    monkeypatch.setattr(provider_module.time, "sleep", sleep)
    monkeypatch.setattr(provider_module.random, "uniform", lambda low, _high: low)
    monkeypatch.setattr(provider_module, "get_settings", _settings)
    return sleep


def test_retries_two_503_responses_then_returns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider({"main-model": [_busy_error(), _busy_error(), _fake_result()]})
    progress: list[str] = []

    result = call_llm_json(
        "prompt",
        MomentList,
        provider=fake,
        progress_callback=progress.append,
    )

    assert result == _fake_result()
    assert fake.calls == ["main-model"] * 3
    assert [call.args[0] for call in sleep.call_args_list] == [1.6, 4.0]
    assert any("attempt 3 of 6" in message for message in progress)


def test_falls_back_after_six_transient_failures_on_primary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider(
        {
            "main-model": [_busy_error() for _ in range(6)],
            "fallback-model": [_fake_result()],
        }
    )

    result = call_llm_json("prompt", MomentList, provider=fake)

    assert result == _fake_result()
    assert fake.calls == ["main-model"] * 6 + ["fallback-model"]


def test_permanent_request_error_is_not_retried_or_fallen_back_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_fast_retries(monkeypatch)
    permanent_error = ClientError(
        400, {"error": {"message": "invalid request", "status": "INVALID_ARGUMENT"}}
    )
    fake = FakeLLMProvider({"main-model": [permanent_error]})

    with pytest.raises(ClientError):
        call_llm_json("prompt", MomentList, provider=fake)

    assert fake.calls == ["main-model"]


def test_invalid_api_key_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider(
        {"main-model": [ClientError(403, {"error": {"message": "API key rejected"}})]}
    )

    with pytest.raises(provider_module.LLMAuthError):
        call_llm_json("prompt", MomentList, provider=fake)

    assert fake.calls == ["main-model"]


def test_network_timeout_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider({"main-model": [TimeoutError("timed out"), _fake_result()]})

    call_llm_json("prompt", MomentList, provider=fake)

    assert fake.calls == ["main-model", "main-model"]
    assert sleep.call_count == 1


def test_logs_model_that_returns_a_valid_response(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider({"main-model": [_fake_result()]})

    with caplog.at_level("INFO", logger="backend.app.llm.provider"):
        call_llm_json("prompt", MomentList, provider=fake)

    assert "LLM response received from model main-model" in caplog.text


def test_retry_after_is_used_as_the_minimum_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider({"main-model": [_busy_error(429, "17"), _fake_result()]})

    call_llm_json("prompt", MomentList, provider=fake)

    assert sleep.call_args_list[0].args == (17.0,)


def test_all_models_failing_can_resume_from_saved_transcript(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_fast_retries(monkeypatch)
    fake = FakeLLMProvider(
        {
            "main-model": [_busy_error() for _ in range(6)],
            "fallback-model": [_busy_error(429) for _ in range(6)],
        }
    )
    storage_dir = tmp_path / "storage"
    manager = JobManager(storage_dir)
    video_path = tmp_path / "input.mp4"
    video_path.write_bytes(b"test video")
    job = manager.create_job(filename="test.mp4", input_path=str(video_path))
    manager.update_stage(job.job_id, JobStage.SELECTING_MOMENTS, 2, 55, "Picking moments")

    work_dir = tmp_path / "work"
    transcript_path = work_dir / job.job_id / "transcript.json"
    transcript_path.parent.mkdir(parents=True)
    transcript = Transcript(
        language="en",
        duration=60,
        segments=[
            Segment(
                id=0,
                text="Saved transcript",
                start=0,
                end=40,
                words=[Word(text="Saved", start=0, end=1)],
            )
        ],
    )
    transcript_path.write_text(transcript.model_dump_json(), encoding="utf-8")
    output_dir = tmp_path / "outputs"
    monkeypatch.setattr(routes, "job_manager", manager)
    monkeypatch.setattr(job_runner, "job_manager", manager)
    monkeypatch.setattr(
        routes,
        "settings",
        SimpleNamespace(work_path=work_dir, outputs_path=output_dir),
    )
    monkeypatch.setattr(
        job_runner,
        "settings",
        SimpleNamespace(
            work_path=work_dir,
            outputs_path=output_dir,
            clip_padding_seconds=0.2,
            gemini_model="test-model",
        ),
    )

    transcribe = Mock(side_effect=AssertionError("retry must not transcribe again"))
    monkeypatch.setattr(job_runner, "transcribe_video", transcribe)
    selected_transcripts: list[Transcript] = []

    def failing_select(
        _transcript: Transcript,
        *,
        progress_callback: Callable[[float, str], None] | None = None,
        **_kwargs: object,
    ) -> list[Moment]:
        if progress_callback:
            progress_callback(5, "Picking moments")
        return call_llm_json("prompt", MomentList, provider=fake).moments

    monkeypatch.setattr(job_runner, "select_moments", failing_select)
    asyncio.run(routes._run_job(job.job_id, video_path, resume_from_moments=True))
    failed_snapshot = manager.get_snapshot(job.job_id)
    assert failed_snapshot is not None
    assert failed_snapshot[0].status == JobStage.FAILED
    assert failed_snapshot[1]["failed_stage"] == JobStage.SELECTING_MOMENTS.value
    assert "transcript is saved" in (failed_snapshot[0].error or "")
    assert len(fake.calls) == 12

    def fake_select(
        cached_transcript: Transcript, *, output_dir: Path, **_kwargs: object
    ) -> list[Moment]:
        selected_transcripts.append(cached_transcript)
        return [
            Moment(
                start=0,
                end=40,
                title="Saved moment",
                hook="The opening",
                reason="A good excerpt",
                scores=MomentScores(
                    hook_strength=8,
                    self_contained=8,
                    emotion=7,
                    overall=8,
                ),
            )
        ]

    monkeypatch.setattr(job_runner, "select_moments", fake_select)

    def fake_cut(_video: Path, moment: Moment, clip_path: Path, **_kwargs: object) -> Path:
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"clip")
        return clip_path

    def fake_render(**kwargs: object) -> LayoutResult:
        target = kwargs["final_path"]
        assert isinstance(target, Path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"captioned clip")
        return LayoutResult(output_path=target, template="fit_blur", reason="Fake layout")

    monkeypatch.setattr(job_runner, "cut_clip", fake_cut)
    monkeypatch.setattr(job_runner.reframe, "_probe", lambda _path: {"format": {"duration": 60}})
    monkeypatch.setattr(job_runner, "_render_clip_pipeline", fake_render)

    scheduled_jobs: list[Coroutine[Any, Any, None]] = []
    route_asyncio = SimpleNamespace(
        create_task=scheduled_jobs.append,
        Lock=asyncio.Lock,
        to_thread=asyncio.to_thread,
    )
    monkeypatch.setattr(routes, "asyncio", route_asyncio)

    response = client.post(f"/api/jobs/{job.job_id}/retry-from-moments")

    assert response.status_code == 202
    assert response.json() == {"job_id": job.job_id}
    assert len(scheduled_jobs) == 1
    asyncio.run(scheduled_jobs[0])
    status_response = client.get(f"/api/jobs/{job.job_id}")

    assert status_response.json()["status"] == "completed", status_response.json()
    assert transcribe.call_count == 0
    assert selected_transcripts == [transcript]
    saved_data = manager.get_data(job.job_id)
    assert saved_data is not None
    assert saved_data["clips"][0]["cut_seconds"] >= 0
    assert saved_data["clips"][0]["render_seconds"] >= 0
