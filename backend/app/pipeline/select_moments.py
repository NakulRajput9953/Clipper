"""Stage 2: LLM-powered selection of the top 10 viral clip moments.

Reads a transcript.json produced by Stage 1, asks Gemini to suggest
~15 clip candidates per chunk, post-processes them (boundary snapping,
duration filtering, overlap rejection), ranks by overall score, and
returns/saves the best 10 as moments.json next to the transcript.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from backend.app.llm.prompts import (
    CANDIDATE_PROMPT_TEMPLATE,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
)
from backend.app.llm.provider import LLMAuthError, LLMQuotaError, call_llm_json
from backend.app.pipeline.languages import language_name
from backend.app.schemas import Moment, MomentList, Transcript, Word

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tuneable constants (all overridable via function args / .env later)
# ---------------------------------------------------------------------------

MIN_DURATION = 30.0  # seconds – hard minimum clip length
MAX_DURATION = 60.0  # seconds – hard maximum clip length
DURATION_TOLERANCE = 2.0  # allow clips up to this many seconds outside the limits
OVERLAP_THRESHOLD = 0.5  # fraction of shorter clip that may overlap a better one
N_CANDIDATES_PER_CHUNK = 15  # how many candidates to request per LLM call
CHUNK_TOKENS_APPROX = 6_000  # approx segment characters per chunk (conservative)


# ---------------------------------------------------------------------------
# Transcript formatting helpers
# ---------------------------------------------------------------------------


def _format_transcript_block(segments: list) -> str:
    """Format segments into the compact text block sent to the LLM."""
    lines = []
    for seg in segments:
        lines.append(f"[{seg.start:.2f}s - {seg.end:.2f}s]: {seg.text}")
    return "\n".join(lines)


def _chunk_transcript(transcript: Transcript, max_chars: int = CHUNK_TOKENS_APPROX) -> list[list]:
    """Split transcript segments into overlapping chunks that fit within max_chars.

    Adjacent chunks share ~20% of their segments so candidates near chunk
    boundaries are not missed.

    Args:
        transcript: Full transcript from Stage 1.
        max_chars: Approx max character count per chunk.

    Returns:
        List of segment lists (each list is one chunk).
    """
    all_segs = transcript.segments
    if not all_segs:
        return []

    chunks: list[list] = []
    current: list = []
    current_len = 0

    for seg in all_segs:
        seg_len = len(f"[{seg.start:.2f}s - {seg.end:.2f}s]: {seg.text}\n")
        if current and current_len + seg_len > max_chars:
            chunks.append(current)
            # overlap: carry last 20% of segments into next chunk
            overlap_count = max(1, len(current) // 5)
            current = current[-overlap_count:]
            current_len = sum(len(f"[{s.start:.2f}s - {s.end:.2f}s]: {s.text}\n") for s in current)
        current.append(seg)
        current_len += seg_len

    if current:
        chunks.append(current)

    return chunks


# ---------------------------------------------------------------------------
# Post-processing: word boundary snapping
# ---------------------------------------------------------------------------


def _all_words(transcript: Transcript) -> list[Word]:
    """Flatten all words from all segments into a single sorted list."""
    words = []
    for seg in transcript.segments:
        words.extend(seg.words)
    words.sort(key=lambda w: w.start)
    return words


def snap_to_word_boundary(
    ts: float,
    words: list[Word],
    *,
    snap_start: bool = True,
    max_snap_seconds: float = 3.0,
) -> float:
    """Return the nearest word boundary timestamp within max_snap_seconds.

    For start times we snap to the beginning of the nearest word.
    For end times we snap to the end of the nearest word.

    Args:
        ts: Original timestamp from the LLM.
        words: Sorted flat list of all Word objects.
        snap_start: True → snap to word.start, False → snap to word.end.
        max_snap_seconds: Maximum distance to snap; beyond this returns ts unchanged.

    Returns:
        Snapped timestamp, or original ts if no word is close enough.
    """
    if not words:
        return ts

    attr = "start" if snap_start else "end"
    best = min(words, key=lambda w: abs(getattr(w, attr) - ts))
    dist = abs(getattr(best, attr) - ts)
    if dist <= max_snap_seconds:
        return getattr(best, attr)
    return ts


# ---------------------------------------------------------------------------
# Post-processing: filtering and deduplication
# ---------------------------------------------------------------------------


def _duration_ok(moment: Moment, tolerance: float = DURATION_TOLERANCE) -> bool:
    lo = MIN_DURATION - tolerance
    hi = MAX_DURATION + tolerance
    return lo <= moment.duration <= hi


def _in_range(moment: Moment, duration: float) -> bool:
    return moment.start >= 0.0 and moment.end <= duration + 1.0


def _overlap_fraction(a: Moment, b: Moment) -> float:
    """Return what fraction of the shorter clip is overlapped by the longer."""
    overlap = max(0.0, min(a.end, b.end) - max(a.start, b.start))
    shorter = min(a.duration, b.duration)
    if shorter <= 0:
        return 0.0
    return overlap / shorter


def filter_and_rank(
    moments: list[Moment],
    transcript: Transcript,
    *,
    top_n: int = 10,
    words: list[Word] | None = None,
) -> list[Moment]:
    """Apply all post-processing rules and return the top_n moments.

    Steps:
    1. Snap start/end to real word boundaries.
    2. Remove clips with bad duration or out-of-range timestamps.
    3. Deduplicate (keep higher-scoring clip when two overlap too much).
    4. Sort by overall_score descending and return top_n.

    Args:
        moments: Raw candidates from the LLM(s).
        transcript: Original transcript (for duration + words).
        top_n: Maximum number of moments to return.
        words: Pre-flattened word list (optional optimisation).

    Returns:
        Filtered and ranked list of Moment objects (may be fewer than top_n).
    """
    all_w = words if words is not None else _all_words(transcript)
    total_duration = transcript.duration

    # Step 1: snap boundaries
    snapped: list[Moment] = []
    for m in moments:
        snapped_start = snap_to_word_boundary(m.start, all_w, snap_start=True)
        snapped_end = snap_to_word_boundary(m.end, all_w, snap_start=False)
        # Rebuild with snapped timestamps
        try:
            snapped.append(m.model_copy(update={"start": snapped_start, "end": snapped_end}))
        except Exception:
            snapped.append(m)

    # Step 2: duration + range filter
    valid = [m for m in snapped if _duration_ok(m) and _in_range(m, total_duration)]

    # Step 3: deduplicate overlapping clips (keep better score)
    valid.sort(key=lambda m: m.overall_score, reverse=True)
    kept: list[Moment] = []
    for candidate in valid:
        if all(_overlap_fraction(candidate, existing) < OVERLAP_THRESHOLD for existing in kept):
            kept.append(candidate)

    # Step 4: take top_n
    return kept[:top_n]


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


def _transcript_cache_key(transcript: Transcript, model: str, prompt_version: str) -> str:
    """Deterministic cache key for a (transcript, model, prompt_version) triple."""
    content = transcript.model_dump_json() + model + prompt_version
    return hashlib.sha256(content.encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Core pipeline function
# ---------------------------------------------------------------------------


def select_moments(
    transcript: Transcript,
    *,
    output_dir: Path | None = None,
    model_name: str | None = None,
    top_n: int = 10,
    n_candidates: int = N_CANDIDATES_PER_CHUNK,
    chunk_max_chars: int = CHUNK_TOKENS_APPROX,
    progress_callback: Callable[[float, str], None] | None = None,
) -> list[Moment]:
    """Select the best viral clip moments from a Stage 1 transcript.

    1. Formats the transcript (chunking if large).
    2. Calls the LLM for each chunk to get ~n_candidates candidates.
    3. Post-processes (snapping, filtering, dedup).
    4. Returns and saves the top_n moments as moments.json.

    Args:
        transcript: Validated Transcript from Stage 1.
        output_dir: Directory to save moments.json (also checks for cache here).
        model_name: Gemini model override (default: from .env GEMINI_MODEL).
        top_n: Number of moments to keep after filtering (default 10).
        n_candidates: Candidates requested per LLM chunk call (default 15).
        chunk_max_chars: Approx chars per chunk to avoid exceeding context.
        progress_callback: Optional (percent, message) callback for UI progress.

    Returns:
        Sorted list of Moment objects (best first by overall score).

    Raises:
        LLMAuthError: Bad or missing API key.
        LLMQuotaError: Rate limit / quota exhausted.
        LLMNetworkError: Transient API error.
        LLMParseError: Model returned invalid JSON.
    """
    from backend.app.config import get_settings

    settings = get_settings()
    target_model = model_name or settings.gemini_model

    def _cb(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _cb(2.0, "Checking cache...")

    # Check cache
    cache_key = _transcript_cache_key(transcript, target_model, PROMPT_VERSION)
    cache_path: Path | None = None
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
        cache_path = output_dir / "moments.json"
        if cache_path.exists():
            try:
                cached_data = json.loads(cache_path.read_text(encoding="utf-8"))
                if cached_data.get("_cache_key") == cache_key:
                    moments = [Moment.model_validate(m) for m in cached_data["moments"]]
                    _cb(100.0, f"Loaded {len(moments)} moments from cache.")
                    return moments
            except Exception as e:
                logger.warning("Could not load cached moments (will re-run): %s", e)

    _cb(5.0, "Chunking transcript...")
    words = _all_words(transcript)

    chunks = _chunk_transcript(transcript, max_chars=chunk_max_chars)
    if not chunks:
        logger.warning("Transcript has no segments; returning empty moment list.")
        return []

    n_chunks = len(chunks)
    logger.info("Processing %d chunk(s) for model %s", n_chunks, target_model)

    all_raw_moments: list[Moment] = []

    for chunk_idx, chunk_segs in enumerate(chunks):
        chunk_start_pct = 10.0 + (chunk_idx / n_chunks) * 70.0
        chunk_end_pct = 10.0 + ((chunk_idx + 1) / n_chunks) * 70.0
        _cb(
            chunk_start_pct,
            f"Calling Gemini for chunk {chunk_idx + 1}/{n_chunks} ({len(chunk_segs)} segments)...",
        )

        transcript_block = _format_transcript_block(chunk_segs)
        spoken_language = language_name(transcript.language)
        full_prompt = (
            SYSTEM_PROMPT + f"\n\nThe transcript's spoken language is {spoken_language}. "
            "Understand the dialogue in that language. Keep each moment's quoted hook in the "
            "spoken language; write titles and selection reasons in concise English for the UI."
            + "\n\n"
            + CANDIDATE_PROMPT_TEMPLATE.format(
                transcript_block=transcript_block,
                n_candidates=n_candidates,
            )
        )

        result: MomentList = call_llm_json(
            full_prompt,
            MomentList,
            model=target_model,
            progress_callback=lambda message, pct=chunk_start_pct: _cb(pct, message),
        )

        logger.info("Chunk %d returned %d candidates", chunk_idx + 1, len(result.moments))
        all_raw_moments.extend(result.moments)
        _cb(chunk_end_pct, f"Chunk {chunk_idx + 1}/{n_chunks} done.")

    _cb(82.0, f"Post-processing {len(all_raw_moments)} candidates...")

    final_moments = filter_and_rank(
        all_raw_moments,
        transcript,
        top_n=top_n,
        words=words,
    )

    if len(final_moments) < top_n:
        logger.warning(
            "Only %d valid moments found (requested %d). "
            "Video may be too short or lack diverse strong moments.",
            len(final_moments),
            top_n,
        )

    _cb(95.0, f"Saving {len(final_moments)} moments to moments.json...")

    if output_dir and cache_path:
        payload = {
            "_cache_key": cache_key,
            "_model": target_model,
            "_prompt_version": PROMPT_VERSION,
            "moments": [m.model_dump() for m in final_moments],
        }
        cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    _cb(100.0, f"Done. {len(final_moments)} moments selected.")
    return final_moments


# ---------------------------------------------------------------------------
# CLI helper
# ---------------------------------------------------------------------------


def _print_moments_table(moments: list[Moment]) -> None:
    """Print a human-readable ranked table of moments."""
    col_w = [4, 7, 7, 5, 6, 6, 6, 5, 40, 20]
    header = (
        f"{'Rank':>4}  {'Start':>7}  {'End':>7}  {'Dur':>5}  "
        f"{'Hook':>6}  {'Self':>6}  {'Emot':>6}  {'OVR':>5}  "
        f"{'Title':<40}  {'Reason':<20}"
    )
    sep = "-" * len(header)
    print(sep)
    print(header)
    print(sep)
    for rank, m in enumerate(moments, 1):
        s = m.scores
        title = m.title[:38] + ".." if len(m.title) > 40 else m.title
        reason = m.reason[:18] + ".." if len(m.reason) > 20 else m.reason
        print(
            f"{rank:>4}  {m.start:>7.2f}  {m.end:>7.2f}  {m.duration:>5.1f}  "
            f"{s.hook_strength:>6.1f}  {s.self_contained:>6.1f}  "
            f"{s.emotion:>6.1f}  {s.overall:>5.1f}  "
            f"{title:<40}  {reason:<20}"
        )
    print(sep)
    _ = col_w  # suppress unused warning


def main() -> None:
    """CLI runner: select_moments <transcript_json_path>."""
    parser = argparse.ArgumentParser(
        description="Stage 2: Select top moments from a Stage 1 transcript.json using Gemini."
    )
    parser.add_argument(
        "transcript_path",
        type=str,
        help="Path to transcript.json (e.g. storage/work/job_xxx/transcript.json)",
    )
    parser.add_argument("--model", type=str, default=None, help="Gemini model override")
    parser.add_argument(
        "--top-n", type=int, default=10, help="Number of moments to keep (default 10)"
    )
    parser.add_argument(
        "--candidates", type=int, default=N_CANDIDATES_PER_CHUNK, help="Candidates per chunk"
    )
    args = parser.parse_args()

    transcript_path = Path(args.transcript_path)
    if not transcript_path.exists():
        print(f"[ERROR] Transcript file not found: {transcript_path}")
        sys.exit(1)

    try:
        transcript = Transcript.model_validate_json(transcript_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[ERROR] Could not parse transcript.json: {exc}")
        sys.exit(1)

    output_dir = transcript_path.parent
    print("=" * 70)
    print(" Clipper Select Moments - Stage 2")
    print(f" Transcript: {transcript_path}")
    print(f" Duration:   {transcript.duration:.1f}s | Segments: {len(transcript.segments)}")
    print("=" * 70)

    start_wall = time.perf_counter()

    def on_progress(pct: float, msg: str) -> None:
        elapsed = time.perf_counter() - start_wall
        print(f"[{pct:5.1f}%] {msg} ({elapsed:.1f}s)", flush=True)

    try:
        moments = select_moments(
            transcript,
            output_dir=output_dir,
            model_name=args.model,
            top_n=args.top_n,
            n_candidates=args.candidates,
            progress_callback=on_progress,
        )
    except LLMAuthError as exc:
        print(f"\n[ERROR - Bad API Key] {exc}")
        sys.exit(1)
    except LLMQuotaError as exc:
        print(f"\n[ERROR - Quota] {exc}")
        sys.exit(1)
    except Exception as exc:
        print(f"\n[ERROR] {exc}")
        sys.exit(1)

    total_time = time.perf_counter() - start_wall
    print(f"\n Total time: {total_time:.2f}s\n")

    if not moments:
        print("[WARN] No valid moments found.")
        sys.exit(0)

    _print_moments_table(moments)
    print(f"\n moments.json saved to: {output_dir / 'moments.json'}")


if __name__ == "__main__":
    main()
