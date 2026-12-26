"""Gemini-assisted per-clip captions with timestamp alignment and local caching."""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path
from uuid import uuid4

from google.genai import types
from pydantic import BaseModel, Field, ValidationError, model_validator

from backend.app.config import get_settings
from backend.app.llm.provider import LLMProvider, call_llm_json
from backend.app.pipeline.languages import language_name, uses_hinglish_flow
from backend.app.pipeline.transcribe import compute_file_hash
from backend.app.schemas import Transcript, Word

logger = logging.getLogger(__name__)
GLOSSARY_PROMPT_VERSION = "localized-glossary-v2"
CAPTION_PROMPT_VERSION = "localized-audio-v2"


class Glossary(BaseModel):
    """Video topic and names that should be spelled consistently in captions."""

    topic: str = Field(default="", max_length=200)
    terms: list[str] = Field(default_factory=list, max_length=100)


class GlossaryCache(BaseModel):
    """Validated glossary together with the transcript/model cache identity."""

    transcript_hash: str
    model: str
    prompt_version: str
    glossary: Glossary
    generated: bool = True


class CaptionPhrase(BaseModel):
    """One spoken phrase with clip-relative timing."""

    text: str
    start: float
    end: float
    unclear: bool

    @model_validator(mode="after")
    def _valid_range(self) -> CaptionPhrase:
        if not self.text.strip() or len(self.text) > 1000:
            raise ValueError("Caption phrase text must contain 1-1000 characters.")
        if (
            not math.isfinite(self.start)
            or not math.isfinite(self.end)
            or self.start < 0
            or self.end <= self.start
        ):
            raise ValueError("Caption phrase end must be after its start.")
        return self


class CaptionResponse(BaseModel):
    """Structured phrase-level transcription returned by Gemini."""

    lines: list[CaptionPhrase]

    @model_validator(mode="after")
    def _valid_lines(self) -> CaptionResponse:
        if not self.lines or len(self.lines) > 1000:
            raise ValueError("Caption response must contain 1-1000 phrase lines.")
        return self


class CaptionDocument(BaseModel):
    """Editable captions and cache metadata stored for one clip."""

    audio_hash: str
    model: str
    prompt_version: str
    glossary_hash: str
    lines: list[CaptionPhrase]
    words: list[Word]
    coverage_percent: float = Field(ge=0, le=100)
    elapsed_seconds: float = Field(ge=0)
    basic: bool = False
    fallback_reason: str | None = None


def _transcript_text(transcript: Transcript) -> str:
    return "\n".join(
        f"[{segment.start:.2f}-{segment.end:.2f}] {segment.text}" for segment in transcript.segments
    )


def _glossary_prompt(transcript: Transcript) -> str:
    language = language_name(transcript.language)
    output_instruction = (
        "The speech may mix Hindi and English. Preserve original Hindi and English spelling."
        if uses_hinglish_flow(transcript.language)
        else (
            f"The spoken language is {language}. Preserve names and terms in their original script."
        )
    )
    return (
        "Read the complete transcript and identify its main topic and proper nouns, "
        "people, places, products, communities, and specialized terms. Preserve their "
        f"original spelling when clear. {output_instruction} "
        "Return only the requested JSON schema.\n\n"
        f"Transcript:\n{_transcript_text(transcript)}"
    )


def load_or_create_glossary(
    transcript_path: Path,
    *,
    provider: LLMProvider | None = None,
) -> Glossary:
    """Load a matching per-job glossary or create one with a single text-only call."""
    transcript_bytes = transcript_path.read_bytes()
    transcript_hash = hashlib.sha256(transcript_bytes).hexdigest()
    model = get_settings().gemini_model
    cache_path = transcript_path.with_name("glossary.json")
    cached = load_cached_glossary(transcript_path)
    if cached is not None:
        return cached

    transcript = Transcript.model_validate_json(transcript_bytes)
    glossary = call_llm_json(
        _glossary_prompt(transcript),
        Glossary,
        provider=provider,
    )
    cache = GlossaryCache(
        transcript_hash=transcript_hash,
        model=model,
        prompt_version=GLOSSARY_PROMPT_VERSION,
        glossary=glossary,
    )
    _write_json_atomic(cache_path, cache.model_dump(mode="json"))
    return glossary


