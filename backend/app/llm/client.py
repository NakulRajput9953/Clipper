"""LLM client integration using the provider-neutral JSON interface.

Uses structured outputs validated against Pydantic schemas.
"""

import asyncio

from google import genai

from backend.app.config import get_settings
from backend.app.llm.provider import call_llm_json
from backend.app.schemas import FullTranscript, MomentsResponse

PROMPT_SELECT_MOMENTS = """You are an expert viral video editor and content strategist.
Analyze the provided speech transcript with word-level timestamps.
Identify the TOP 10 most engaging, high-retention moments from this video.

Requirements:
1. Each moment MUST be between 30 and 60 seconds long.
2. Moments must have strong hook potential in the first 3 seconds.
3. Provide a punchy, click-worthy title.
4. Provide a virality score from 1 to 100 based on emotional impact, clarity, and curiosity.
5. Provide a concise explanation of why this moment will perform well.
6. Return EXACTLY 10 moments.
"""


def get_genai_client() -> genai.Client:
    """Initialize and return the official Google GenAI client.

    Reads GEMINI_API_KEY from environment or settings.
    """
    settings = get_settings()
    if not settings.gemini_api_key:
        # Client will fallback to reading os.environ['GEMINI_API_KEY']
        return genai.Client()
    return genai.Client(api_key=settings.gemini_api_key)


async def select_moments_with_gemini(transcript: FullTranscript) -> MomentsResponse:
    """Analyze the full video transcript and select 10 viral clips.

    Uses Gemini structured outputs to guarantee conformity with MomentsResponse schema.
    """
    # Formatted transcript summary for the model prompt
    transcript_text = "\n".join(
        f"[{seg.start:.2f}s - {seg.end:.2f}s]: {seg.text}" for seg in transcript.segments
    )

    contents = f"{PROMPT_SELECT_MOMENTS}\n\nTranscript:\n{transcript_text}"

    return await asyncio.to_thread(call_llm_json, contents, MomentsResponse)
