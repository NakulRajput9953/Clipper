"""Focused tests for caption glossary caching, audio requests, and timing alignment."""

from __future__ import annotations

from pathlib import Path

import pytest
from google.genai import types
from pydantic import BaseModel

from backend.app.pipeline.caption_agent import (
    CaptionPhrase,
    CaptionResponse,
    Glossary,
    _caption_prompt,
    _glossary_prompt,
    align_caption_words,
    apply_edited_caption_document,
    caption_coverage_percent,
    generate_caption_document,
    load_or_create_glossary,
    make_basic_caption_document,
)
from backend.app.pipeline.languages import LANGUAGE_NAMES, uses_hinglish_flow
from backend.app.schemas import Segment, Transcript, Word


class FakeProvider:
    def __init__(self, response: BaseModel) -> None:
        self.response = response
        self.calls: list[tuple[str, str | list[str | types.Part]]] = []

    def generate_json(
        self,
        model: str,
        prompt: str | list[str | types.Part],
        response_schema: type[BaseModel],
    ) -> BaseModel:
        self.calls.append((model, prompt))
        return response_schema.model_validate(self.response)


class UnexpectedCallProvider:
    def generate_json(
        self,
        model: str,
        prompt: str | list[str | types.Part],
        response_schema: type[BaseModel],
    ) -> BaseModel:
        raise AssertionError("A valid caption or glossary cache should avoid another LLM call.")


def test_glossary_is_one_text_call_and_reuses_job_cache(tmp_path: Path) -> None:
    transcript_path = tmp_path / "transcript.json"
    transcript_path.write_text(
        Transcript(
            language="hi",
            duration=3,
            segments=[Segment(id=0, text="Ravi plays Valorant", start=0, end=3)],
        ).model_dump_json(),
        encoding="utf-8",
    )
    provider = FakeProvider(Glossary(topic="Gaming", terms=["Ravi", "Valorant"]))

    glossary = load_or_create_glossary(transcript_path, provider=provider)
    cached = load_or_create_glossary(transcript_path, provider=UnexpectedCallProvider())

    assert glossary == cached
    assert len(provider.calls) == 1
    assert isinstance(provider.calls[0][1], str)
    assert (tmp_path / "glossary.json").is_file()


def test_caption_agent_sends_audio_and_reuses_matching_cache(tmp_path: Path) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"synthetic wav payload")
    cache_path = tmp_path / "captions.json"
    glossary = Glossary(topic="Gaming", terms=["Valorant"])
    whisper_words = [
        Word(text="hello", start=0.1, end=0.3),
        Word(text="guys", start=0.4, end=0.6),
    ]
    provider = FakeProvider(
        CaptionResponse(
            lines=[CaptionPhrase(text="Hello guyz welcome", start=0, end=1, unclear=False)]
        )
    )

    document = generate_caption_document(
        audio_path,
        audio_hash="audio-hash",
        clip_title="Game clip",
        clip_duration=1,
        whisper_words=whisper_words,
        glossary=glossary,
        cache_path=cache_path,
        provider=provider,
    )
    cached = generate_caption_document(
        audio_path,
        audio_hash="audio-hash",
        clip_title="Game clip",
        clip_duration=1,
        whisper_words=whisper_words,
        glossary=glossary,
        cache_path=cache_path,
        provider=UnexpectedCallProvider(),
    )

    assert len(provider.calls) == 1
    model, contents = provider.calls[0]
    assert model
    assert isinstance(contents, list)
    assert "Game clip" in contents[0]
    assert "Valorant" in contents[0]
    assert isinstance(contents[1], types.Part)
    assert document == cached
    assert [word.text for word in document.words] == ["Hello", "guyz", "welcome"]
    assert document.words[1].start == 0.4
    assert document.words[1].end == 0.6
    assert document.words[-1].end <= 1


