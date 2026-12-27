"""Gemini Interactions client with a strict structured JSON contract."""

import json
import os
import time

from google import genai

from contract import to_interactions_schema, validate_response
from prompt_builder import build_analysis_prompt

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
MAX_ATTEMPTS = 2


class GeminiUnavailable(RuntimeError):
    pass


def _retryable(exc):
    code = getattr(exc, "code", None)
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    return (
        code in (500, 503, 504)
        or str(code) in {"500", "503", "504"}
        or status in (500, 503, 504)
        or any(word in text for word in ("timeout", "temporarily unavailable", "service unavailable"))
    )


def analyze_candidates(candidates, event_context_by_candidate):
    if not GEMINI_API_KEY:
        raise GeminiUnavailable("GEMINI_API_KEY is not configured.")
    if not GEMINI_MODEL.startswith("gemini-"):
        raise GeminiUnavailable("Only Gemini model IDs are allowed.")

    prompt = build_analysis_prompt(candidates, event_context_by_candidate)
    client = genai.Client(api_key=GEMINI_API_KEY)
    last_error = None

    for attempt in range(MAX_ATTEMPTS):
        try:
            interaction = client.interactions.create(
                model=GEMINI_MODEL,
                input=prompt,
                store=False,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": to_interactions_schema(),
                },
                generation_config={"temperature": 0.1, "thinking_level": "low", "max_output_tokens": 16000},
            )
            status = getattr(interaction, "status", "completed")
            if status != "completed":
                raise GeminiUnavailable(f"Gemini interaction did not complete: {status}")
            raw = (getattr(interaction, "output_text", "") or "").strip()
            if not raw:
                raise GeminiUnavailable("Gemini returned an empty response.")
            payload = json.loads(raw)
            return validate_response(
                payload,
                expected_candidate_ids=range(1, len(candidates) + 1),
                allowed_event_ids_by_candidate={
                    int(candidate_id): [event["event_id"] for event in events]
                    for candidate_id, events in event_context_by_candidate.items()
                },
            )
        except Exception as exc:
            last_error = exc
            if attempt >= MAX_ATTEMPTS - 1 or not _retryable(exc):
                break
            time.sleep(8 * (2 ** attempt))

    raise GeminiUnavailable(f"Gemini analysis failed safely: {last_error}") from last_error
