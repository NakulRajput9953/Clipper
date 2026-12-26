"""Tests for 1-to-1 Hinglish transcript romanization and caching."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from backend.app.pipeline.romanize import (
    RomanTranscript,
    load_or_create_roman_transcript,
    print_comparison,
    romanize_transcript,
)
from backend.app.schemas import Segment, Transcript, Word

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class FakeLLM:
    """Return configured mappings or fail without contacting a real provider."""

    def __init__(
        self,
        roman_words: dict[str, str] | None = None,
        *,
        fail: bool = False,
        wrong_index: bool = False,
    ) -> None:
        self.roman_words = roman_words or {}
        self.fail = fail
        self.wrong_index = wrong_index
        self.calls = 0
        self.last_model: str | None = None

    def generate_json(self, model: str, prompt: str, response_schema: type[_ModelT]) -> _ModelT:
        self.calls += 1
        self.last_model = model
        if self.fail:
            raise RuntimeError("fake provider failure")
        payload = json.loads(prompt.split("Input words:\n", maxsplit=1)[1])
        response = {
            "words": [
                {
                    "index": item["index"] + int(self.wrong_index and position == 0),
                    "original": item["word"],
                    "roman": self.roman_words.get(item["word"], item["word"]),
                }
                for position, item in enumerate(payload)
            ]
        }
        return response_schema.model_validate(response)


def _transcript() -> Transcript:
    return Transcript(
        language="hi",
        duration=2.0,
        segments=[
            Segment(
                id=0,
                text="क्या है नहीं hello",
                start=0.0,
                end=2.0,
                words=[
                    Word(text="क्या", start=0.1, end=0.4, probability=0.9),
                    Word(text="है", start=0.5, end=0.7, probability=0.8),
                    Word(text="नहीं", start=0.8, end=1.2, probability=0.95),
                    Word(text="hello", start=1.3, end=1.8, probability=0.99),
                ],
            )
        ],
    )


def test_roman_mapping_keeps_one_to_one_words_and_timestamps() -> None:
    fake = FakeLLM({"क्या": "kya", "है": "hai", "नहीं": "nahi", "hello": "wrong"})
    roman = romanize_transcript(_transcript(), provider=fake)

    words = roman.segments[0].words
    assert [word.text for word in words] == ["kya", "hai", "nahi", "hello"]
    assert [word.original_text for word in words] == ["क्या", "है", "नहीं", "hello"]
    assert [(word.start, word.end) for word in words] == [
        (0.1, 0.4),
        (0.5, 0.7),
        (0.8, 1.2),
        (1.3, 1.8),
    ]
    assert len(words) == 4
    assert fake.calls == 1
    assert fake.last_model


def test_failed_romanization_falls_back_to_original_words() -> None:
    fake = FakeLLM(fail=True)
    roman = romanize_transcript(_transcript(), provider=fake)

    assert [word.text for word in roman.segments[0].words] == [
        "क्या",
        "है",
        "नहीं",
        "hello",
    ]
    assert [(word.start, word.end) for word in roman.segments[0].words] == [
        (0.1, 0.4),
        (0.5, 0.7),
        (0.8, 1.2),
        (1.3, 1.8),
    ]


def test_invalid_one_to_one_mapping_falls_back_to_original_batch() -> None:
    fake = FakeLLM({"क्या": "kya", "है": "hai", "नहीं": "nahi"}, wrong_index=True)
    roman = romanize_transcript(_transcript(), provider=fake)

    assert [word.text for word in roman.segments[0].words] == [
        "क्या",
        "है",
        "नहीं",
        "hello",
    ]


def test_non_hinglish_devanagari_is_not_romanized() -> None:
    source = _transcript().model_copy(update={"language": "ru"})
    fake = FakeLLM({"à¤•à¥à¤¯à¤¾": "wrong"})

    roman = romanize_transcript(source, provider=fake)

    assert fake.calls == 0
    assert roman.segments[0].words[0].text == source.segments[0].words[0].text


def test_roman_transcript_cache_is_reused_and_comparison_is_capped(tmp_path: Path) -> None:
    transcript_path = tmp_path / "transcript.json"
    transcript_path.write_text(_transcript().model_dump_json(), encoding="utf-8")
    fake = FakeLLM({"क्या": "kya", "है": "hai", "नहीं": "nahi"})

    first = load_or_create_roman_transcript(transcript_path, provider=fake)
    cached = load_or_create_roman_transcript(transcript_path, provider=FakeLLM(fail=True))
    assert isinstance(cached, RomanTranscript)
    assert first == cached

    output = io.StringIO()
    print_comparison(cached, limit=2, stream=output)
    assert output.getvalue().count("\n") == 4
    assert (tmp_path / "transcript_roman.json").is_file()