def test_russian_caption_and_glossary_prompts_keep_native_script() -> None:
    transcript = Transcript(
        language="ru",
        duration=2,
        segments=[Segment(id=0, text="Привет, как дела?", start=0, end=2)],
    )
    glossary_prompt = _glossary_prompt(transcript)
    caption_prompt = _caption_prompt(
        clip_title="Тест",
        glossary=Glossary(topic="Разговор"),
        whisper_words=[Word(text="Привет", start=0, end=0.5)],
        clip_duration=2,
        language=transcript.language,
    )

    assert "spoken language is Russian" in glossary_prompt
    assert "original script" in glossary_prompt
    assert "Transcribe exactly what is spoken in Russian" in caption_prompt
    assert "Do not romanize" in caption_prompt
    assert "Привет" in glossary_prompt and "Привет" in caption_prompt


def test_language_names_cover_every_faster_whisper_language() -> None:
    from faster_whisper.tokenizer import _LANGUAGE_CODES

    assert set(_LANGUAGE_CODES) <= LANGUAGE_NAMES.keys()
    assert uses_hinglish_flow("en", "Hello कैसे हो")
    assert not uses_hinglish_flow("ru", "Привет")


def test_alignment_spreads_unmatched_words_without_overlaps() -> None:
    words = align_caption_words(
        [
            CaptionPhrase(text="one very long word", start=0, end=1, unclear=False),
            CaptionPhrase(text="next", start=0.8, end=2, unclear=False),
        ],
        [Word(text="one", start=0.1, end=0.3)],
        clip_duration=1.5,
    )

    assert words[0].start == 0.1
    assert words[0].end == 0.3
    assert all(0 <= word.start < word.end <= 1.5 for word in words)
    assert all(left.end <= right.start for left, right in zip(words, words[1:], strict=False))


def test_caption_coverage_uses_whisper_speech_intervals() -> None:
    speech = [Word(text="a", start=0, end=1), Word(text="b", start=2, end=3)]
    captions = [Word(text="a", start=0, end=0.5)]

    assert caption_coverage_percent(speech, captions, 3) == 25.0


def test_basic_fallback_is_marked_and_uses_roman_whisper_timing() -> None:
    speech_words = [Word(text="hello", start=0, end=1), Word(text="world", start=1, end=2)]
    document = make_basic_caption_document(
        audio_hash="audio",
        clip_duration=2,
        glossary=Glossary(),
        roman_words=speech_words,
        speech_words=speech_words,
        model="configured-model",
        fallback_reason="LLMNetworkError",
    )

    assert document.basic
    assert document.fallback_reason == "LLMNetworkError"
    assert document.coverage_percent == 100
    assert [word.text for word in document.words] == ["hello", "world"]


def test_caption_phrase_rejects_invalid_timing_and_empty_text() -> None:
    with pytest.raises(ValueError, match="end must be after its start"):
        CaptionPhrase(text="hello", start=1, end=1, unclear=False)
    with pytest.raises(ValueError, match="1-1000 characters"):
        CaptionPhrase(text=" ", start=0, end=1, unclear=False)


def test_edited_caption_text_is_character_weighted_and_non_overlapping() -> None:
    source_words = [Word(text="hello", start=0.0, end=1.0)]
    document = make_basic_caption_document(
        audio_hash="audio",
        clip_duration=5,
        glossary=Glossary(),
        roman_words=source_words,
        speech_words=source_words,
        model="configured-model",
        fallback_reason="Test",
    )
    edited = apply_edited_caption_document(
        document,
        [
            {
                "text": "helloooo  भाई",
                "start": 0.2,
                "end": 1.0,
                "original_start": 0.0,
                "original_end": 1.0,
                "unclear": False,
            }
        ],
        5,
    )
    assert edited.lines[0].text == "helloooo  भाई"
    assert edited.words[0].start == 0.2
    assert edited.words[-1].end == 1.0
    assert edited.words[0].end <= edited.words[-1].start