def load_cached_glossary(transcript_path: Path) -> Glossary | None:
    """Load a successful glossary cache without making an LLM request."""
    cache_path = transcript_path.with_name("glossary.json")
    if not cache_path.is_file():
        return None
    try:
        cached = GlossaryCache.model_validate_json(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as exc:
        logger.warning("Ignoring invalid glossary cache (%s).", type(exc).__name__)
        return None
    if (
        not cached.generated
        or cached.transcript_hash != compute_file_hash(transcript_path)
        or cached.model != get_settings().gemini_model
        or cached.prompt_version != GLOSSARY_PROMPT_VERSION
    ):
        return None
    return cached.glossary


def save_glossary_fallback(transcript_path: Path) -> Glossary:
    """Persist an empty glossary after the configured LLM retries are exhausted."""
    transcript_hash = compute_file_hash(transcript_path)
    cache = GlossaryCache(
        transcript_hash=transcript_hash,
        model=get_settings().gemini_model,
        prompt_version=GLOSSARY_PROMPT_VERSION,
        glossary=Glossary(),
        generated=False,
    )
    _write_json_atomic(transcript_path.with_name("glossary.json"), cache.model_dump(mode="json"))
    return cache.glossary


def whisper_words_for_window(
    transcript: Transcript,
    clip_start: float,
    clip_duration: float,
) -> list[Word]:
    """Return original Whisper words intersecting a clip, shifted to clip-relative time."""
    clip_end = clip_start + clip_duration
    words: list[Word] = []
    for segment in transcript.segments:
        for word in segment.words:
            if word.end <= clip_start or word.start >= clip_end:
                continue
            start = max(0.0, word.start - clip_start)
            end = min(clip_duration, word.end - clip_start)
            if end > start:
                words.append(word.model_copy(update={"start": start, "end": end}))
    return sorted(words, key=lambda word: (word.start, word.end))


def _normalized_word(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def _match_words(
    whisper_words: list[Word],
    caption_tokens: list[str],
) -> dict[int, int]:
    """Align exact words and fuzzy replacements without reusing Whisper timestamps."""
    source = [_normalized_word(word.text) for word in whisper_words]
    target = [_normalized_word(token) for token in caption_tokens]
    matcher = difflib.SequenceMatcher(a=source, b=target, autojunk=False)
    matched: dict[int, int] = {}
    for operation, source_start, source_end, target_start, target_end in matcher.get_opcodes():
        if operation == "equal":
            matched.update(
                (target_index, source_index)
                for source_index, target_index in zip(
                    range(source_start, source_end),
                    range(target_start, target_end),
                    strict=True,
                )
                if target[target_index]
            )
        elif operation == "replace":
            unused_sources = set(range(source_start, source_end))
            for target_index in range(target_start, target_end):
                if not target[target_index] or not unused_sources:
                    continue
                best_index = max(
                    unused_sources,
                    key=lambda source_index: difflib.SequenceMatcher(
                        a=source[source_index],
                        b=target[target_index],
                        autojunk=False,
                    ).ratio(),
                )
                similarity = difflib.SequenceMatcher(
                    a=source[best_index],
                    b=target[target_index],
                    autojunk=False,
                ).ratio()
                if similarity >= 0.75:
                    matched[target_index] = best_index
                    unused_sources.remove(best_index)
    return matched


def _spread_words(
    tokens: list[str],
    indexes: range,
    start: float,
    end: float,
) -> list[Word]:
    """Spread unmatched words by character count across an available phrase gap."""
    if not tokens or end <= start:
        return []
    lengths = [max(1, len(_normalized_word(tokens[index]))) for index in indexes]
    total_length = sum(lengths)
    cursor = start
    words: list[Word] = []
    for offset, index in enumerate(indexes):
        next_time = (
            end
            if offset == len(lengths) - 1
            else cursor + (end - start) * lengths[offset] / total_length
        )
        if next_time > cursor:
            words.append(
                Word(
                    text=tokens[index],
                    start=round(cursor, 3),
                    end=round(next_time, 3),
                )
            )
        cursor = next_time
    return words


def align_caption_words(
    lines: list[CaptionPhrase],
    whisper_words: list[Word],
    clip_duration: float,
) -> list[Word]:
    """Keep Whisper times for fuzzy matches and spread unmatched words in phrase gaps."""
    if clip_duration <= 0:
        raise ValueError("Clip duration must be positive.")
    tokens_by_line = [line.text.split() for line in lines]
    tokens = [token for line_tokens in tokens_by_line for token in line_tokens]
    matches = _match_words(whisper_words, tokens)
    result: list[Word] = []
    token_offset = 0
    previous_line_end = 0.0
    for line, line_tokens in zip(lines, tokens_by_line, strict=True):
        phrase_start = max(previous_line_end, 0.0, min(line.start, clip_duration))
        phrase_end = min(clip_duration, max(phrase_start, line.end))
        token_count = len(line_tokens)
        if token_count == 0 or phrase_end <= phrase_start:
            token_offset += token_count
            continue
        local_matches: list[tuple[int, float, float, int]] = []
        previous_anchor_end = phrase_start
        for local_index in range(token_count):
            source_index = matches.get(token_offset + local_index)
            if source_index is None:
                continue
            source_word = whisper_words[source_index]
            start = max(phrase_start, previous_anchor_end, source_word.start)
            end = min(phrase_end, source_word.end, clip_duration)
            if end > start:
                local_matches.append((local_index, start, end, source_index))
                previous_anchor_end = end

        line_words: list[Word] = []
        cursor = phrase_start
        token_cursor = 0
        for local_index, start, end, source_index in local_matches:
            line_words.extend(
                _spread_words(line_tokens, range(token_cursor, local_index), cursor, start)
            )
            source_word = whisper_words[source_index]
            line_words.append(
                Word(
                    text=line_tokens[local_index],
                    start=round(max(cursor, start), 3),
                    end=round(min(clip_duration, end), 3),
                    probability=source_word.probability,
                )
            )
            cursor = end
            token_cursor = local_index + 1
        line_words.extend(
            _spread_words(line_tokens, range(token_cursor, token_count), cursor, phrase_end)
        )
        result.extend(word for word in line_words if word.end > word.start)
        if line_words:
            previous_line_end = line_words[-1].end
        token_offset += token_count

    ordered = sorted(result, key=lambda word: (word.start, word.end))
    previous_end = 0.0
    non_overlapping: list[Word] = []
    for word in ordered:
        start = max(previous_end, 0.0, min(word.start, clip_duration))
        end = min(clip_duration, max(start, word.end))
        if end > start:
            non_overlapping.append(word.model_copy(update={"start": start, "end": end}))
            previous_end = end
    return non_overlapping


def _merged_intervals(words: list[Word], clip_duration: float) -> list[tuple[float, float]]:
    intervals = sorted(
        (
            max(0.0, word.start),
            min(clip_duration, word.end),
        )
        for word in words
        if word.end > word.start and word.start < clip_duration and word.end > 0
    )
    merged: list[tuple[float, float]] = []
    for start, end in intervals:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def caption_coverage_percent(
    speech_words: list[Word],
    caption_words: list[Word],
    clip_duration: float,
) -> float:
    """Measure how much of Whisper-detected speech has a caption on screen."""
    speech = _merged_intervals(speech_words, clip_duration)
    captions = _merged_intervals(caption_words, clip_duration)
    speech_seconds = sum(end - start for start, end in speech)
    if speech_seconds <= 0:
        return 0.0
    caption_index = 0
    covered = 0.0
    for speech_start, speech_end in speech:
        while caption_index < len(captions) and captions[caption_index][1] <= speech_start:
            caption_index += 1
        index = caption_index
        while index < len(captions) and captions[index][0] < speech_end:
            caption_start, caption_end = captions[index]
            covered += max(0.0, min(speech_end, caption_end) - max(speech_start, caption_start))
            index += 1
    return round(min(100.0, covered / speech_seconds * 100), 1)


def _caption_prompt(
    *,
    clip_title: str,
    glossary: Glossary,
    whisper_words: list[Word],
    clip_duration: float,
    language: str = "en",
) -> str:
    reference = [
        {"text": word.text, "start": word.start, "end": word.end} for word in whisper_words
    ]
    if uses_hinglish_flow(language):
        language_instruction = (
            "Transcribe exactly what is spoken in the attached audio. Hindi and English may be "
            "mixed in one sentence. Write Hindi casually in Roman Hinglish and keep English "
            "words in normal English spelling; do not translate."
        )
    else:
        language_instruction = (
            f"Transcribe exactly what is spoken in {language_name(language)}. Use that language's "
            "native writing system and spelling. Do not romanize, translate, or rewrite the speech."
        )
    return (
        f"{language_instruction} Whisper reference words can be wrong or "
        "incomplete, so use the audio as the source of truth. Never invent unclear words: emit "
        'the literal text "unclear" and set unclear=true for an unintelligible phrase. '
        "Return phrase-level lines in spoken order with clip-relative start/end seconds, "
        "clamped to the clip. Do not include music or sound effects.\n\n"
        f"Clip title: {clip_title}\n"
        f"Clip duration: {clip_duration:.3f} seconds\n"
        f"Topic: {glossary.topic}\n"
        f"Names and terms: {json.dumps(glossary.terms, ensure_ascii=False)}\n"
        "Whisper reference (clip-relative seconds; may contain errors):\n"
        f"{json.dumps(reference, ensure_ascii=False)}"
    )


def _clamp_caption_lines(
    lines: list[CaptionPhrase],
    clip_duration: float,
) -> list[CaptionPhrase]:
    normalized: list[CaptionPhrase] = []
    previous_end = 0.0
    for line in lines:
        start = max(previous_end, 0.0, min(line.start, clip_duration))
        end = min(clip_duration, max(start, line.end))
        if end > start:
            normalized.append(line.model_copy(update={"start": start, "end": end}))
            previous_end = end
    return normalized


def compute_glossary_hash(glossary: Glossary) -> str:
    serialized = json.dumps(glossary.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.stem}-{uuid4().hex}.tmp")
    try:
        temporary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_caption_cache(
    cache_path: Path,
    *,
    audio_hash: str,
    model: str,
    glossary_hash: str,
) -> CaptionDocument | None:
    """Load only a caption file whose audio, model, and prompt cache key match."""
    if not cache_path.is_file():
        return None
    try:
        cached = CaptionDocument.model_validate_json(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as exc:
        logger.warning("Ignoring invalid caption cache (%s).", type(exc).__name__)
        return None
    if (
        cached.audio_hash != audio_hash
        or cached.model != model
        or cached.prompt_version != CAPTION_PROMPT_VERSION
        or cached.glossary_hash != glossary_hash
    ):
        return None
    return cached


def generate_caption_document(
    audio_path: Path,
    *,
    audio_hash: str,
    clip_title: str,
    clip_duration: float,
    whisper_words: list[Word],
    glossary: Glossary,
    cache_path: Path,
    language: str = "en",
    provider: LLMProvider | None = None,
    force: bool = False,
) -> CaptionDocument:
    """Create or reuse agent captions, returning validated editable phrase/word data."""
    settings = get_settings()
    model = settings.gemini_model
    glossary_hash = compute_glossary_hash(glossary)
    if not force:
        cached = load_caption_cache(
            cache_path,
            audio_hash=audio_hash,
            model=model,
            glossary_hash=glossary_hash,
        )
        if cached is not None:
            return cached
    prompt = _caption_prompt(
        clip_title=clip_title,
        glossary=glossary,
        whisper_words=whisper_words,
        clip_duration=clip_duration,
        language=language,
    )
    started = time.perf_counter()
    audio_part = types.Part.from_bytes(data=audio_path.read_bytes(), mime_type="audio/wav")
    response = call_llm_json([prompt, audio_part], CaptionResponse, provider=provider)
    if not response.lines:
        raise ValueError("Caption agent returned no phrase lines.")
    normalized_lines = [
        line.model_copy(update={"text": "unclear"}) if line.unclear else line
        for line in response.lines
    ]
    normalized_lines = _clamp_caption_lines(normalized_lines, clip_duration)
    if not normalized_lines:
        raise ValueError("Caption agent returned no lines inside the clip.")
    words = align_caption_words(normalized_lines, whisper_words, clip_duration)
    document = CaptionDocument(
        audio_hash=audio_hash,
        model=model,
        prompt_version=CAPTION_PROMPT_VERSION,
        glossary_hash=glossary_hash,
        lines=normalized_lines,
        words=words,
        coverage_percent=caption_coverage_percent(whisper_words, words, clip_duration),
        elapsed_seconds=time.perf_counter() - started,
    )
    _write_json_atomic(cache_path, document.model_dump(mode="json"))
    return document


def make_basic_caption_document(
    *,
    audio_hash: str,
    clip_duration: float,
    glossary: Glossary,
    roman_words: list[Word],
    speech_words: list[Word],
    model: str,
    fallback_reason: str,
    elapsed_seconds: float = 0.0,
) -> CaptionDocument:
    """Build the existing Whisper/Roman transcript fallback without another LLM call."""
    words = [
        word.model_copy(
            update={
                "start": max(0.0, min(word.start, clip_duration)),
                "end": max(0.0, min(word.end, clip_duration)),
            }
        )
        for word in roman_words
        if word.text.strip() and word.start < clip_duration and word.end > 0
    ]
    words = [word for word in words if word.end > word.start]
    words.sort(key=lambda word: (word.start, word.end))
    non_overlapping: list[Word] = []
    previous_end = 0.0
    for word in words:
        start = max(previous_end, word.start)
        end = max(start, word.end)
        if end > start:
            non_overlapping.append(word.model_copy(update={"start": start, "end": end}))
            previous_end = end
    lines = [
        CaptionPhrase(text=word.text, start=word.start, end=word.end, unclear=False)
        for word in non_overlapping
    ]
    return CaptionDocument(
        audio_hash=audio_hash,
        model=model,
        prompt_version=CAPTION_PROMPT_VERSION,
        glossary_hash=compute_glossary_hash(glossary),
        lines=lines,
        words=non_overlapping,
        coverage_percent=caption_coverage_percent(speech_words, non_overlapping, clip_duration),
        elapsed_seconds=elapsed_seconds,
        basic=True,
        fallback_reason=fallback_reason,
    )


def save_caption_document(cache_path: Path, document: CaptionDocument) -> None:
    """Persist an editable caption document atomically."""
    _write_json_atomic(cache_path, document.model_dump(mode="json"))


def apply_edited_caption_document(
    document: CaptionDocument,
    edited_lines: list[dict[str, object]],
    clip_duration: float,
) -> CaptionDocument:
    """Apply text edits while character-weighting word timings inside original windows."""
    new_lines: list[CaptionPhrase] = []
    new_words: list[Word] = []
    previous_end = 0.0
    for item in sorted(edited_lines, key=lambda value: float(value["start"])):
        original_start = max(0.0, float(item["original_start"]))
        original_end = min(clip_duration, float(item["original_end"]))
        start = max(original_start, float(item["start"]), previous_end)
        end = min(original_end, float(item["end"]), clip_duration)
        if end <= start:
            continue
        text = str(item["text"]).strip()
        if not text:
            continue
        pieces = text.split()
        if not pieces:
            continue
        new_lines.append(
            CaptionPhrase(
                text=text,
                start=start,
                end=end,
                unclear=bool(item.get("unclear", False)),
            )
        )
        weights = [max(1, len(piece)) for piece in pieces]
        total = sum(weights)
        cursor = start
        for index, (piece, _weight) in enumerate(zip(pieces, weights, strict=True)):
            fraction_end = (
                end
                if index == len(pieces) - 1
                else start + (end - start) * (sum(weights[: index + 1]) / total)
            )
            word_end = max(cursor, fraction_end)
            if word_end > end:
                word_end = end
            new_words.append(
                Word(
                    text=piece,
                    start=max(previous_end, cursor),
                    end=max(start, word_end),
                    probability=1.0,
                )
            )
            cursor = word_end
        previous_end = end
    if not new_lines:
        raise ValueError("At least one valid caption line is required.")
    return document.model_copy(update={"lines": new_lines, "words": new_words})
