"""LLM provider interface for Clipper.

Wraps the google-genai SDK behind a small protocol so a fallback
provider (OpenAI, Anthropic, etc.) can be added later without touching
the pipeline code. Only this file and its sibling modules know about
the concrete SDK.
"""

from __future__ import annotations

import logging
import random
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as gtypes
from pydantic import BaseModel

from backend.app.config import get_settings

logger = logging.getLogger(__name__)
_SchemaT = TypeVar("_SchemaT", bound=BaseModel)
LLMInput = str | list[str | gtypes.Part]

# ---------------------------------------------------------------------------
# Error types
# ---------------------------------------------------------------------------


class LLMAuthError(RuntimeError):
    """API key is missing or rejected."""

    pass


class LLMNetworkError(RuntimeError):
    """Network or transient server error."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMQuotaError(LLMNetworkError):
    """Rate limit or quota exhausted."""


class LLMParseError(ValueError):
    """Model returned output that cannot be parsed."""

    pass


# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------

_DEFAULT_RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0, 40.0)
_REQUEST_TIMEOUT_MS = 30_000


class LLMProvider(Protocol):
    """Provider-neutral interface used by moment selection."""

    def generate_json(
        self, model: str, prompt: LLMInput, response_schema: type[_SchemaT]
    ) -> _SchemaT: ...


class GeminiProvider:
    """Google GenAI adapter implementing the provider-neutral JSON interface."""

    def __init__(self, client: genai.Client) -> None:
        self._client = client

    def generate_json(
        self, model: str, prompt: LLMInput, response_schema: type[_SchemaT]
    ) -> _SchemaT:
        response = self._client.models.generate_content(
            model=model,
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=response_schema,
                temperature=0.4,
            ),
        )
        if response.parsed is not None:
            return response_schema.model_validate(response.parsed)

        raw_text = response.text or ""
        if not raw_text.strip():
            raise LLMParseError("Gemini returned an empty response.")
        try:
            return response_schema.model_validate_json(raw_text)
        except ValueError as exc:
            raise LLMParseError("Gemini returned invalid JSON for the requested schema.") from exc


def _retry_after_seconds(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("Retry-After") or headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(value))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _classify_error(exc: Exception) -> Exception:
    """Convert SDK errors to explicit auth, transient, or permanent outcomes."""
    if isinstance(exc, genai_errors.APIError):
        status_code = exc.code
        message = str(exc).lower()
        if (
            status_code in {401, 403}
            or "api_key_invalid" in message
            or "api key not valid" in message
        ):
            return LLMAuthError(
                "Gemini API key was rejected. Check GEMINI_API_KEY in your .env file."
            )
        retry_after = _retry_after_seconds(exc)
        if status_code == 429:
            return LLMQuotaError(
                "Gemini rate limit reached. Retrying according to the provider response.",
                retry_after=retry_after,
            )
        if status_code == 503:
            return LLMNetworkError(
                "Gemini is temporarily unavailable.",
                retry_after=retry_after,
            )
        return exc

    exception_types = {item.__name__ for item in type(exc).__mro__}
    exception_package = type(exc).__module__.split(".", maxsplit=1)[0]
    is_http_transport_error = exception_package in {"httpx", "httpx2"} and bool(
        exception_types
        & {
            "TimeoutException",
            "NetworkError",
            "ConnectError",
            "ReadError",
            "WriteError",
            "RemoteProtocolError",
        }
    )
    if isinstance(exc, (TimeoutError, socket.timeout)) or is_http_transport_error:
        return LLMNetworkError(
            "Gemini connection timed out or failed. Check the connection and retry."
        )

    message = str(exc).lower()
    if "api_key_invalid" in message or "api key not valid" in message:
        return LLMAuthError("Gemini API key was rejected. Check GEMINI_API_KEY in your .env file.")
    return exc


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


def _make_client() -> genai.Client:
    """Build a Gemini client from settings. Never logs the key."""
    settings = get_settings()
    if not settings.gemini_api_key:
        raise LLMAuthError("GEMINI_API_KEY is not set. Add it to your .env file.")
    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options=gtypes.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
    )


def _model_chain(model: str | None, fallback_models: str) -> list[str]:
    primary = (model or get_settings().gemini_model).strip()
    if not primary:
        raise LLMAuthError("GEMINI_MODEL is not set. Add it to your .env file.")
    models = [primary]
    models.extend(name.strip() for name in fallback_models.split(",") if name.strip())
    return list(dict.fromkeys(models))


def _retry_wait(base_delay: float, error: LLMNetworkError) -> float:
    jittered_delay = random.uniform(base_delay * 0.8, base_delay * 1.2)
    if error.retry_after is not None:
        return max(jittered_delay, error.retry_after)
    return jittered_delay


def call_llm_json(
    prompt: LLMInput,
    response_schema: type[_SchemaT],
    *,
    model: str | None = None,
    retry_delays: list[float] | None = None,
    provider: LLMProvider | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> _SchemaT:
    """Call a configured LLM with bounded transient retries and model fallbacks.

    Args:
        prompt: Text or a list of text and media parts to send.
        response_schema: A Pydantic model class used as the JSON schema.
        model: Primary model override; falls back to settings.gemini_model.
        retry_delays: Seconds between attempts (default: [2, 5, 10, 20, 40]).
        provider: Test or alternate-provider implementation of LLMProvider.
        progress_callback: Receives user-facing updates while retrying or failing over.

    Returns:
        Parsed Pydantic model instance validated against response_schema.

    Raises:
        LLMAuthError: Bad or missing API key.
        LLMQuotaError: Rate limit / quota exceeded.
        LLMNetworkError: Transient server or network failure.
        LLMParseError: Model returned unparseable output.
    """
    settings = get_settings()
    model_chain = _model_chain(model, settings.gemini_fallback_models)
    delays = tuple(retry_delays) if retry_delays is not None else _DEFAULT_RETRY_DELAYS
    llm_provider = provider or GeminiProvider(_make_client())
    attempts = len(delays) + 1

    for model_index, target_model in enumerate(model_chain):
        for attempt in range(attempts):
            try:
                result = llm_provider.generate_json(target_model, prompt, response_schema)
                validated = response_schema.model_validate(result)
            except (LLMAuthError, LLMParseError):
                raise
            except Exception as exc:  # SDK and alternate providers expose different errors.
                friendly = _classify_error(exc)
                if not isinstance(friendly, LLMNetworkError):
                    if friendly is exc:
                        raise
                    raise friendly from exc

                if attempt + 1 < attempts:
                    wait = _retry_wait(delays[attempt], friendly)
                    message = f"Gemini is busy, retrying (attempt {attempt + 2} of {attempts})"
                    logger.warning(
                        "LLM request for model %s failed (attempt %d/%d); retrying in %.1fs",
                        target_model,
                        attempt + 1,
                        attempts,
                        wait,
                    )
                    if progress_callback:
                        progress_callback(message)
                    time.sleep(wait)
                    continue

                if model_index + 1 < len(model_chain):
                    next_model = model_chain[model_index + 1]
                    message = f"Gemini model {target_model} is unavailable; trying {next_model}."
                    logger.warning(
                        "LLM model %s failed after %d attempts; switching to fallback model %s",
                        target_model,
                        attempts,
                        next_model,
                    )
                    if progress_callback:
                        progress_callback(message)
                    break

                logger.error("All configured LLM models failed; last model was %s", target_model)
                raise LLMNetworkError(
                    "Gemini is temporarily unavailable after all configured retries.",
                    retry_after=friendly.retry_after,
                ) from exc
            else:
                logger.info("LLM response received from model %s", target_model)
                return validated

    raise LLMNetworkError("Gemini is temporarily unavailable after all configured retries.")
