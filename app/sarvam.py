"""The two Sarvam requests that aren't part of a live call: a strict JSON answer, and a voice note to text."""

import json
import os
from functools import cache

import httpx
from loguru import logger
from openai import AsyncOpenAI, OpenAIError

MODEL = "sarvam-105b"


class SarvamError(RuntimeError):
    """Sarvam didn't give a usable answer."""


@cache
def _client() -> AsyncOpenAI:
    key = os.environ["SARVAM_API_KEY"]
    return AsyncOpenAI(
        api_key=key,
        base_url="https://api.sarvam.ai/v2",
        default_headers={"api-subscription-key": key},
        timeout=15,
        max_retries=0,
    )


async def ask_json(system: str, user: str, schema: dict) -> dict:
    """Ask for JSON matching the schema. Tries twice."""
    for attempt, temperature in ((1, 0), (2, 0.5)):  # at 0 again, the same request would fail the same way
        try:
            response = await _client().chat.completions.create(
                model=MODEL,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=temperature,
                max_tokens=900,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "answer", "strict": True, "schema": schema},
                },
                extra_body={"reasoning_effort": "none"},
            )
            answer = json.loads(response.choices[0].message.content or "")
            if missing := set(schema["required"]) - set(answer):
                raise ValueError(f"left out {missing}")
            # At times it writes the word "null" where it means nothing.
            return {name: None if value == "null" else value for name, value in answer.items()}
        except (OpenAIError, ValueError, TypeError) as error:
            logger.warning(f"attempt {attempt} at a JSON answer failed: {error}")
    raise SarvamError("no usable answer")


async def transcribe(audio: bytes, content_type: str) -> str:
    async with httpx.AsyncClient(timeout=20) as http:
        try:
            response = await http.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                files={"file": ("request", audio, content_type)},
                data={"model": "saaras:v4", "language_code": "unknown"},
            )
            response.raise_for_status()
            return response.json()["transcript"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise SarvamError("could not transcribe") from error
