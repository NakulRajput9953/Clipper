"""Romanize transcript words while preserving their original timing."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, Field

from backend.app.llm.provider import LLMProvider, call_llm_json
from backend.app.pipeline.languages import uses_hinglish_flow
from backend.app.schemas import Transcript, Word

logger = logging.getLogger(__name__)
_BATCH_SIZE = 60


class WordMapping(BaseModel):
    """One indexed source word and its casual Roman spelling."""

    index: int = Field(ge=0)
    original: str = Field(min_length=1)
    roman: str = Field(min_length=1)


class WordMappingResponse(BaseModel):
    """Structured LLM response for a batch of transcript words."""

    words: list[WordMapping]


class RomanWord(Word):
    """A transcript word with Roman text and its unchanged source spelling."""

    original_text: str


class RomanSegment(BaseModel):
    """A transcript segment containing the original and Roman word sequence."""

    id: int
    original_text: str
    text: str
    start: float
    end: float
    words: list[RomanWord] = Field(default_factory=list)


class RomanTranscript(BaseModel):
    """Romanized transcript cached beside the original transcript."""

    language: str
    duration: float
    source_hash: str
    segments: list[RomanSegment] = Field(default_factory=list)


def _contains_devanagari(text: str) -> bool:
    return any("\u0900" <= character <= "\u097f" for character in text)


def _mapping_prompt(words: list[tuple[int, str]]) -> str:
    payload = [{"index": index, "word": word} for index, word in words]
    return (
        "Romanize each Hindi word into casual Hinglish in Latin letters, as people type "
        "online (for example: kya, hai, nahi). Keep English and already-Roman words exactly "
        "unchanged. Return one entry for every input word, in the same order, using the exact "
        "index and original spelling. Do not combine, split, omit, or reorder words. "
        "Return only the requested JSON schema.\n\nInput words:\n"
        f"{json.dumps(payload, ensure_ascii=False)}"
    )


def _validated_mapping(
    response: WordMappingResponse, expected: list[tuple[int, str]]
) -> dict[int, str]:
    if len(response.words) != len(expected):
        raise ValueError("The LLM returned a different number of words.")
    mapping: dict[int, str] = {}
    for actual, (index, original) in zip(response.words, expected, strict=True):
        if actual.index != index or actual.original != original:
            raise ValueError("The LLM changed the word order or source spelling.")
        if _contains_devanagari(actual.roman):
            raise ValueError("The LLM left Devanagari text in the Roman mapping.")
        mapping[index] = actual.roman
    return mapping


def romanize_transcript(
    transcript: Transcript,
    *,
    source_hash: str = "",
    provider: LLMProvider | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> RomanTranscript:
    """Romanize Hindi words and preserve word count, order, and timestamps.

    If a request or its mapping is invalid, the affected batch keeps its original
    text; successful batches and all timestamps remain available.
    """
    source_words = [word for segment in transcript.segments for word in segment.words]
    roman_text = [word.text for word in source_words]
    batches: list[list[tuple[int, str]]] = []

    for start in range(0, len(source_words), _BATCH_SIZE):
        batch = [
            (index, source_words[index].text)
            for index in range(start, min(start + _BATCH_SIZE, len(source_words)))
        ]
        if uses_hinglish_flow(transcript.language) and any(
            _contains_devanagari(word) for _, word in batch
        ):
            batches.append(batch)

    for batch_number, batch in enumerate(batches, start=1):
        if progress_callback:
            progress_callback(f"Romanizing transcript words ({batch_number} of {len(batches)})")
        try:
            response = call_llm_json(
                _mapping_prompt(batch),
                WordMappingResponse,
                provider=provider,
            )
            mapping = _validated_mapping(response, batch)
        except Exception as exc:
            logger.warning(
                "Romanization batch %d failed (%s); original words will be kept.",
                batch_number,
                type(exc).__name__,
            )
            continue

        for index, original in batch:
            roman_text[index] = mapping[index] if _contains_devanagari(original) else original

    segments: list[RomanSegment] = []
    word_index = 0
    for segment in transcript.segments:
        roman_words: list[RomanWord] = []
        for word in segment.words:
            roman_words.append(
                RomanWord(
                    text=roman_text[word_index],
                    original_text=word.text,
                    start=word.start,
                    end=word.end,
                    probability=word.probability,
                )
            )
            word_index += 1
        segments.append(
            RomanSegment(
                id=segment.id,
                original_text=segment.text,
                text=" ".join(word.text for word in roman_words),
                start=segment.start,
                end=segment.end,
                words=roman_words,
            )
        )

    return RomanTranscript(
        language=transcript.language,
        duration=transcript.duration,
        source_hash=source_hash,
        segments=segments,
    )


def load_or_create_roman_transcript(
    transcript_path: Path,
    *,
    provider: LLMProvider | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> RomanTranscript:
    """Load a matching Roman transcript cache or create it without re-transcribing."""
    source_data = transcript_path.read_bytes()
    source_hash = hashlib.sha256(source_data).hexdigest()
    roman_path = transcript_path.with_name("transcript_roman.json")

    if roman_path.exists():
        try:
            cached = RomanTranscript.model_validate_json(roman_path.read_text(encoding="utf-8"))
            if cached.source_hash == source_hash:
                return cached
        except ValueError as exc:
            logger.warning("Ignoring invalid Roman transcript cache (%s).", type(exc).__name__)

    transcript = Transcript.model_validate_json(source_data)
    roman_transcript = romanize_transcript(
        transcript,
        source_hash=source_hash,
        provider=provider,
        progress_callback=progress_callback,
    )
    roman_path.write_text(roman_transcript.model_dump_json(indent=2), encoding="utf-8")
    return roman_transcript


def print_comparison(
    transcript: RomanTranscript,
    *,
    limit: int = 20,
    stream: TextIO | None = None,
) -> None:
    """Print original and Roman words side by side for a quick quality check."""
    output = stream or sys.stdout
    print(f"{'Original':<32} | Roman", file=output)
    print("-" * 58, file=output)
    words = [word for segment in transcript.segments for word in segment.words]
    for word in words[:limit]:
        print(f"{word.original_text:<32} | {word.text}", file=output)


def main() -> None:
    """Create/load the Roman cache and print the first 20 words for inspection."""
    parser = argparse.ArgumentParser(
        description="Create a cached Hinglish transcript and compare the first 20 words."
    )
    parser.add_argument("transcript_json", type=Path, help="Path to Stage 1 transcript.json")
    args = parser.parse_args()
    if not args.transcript_json.is_file():
        parser.error(f"Transcript not found: {args.transcript_json}")

    try:
        roman_transcript = load_or_create_roman_transcript(args.transcript_json)
    except Exception as exc:
        print(f"[ERROR] Could not create Roman transcript ({type(exc).__name__}).", file=sys.stderr)
        raise SystemExit(1) from exc
    print_comparison(roman_transcript)


if __name__ == "__main__":
    main()
