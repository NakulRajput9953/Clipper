"""Focused tests for Stage 5 job orchestration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.api import routes
from backend.app.jobs import JobManager
from backend.app.pipeline import job_runner
from backend.app.pipeline.caption_agent import CaptionDocument
from backend.app.pipeline.layouts import LayoutResult
from backend.app.pipeline.romanize import RomanTranscript
from backend.app.schemas import JobStage, Moment, MomentScores, RerenderRequest, Transcript, Word


def _moment(title: str, start: float) -> Moment:
    return Moment(
        start=start,
        end=start + 10,
        title=title,
        hook=f"Hook for {title}",
        reason="Test moment",
        scores=MomentScores(
            hook_strength=8,
            self_contained=8,
            emotion=8,
            overall=8,
        ),
    )


def _caption_document() -> CaptionDocument:
    word = Word(text="hello", start=0, end=0.5)
    return CaptionDocument(
        audio_hash="test",
        model="test-model",
        prompt_version="test",
        glossary_hash="test",
        lines=[],
        words=[word],
        coverage_percent=100,
        elapsed_seconds=0,
    )


@pytest.mark.parametrize(
    ("old_template", "new_template", "layout_exists", "expect_layout"),
    [
        ("auto", "auto", True, False),
        ("auto", "face_focus", True, True),
    ],
)
@pytest.mark.asyncio
async def test_rerender_updates_only_the_requested_clip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old_template: str,
    new_template: str,
    layout_exists: bool,
    expect_layout: bool,
) -> None:
    storage = tmp_path / "storage"
    manager = JobManager(storage)
    monkeypatch.setattr(job_runner, "job_manager", manager)
    monkeypatch.setattr(
        job_runner,
        "settings",
        SimpleNamespace(
            work_path=storage / "work",
            outputs_path=storage / "outputs",
            clip_padding_seconds=0.2,
            gemini_model="test-model",
        ),
    )

    job = manager.create_job(filename="test.mp4")
    work_dir = storage / "work" / job.job_id
    work_dir.mkdir(parents=True)
    (work_dir / "transcript.json").write_text(
        Transcript(language="en", duration=30).model_dump_json(), encoding="utf-8"
    )
    (work_dir / "moments.json").write_text(
        json.dumps(
            {"moments": [_moment("First", 1).model_dump(), _moment("Second", 15).model_dump()]}
        ),
        encoding="utf-8",
    )
    clips_dir = storage / "outputs" / job.job_id / "clips"
    clips_dir.mkdir(parents=True)
    for name in ("01_first.mp4", "02_second.mp4"):
        (clips_dir / name).write_bytes(b"horizontal")
    manager.set_clip_results(
        job.job_id,
        [
            {"title": "First", "filename": "01_first.mp4", "clip_status": "completed"},
            {
                "title": "Second",
                "filename": "02_second.mp4",
                "clip_status": "completed",
                "requested_template": old_template,
            },
        ],
    )
    layout_file = work_dir / "render" / "02" / "layout.mp4"
    if layout_exists:
        layout_file.parent.mkdir(parents=True)
        layout_file.write_bytes(b"saved layout")
        (layout_file.parent / "layout.json").write_text(
            json.dumps({"requested_template": old_template}), encoding="utf-8"
        )
    manager.complete_job(job.job_id, [])
    initial_data = manager.get_data(job.job_id)
    assert initial_data is not None
    original_first_clip = initial_data["clips"][0].copy()

    monkeypatch.setattr(
        job_runner,
        "load_or_create_roman_transcript",
        lambda path: RomanTranscript(language="en", duration=30, source_hash="test"),
    )
    monkeypatch.setattr(
        job_runner.reframe,
        "_probe",
        lambda _path: {"format": {"duration": "30"}},
    )
    monkeypatch.setattr(
        job_runner,
        "extract_audio",
        lambda _source, destination: destination.write_bytes(b"audio"),
    )
    monkeypatch.setattr(job_runner, "compute_file_hash", lambda _path: "audio-hash")
    monkeypatch.setattr(
        job_runner.caption_agent,
        "generate_caption_document",
        lambda *_args, **_kwargs: pytest.fail("Style/template rerender called the caption agent"),
    )

    render_kwargs: list[dict[str, object]] = []

    def render_one(**kwargs: object) -> LayoutResult:
        render_kwargs.append(kwargs)
        final_path = kwargs["final_path"]
        assert isinstance(final_path, Path)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        final_path.write_bytes(b"captioned second clip")
        return LayoutResult(
            output_path=final_path,
            template="fit_blur",
            reason="Test layout",
        )

    monkeypatch.setattr(job_runner, "_render_clip_pipeline", render_one)
    monkeypatch.setattr(job_runner, "cut_clip", lambda *_a, **_k: pytest.fail("cut reran"))
    monkeypatch.setattr(
        job_runner, "transcribe_video", lambda *_a, **_k: pytest.fail("transcribe reran")
    )
    assert manager.start_clip_rerender(job.job_id, 2)

    await job_runner.rerender_clip(
        job.job_id,
        2,
        RerenderRequest(template=new_template, caption_style="clean_minimal"),
    )

    updated = manager.get_data(job.job_id)
    assert updated is not None
    assert updated["clips"][0] == original_first_clip
    assert updated["clips"][1]["template"] == "fit_blur"
    assert updated["clips"][1]["requested_template"] == new_template
    assert updated["clips"][1]["caption_style"] == "clean_minimal"
    assert updated["clips"][1]["clip_status"] == "completed"
    assert updated["clips"][1]["rerender_status"] == "completed"
    assert updated["clips"][1]["render_seconds"] >= 0
    final_clip = storage / "outputs" / job.job_id / "vertical" / "02_second.mp4"
    assert final_clip.read_bytes() == b"captioned second clip"
    assert render_kwargs[0]["render_layout"] is expect_layout
    assert manager.get_job(job.job_id).status == JobStage.COMPLETED


def test_clip_rerender_status_endpoint_returns_per_clip_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(tmp_path / "storage")
    job = manager.create_job()
    manager.set_clip_results(
        job.job_id,
        [
            {
                "vertical_filename": "01.mp4",
                "rerender_status": "rendering",
                "rerender_percent": 40,
            }
        ],
    )
    monkeypatch.setattr(routes, "job_manager", manager)
    from backend.app.api.routes import get_clip_rerender_status

    response = asyncio.run(get_clip_rerender_status(job.job_id, 1))
    assert response["status"] == "rendering"
    assert response["percent"] == 40


def test_caption_only_pipeline_reuses_saved_layout_without_calling_layouters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    saved_layout = work_dir / "render" / "01" / "layout.mp4"
    saved_layout.parent.mkdir(parents=True)
    saved_layout.write_bytes(b"saved layout")
    (saved_layout.parent / "layout.json").write_text(
        json.dumps({"template": "face_focus", "reason": "Followed speaker", "warning": None}),
        encoding="utf-8",
    )
    source = tmp_path / "horizontal.mp4"
    source.write_bytes(b"horizontal")
    burned_inputs: list[Path] = []

    monkeypatch.setattr(job_runner.reframe, "_probe", lambda _path: {"format": {"duration": "5"}})
    monkeypatch.setattr(job_runner, "_valid_layout", lambda _path: True)

    def fake_ass(*_args: object, **_kwargs: object) -> None:
        ass_path = _args[1]
        assert isinstance(ass_path, Path)
        ass_path.write_text("captions", encoding="utf-8")

    def fake_burn(video: Path, _ass: Path, output: Path, **_kwargs: object) -> None:
        burned_inputs.append(video)
        output.write_bytes(b"new captioned video")

    monkeypatch.setattr(job_runner, "generate_ass_subtitle", fake_ass)
    monkeypatch.setattr(job_runner, "burn_subtitles", fake_burn)
    for name in ("auto", "face_focus", "fit_blur", "split_screen"):
        monkeypatch.setattr(
            job_runner,
            name,
            lambda *_args, **_kwargs: pytest.fail("layout reran for caption-only change"),
        )

    result = job_runner._render_clip_pipeline(
        job_id="job",
        clip_number=1,
        horizontal_path=source,
        final_path=tmp_path / "final.mp4",
        work_dir=work_dir,
        moment=_moment("Caption only", 0),
        caption_document=_caption_document(),
        template="face_focus",
        caption_style="clean_minimal",
        show_hook=False,
        render_layout=False,
    )

    assert result.template == "face_focus"
    assert burned_inputs == [saved_layout]
    assert (tmp_path / "final.mp4").read_bytes() == b"new captioned video"


@pytest.mark.parametrize("cache_state", ["missing", "empty", "corrupt"])
def test_invalid_layout_cache_is_regenerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_state: str
) -> None:
    work_dir = tmp_path / "work"
    cached = work_dir / "render" / "01" / "layout.mp4"
    cached.parent.mkdir(parents=True)
    if cache_state == "empty":
        cached.write_bytes(b"")
    elif cache_state == "corrupt":
        cached.write_bytes(b"not a video")
    source = tmp_path / "horizontal.mp4"
    source.write_bytes(b"horizontal")
    calls: list[Path] = []

    def valid(path: Path) -> bool:
        return path != cached or False

    def render(_source: Path, options: job_runner.LayoutOptions, _progress=None) -> LayoutResult:
        calls.append(options.output_path)
        options.output_path.write_bytes(b"regenerated layout")
        return LayoutResult(output_path=options.output_path, template="fit_blur", reason="Test")

    monkeypatch.setattr(job_runner, "_valid_layout", valid)
    monkeypatch.setattr(job_runner, "fit_blur", render)
    monkeypatch.setattr(job_runner.reframe, "_probe", lambda _path: {"format": {"duration": "5"}})
    monkeypatch.setattr(job_runner, "generate_ass_subtitle", lambda *_a, **_k: None)

    def fake_burn(video: Path, _ass: Path, output: Path, **_kwargs: object) -> None:
        assert video == cached
        output.write_bytes(b"captioned")

    monkeypatch.setattr(job_runner, "burn_subtitles", fake_burn)
    job_runner._render_clip_pipeline(
        job_id="job",
        clip_number=1,
        horizontal_path=source,
        final_path=tmp_path / "final.mp4",
        work_dir=work_dir,
        moment=_moment("Cache", 0),
        caption_document=_caption_document(),
        template="fit_blur",
        caption_style="clean_minimal",
        show_hook=False,
        render_layout=False,
    )

    assert len(calls) == 1
    assert cached.is_file() and cached.read_bytes() == b"regenerated layout"


def test_failed_caption_rerender_preserves_previous_final_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    source = tmp_path / "horizontal.mp4"
    source.write_bytes(b"horizontal")
    final_path = tmp_path / "vertical.mp4"
    final_path.write_bytes(b"previous good render")

    def fake_layout(
        _source: Path, options: job_runner.LayoutOptions, _progress=None
    ) -> LayoutResult:
        options.output_path.write_bytes(b"new clean layout")
        return LayoutResult(
            output_path=options.output_path, template="fit_blur", reason="Test layout"
        )

    def fake_ass(*_args: object, **_kwargs: object) -> None:
        ass_path = _args[1]
        assert isinstance(ass_path, Path)
        ass_path.write_text("captions", encoding="utf-8")

    monkeypatch.setattr(job_runner.reframe, "_probe", lambda _path: {"format": {"duration": "5"}})
    monkeypatch.setattr(job_runner, "_valid_layout", lambda _path: True)
    monkeypatch.setattr(job_runner, "fit_blur", fake_layout)
    monkeypatch.setattr(job_runner, "generate_ass_subtitle", fake_ass)

    def failed_burn(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("subtitle encoder failed")

    monkeypatch.setattr(job_runner, "burn_subtitles", failed_burn)
    with pytest.raises(job_runner.ClipProcessingError, match="subtitle encoder failed"):
        job_runner._render_clip_pipeline(
            job_id="job",
            clip_number=1,
            horizontal_path=source,
            final_path=final_path,
            work_dir=work_dir,
            moment=_moment("Safe replacement", 0),
            caption_document=_caption_document(),
            template="fit_blur",
            caption_style="clean_minimal",
            show_hook=False,
        )

    assert final_path.read_bytes() == b"previous good render"
