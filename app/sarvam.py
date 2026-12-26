"""The Sarvam requests outside a call's pipeline: strict JSON, a quick decision, a translation, a voice note to text."""

import asyncio
import json
import os
from functools import cache

import httpx
from loguru import logger
from openai import AsyncOpenAI, OpenAIError, RateLimitError

URL = "https://api.sarvam.ai"
MODEL = "sarvam-105b"


class SarvamError(RuntimeError):
    """Sarvam didn't give a usable answer."""


@cache
def _client() -> AsyncOpenAI:
    key = os.environ["SARVAM_API_KEY"]
    return AsyncOpenAI(
        api_key=key,
        base_url=f"{URL}/v2",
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
            if isinstance(error, RateLimitError) and attempt == 1:
                await asyncio.sleep(1)  # Sarvam frees up one request a second
    raise SarvamError("no usable answer")


async def decide(state: dict, **questions: dict) -> dict[str, str]:
    """Which option fits, for each question. Sarvam Prism only picks, so it is quick and can't make anything up."""
    async with httpx.AsyncClient(timeout=5) as http:
        for attempt in (1, 2):
            try:
                response = await http.post(
                    f"{URL}/v2/systemone",
                    headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                    json={"model": "sarvam-prism", "state": state, "questions": questions},
                )
                answers = response.raise_for_status().json()["answers"]
                return {name: answers[name]["choice"] for name in questions}
            except (httpx.HTTPError, ValueError, KeyError) as error:
                logger.warning(f"attempt {attempt} at a decision failed: {error!r}")
    raise SarvamError("no decision")


async def translate(text: str, language: str) -> str:
    """What was said in another Indian language, in English. Mayura leaves figures as they are."""
    async with httpx.AsyncClient(timeout=4) as http:
        for attempt in (1, 2):
            try:
                response = await http.post(
                    f"{URL}/translate",
                    headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                    json={
                        "input": text, "source_language_code": language, "target_language_code": "en-IN",
                        "model": "mayura:v1",
                    },
                )  # fmt: skip
                return response.raise_for_status().json()["translated_text"]
            except (httpx.HTTPError, ValueError, KeyError) as error:
                logger.warning(f"attempt {attempt} at a translation failed: {error!r}")
    raise SarvamError("no translation")


async def transcribe(audio: bytes, content_type: str) -> str:
    async with httpx.AsyncClient(timeout=20) as http:
        try:
            response = await http.post(
                f"{URL}/speech-to-text",
                headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                files={"file": ("request", audio, content_type)},
                data={"model": "saaras:v4", "language_code": "unknown"},
            )
            response.raise_for_status()
            return response.json()["transcript"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise SarvamError("could not transcribe") from error
