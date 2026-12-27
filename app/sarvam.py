"""The Sarvam requests outside a call's pipeline: strict JSON, a quick decision, a translation, a voice note to text."""

import asyncio
import json
import os
from functools import cache

import httpx
from loguru import logger
from openai import AsyncOpenAI, OpenAIError, RateLimitError

from app import prompts
from app.languages import LETTERS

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


async def ask_json(system: str, user: str, schema: dict, again: bool = False) -> dict:
    """Ask for JSON matching the schema. Tries twice. `again` is for a request already made whose answer won't do."""
    # At 0 again, the same request would fail the same way.
    for attempt, temperature in ((1, 0.5 if again else 0), (2, 0.5)):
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


async def translate(lines: list[str], language: str) -> list[str]:
    """What was said in an Indian language, in English. Not with Mayura: it made "300 extra" into "300 is waived"."""
    numbered = "\n".join(f"{n}. {line}" for n, line in enumerate(lines, 1))
    schema = prompts.translation_schema(len(lines))
    for _ in range(2):
        found = await ask_json(prompts.translator(language), numbered, schema)
        english = [found[name] for name in schema["required"]]
        if all(line and not LETTERS.search(line) for line in english):
            return english
    raise SarvamError("handed a line back as it was")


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
