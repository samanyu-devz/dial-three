"""One phone call to one shop.

Two model calls run side by side. The talker answers at once and never touches the board.
The reader works out what the shop's last reply settled, and the board checks it.
"""

import asyncio
import json
import os
from collections.abc import Awaitable, Callable

from livekit import api
from loguru import logger
from openai import AsyncOpenAI, OpenAIError
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import EndFrame, Frame, LLMContextFrame, LLMRunFrame, TTSSpeakFrame
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.livekit.transport import LiveKitParams, LiveKitTransport
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from app import prompts
from app.board import Board, Rejected

TALKER = "sarvam-105b-conversations"
READER = "sarvam-105b"
CALLER_VOICE = "aparna_hi_customer"
MAX_CALL_SECS = 180
IDLE_SECS = 12


def token(room: str, identity: str) -> str:
    """A LiveKit pass for one person in one room."""
    return (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity(identity)
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


class LivePrompt(FrameProcessor):
    """Rewrites the system message just before each reply, so it always matches the board."""

    def __init__(self, write: Callable[[], str]):
        super().__init__()
        self._write = write

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            talk = [m for m in frame.context.messages if m.get("role") != "system"]
            frame.context.set_messages([{"role": "system", "content": self._write()}, *talk])
        await self.push_frame(frame, direction)


class Voice:
    """Someone on the line: hears with Saaras, thinks with a Sarvam-hosted model, speaks with Bulbul."""

    def __init__(self, room: str, identity: str, voice: str, model: str, system: Callable[[], str]):
        key = os.environ["SARVAM_API_KEY"]
        self.transport = LiveKitTransport(
            url=os.environ["LIVEKIT_URL"],
            token=token(room, identity),
            room_name=room,
            params=LiveKitParams(audio_in_enabled=True, audio_out_enabled=True),
        )
        stt = SarvamRealtimeSTTService(
            api_key=key,
            settings=SarvamRealtimeSTTService.Settings(
                model="saaras:v4", language=Language.HI_IN, stream_type="fast"
            ),
        )
        llm = SarvamLLMService(
            api_key=key, settings=SarvamLLMService.Settings(model=model, temperature=0.3, max_tokens=120)
        )
        tts = SarvamTTSService(
            api_key=key,
            settings=SarvamTTSService.Settings(model="bulbul:v4-flash", voice=voice, language=Language.HI_IN),
        )
        self.user, self.assistant = LLMContextAggregatorPair(
            LLMContext([]),
            user_params=LLMUserAggregatorParams(
                vad_analyzer=SileroVADAnalyzer(),
                user_idle_timeout=IDLE_SECS,
                # Two real words are needed to cut the speaker off, so noise can't.
                user_turn_strategies=UserTurnStrategies(
                    start=[MinWordsUserTurnStartStrategy(min_words=2)],
                    stop=[ExternalUserTurnStopStrategy()],
                ),
            ),
        )
        self.latency = UserBotLatencyObserver()
        self.worker = PipelineWorker(
            Pipeline([
                self.transport.input(), stt, self.user, LivePrompt(system),
                llm, tts, self.transport.output(), self.assistant,
            ]),
            name=f"{room}-{identity}",
            observers=[self.latency],
            enable_rtvi=False,
            cancel_runner_on_idle_timeout=False,
        )  # fmt: skip


class Call:
    """Phones one shop and fills in its column on the board."""

    def __init__(self, board: Board, shop: str, room: str,
                 on_change: Callable[[], None] = lambda: None,
                 on_shop_asks: Callable[["Call", str], Awaitable[None]] | None = None):  # fmt: skip
        self.board, self.shop, self.room = board, shop, room
        self.said: list[str] = []
        self.delays: list[float] = []
        self._on_change, self._on_shop_asks = on_change, on_shop_asks
        self._reading = asyncio.Lock()
        self._jobs: set[asyncio.Task] = set()
        self._timer: asyncio.Task | None = None
        self._closing = self._prompted = False
        self._reader = AsyncOpenAI(
            api_key=os.environ["SARVAM_API_KEY"],
            base_url="https://api.sarvam.ai/v2",
            default_headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
            timeout=15,
        )
        self.voice = Voice(room, "caller", CALLER_VOICE, TALKER, lambda: prompts.caller(board, shop))
        self._listen()

    async def start(self, runner: WorkerRunner) -> None:
        await runner.add_workers(self.voice.worker)

    async def tell(self, detail: str) -> None:
        """Pass on something the customer has just told us, and carry on talking."""
        self.board.details.append(detail)
        await self.voice.worker.queue_frames([LLMRunFrame()])

    def _listen(self) -> None:
        voice = self.voice

        @voice.transport.event_handler("on_first_participant_joined")
        async def joined(_, participant):
            self._timer = asyncio.create_task(self._hang_up_later())
            await voice.worker.queue_frames([TTSSpeakFrame(prompts.opening(self.board))])

        @voice.transport.event_handler("on_participant_disconnected")
        async def left(_, participant):
            self._over()
            await voice.worker.cancel()

        @voice.user.event_handler("on_user_turn_stopped")
        async def heard(_, strategy, message):
            if message.content and message.content.strip() and not self._closing:
                self._prompted = False
                self._job(self._read(message.content.strip(), self.said[-1] if self.said else ""))

        @voice.user.event_handler("on_user_turn_idle")
        async def quiet(_):
            if self._prompted:
                await self._close()
            else:
                self._prompted = True
                await voice.worker.queue_frames([TTSSpeakFrame(prompts.STILL_THERE)])

        @voice.assistant.event_handler("on_assistant_turn_stopped")
        async def spoke(_, message):
            if message.content:
                self.said.append(message.content)
                logger.info(f"[{self.shop}] caller: {message.content}")

        @voice.latency.event_handler("on_latency_measured")
        async def measured(_, seconds):
            self.delays.append(seconds)

        @voice.worker.event_handler("on_pipeline_finished")
        async def finished(_, frame):
            self._over()
            await self._delete_room()

    async def _read(self, reply: str, asked: str) -> None:
        logger.info(f"[{self.shop}] shop:   {reply}")
        async with self._reading:  # replies are read in the order they were spoken
            self.board.hear(self.shop, reply)
            for attempt in (1, 2):
                try:
                    found = await self._ask_reader(reply, asked)
                    break
                except (OpenAIError, json.JSONDecodeError) as error:
                    logger.warning(f"[{self.shop}] reader attempt {attempt} failed: {error}")
            else:
                return  # nothing recorded, so the question stays open and is asked again
            self._apply(found)
        self._on_change()
        if found.get("shop_asks") and self._on_shop_asks:
            await self._on_shop_asks(self, found["shop_asks"])
        if not self.board.pending(self.shop):
            await self._close()

    async def _ask_reader(self, reply: str, asked: str) -> dict:
        response = await self._reader.chat.completions.create(
            model=READER,
            messages=[
                {"role": "system", "content": prompts.READER},
                {"role": "user", "content": prompts.reader_input(self.board, self.shop, asked, reply)},
            ],
            temperature=0,
            max_tokens=900,
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "reply", "strict": True, "schema": prompts.READER_SCHEMA},
            },
            extra_body={"reasoning_effort": "none"},
        )
        return json.loads(response.choices[0].message.content or "")

    def _apply(self, found: dict) -> None:
        """Write the reader's findings to the board. The board refuses anything the shop didn't say."""
        for answer in found["answers"]:
            self._try(self.board.record, answer["question_id"], answer["value"], answer["quote"],
                      answer["amount"], answer["refused"])  # fmt: skip
        for item in found["new_conditions"]:
            kind = "extra" if item["costs_money"] else "info"
            added = self._try(self.board.add_question, item["label"], item["ask"], item["quote"], kind)
            if added:
                question, new = added
                if new:
                    logger.info(f"[{self.shop}] NEW QUESTION for every live call: {question.label}")
                self._try(self.board.record, question.id, item["value"], item["quote"], item["amount"])

    def _try(self, write: Callable, *args):
        try:
            result = write(self.shop, *args)
            logger.info(f"[{self.shop}] board:  {result}")
            return result
        except Rejected as reason:
            logger.warning(f"[{self.shop}] refused: {reason}")

    async def _close(self) -> None:
        if not self._closing:
            self._over()
            goodbye = TTSSpeakFrame(prompts.CLOSING)
            goodbye.interruptible = False
            await self.voice.worker.queue_frames([goodbye, EndFrame()])

    def _over(self) -> None:
        self._closing = True
        self.board.finish(self.shop)
        self._on_change()

    async def _hang_up_later(self) -> None:
        await asyncio.sleep(MAX_CALL_SECS)
        await self._close()

    async def _delete_room(self) -> None:
        """Ending the pipeline alone would leave the shopkeeper sitting in an open call."""
        if self._timer:
            self._timer.cancel()
        try:
            async with api.LiveKitAPI() as livekit:
                await livekit.room.delete_room(api.DeleteRoomRequest(room=self.room))
        except api.TwirpError as error:
            logger.debug(f"[{self.shop}] room already gone: {error}")

    def _job(self, work: Awaitable) -> None:
        job = asyncio.create_task(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)


class PracticeShop:
    """An AI shopkeeper for testing, and for anyone trying the demo alone. Always labelled as AI."""

    MODEL = "gemma4"  # hosted by Sarvam under a separate rate limit from the 105B models

    def __init__(self, room: str, facts: str, voice: str):
        self.voice = Voice(room, "practice-shop", voice, self.MODEL, lambda: prompts.practice_shop(facts))

        @self.voice.transport.event_handler("on_participant_disconnected")
        async def left(_, participant):
            await self.voice.worker.cancel()

    async def start(self, runner: WorkerRunner) -> None:
        await runner.add_workers(self.voice.worker)
