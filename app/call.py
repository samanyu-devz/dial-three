"""One phone call to one shop.

Two model calls run side by side. The talker answers at once and never touches the board.
The reader works out what the shop's last reply settled, and the board checks it.
"""

import asyncio
import io
import logging
import os
import time
import wave
from collections.abc import Awaitable, Callable, Coroutine
from datetime import timedelta

from livekit import api
from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADState
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMMessagesAppendFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
)
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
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
from pipecat.turns.user_mute import MuteUntilFirstBotCompleteUserMuteStrategy
from pipecat.turns.user_start import BaseUserTurnStartStrategy
from pipecat.turns.user_stop import (
    ExternalUserTurnStopStrategy,
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from app import prompts
from app.board import Board, Rejected, days, depends, mend_numbers, names_an_extra, nothing_else, subject, tokens
from app.languages import ENGLISH, HINDI, LETTERS, SPEECH
from app.sarvam import SarvamError, ask_json, decide, translate

# LiveKit's native library prints about 65 harmless lines a call, some of them marked as errors.
logging.getLogger("livekit").addFilter(lambda line: not line.getMessage().startswith(("libwebrtc", "livekit_ffi")))

TALKER = "sarvam-105b-conversations"
CONNECT_SECS = 25
MAX_CALL_SECS = 180
IDLE_SECS = 12  # how long the shop may stay silent before we speak up
REPLY_SECS = 6  # how long our own reply may take before we try again
MAX_HOLDS = 4  # how many times to ask the shop to wait while the customer types an answer
MAX_STALLED = 4  # how many replies in a row may settle nothing before we thank them and go
PAUSE_MS = 600  # how long they must be silent before their reply counts as over, if it sounds finished
LONG_PAUSE_SECS = 2  # and if it doesn't: "आज शाम को, मतलब ..."
ANY_PAUSE_SECS = 0.8  # and in a language Smart Turn doesn't know, after the 0.2 it takes to notice they stopped
AI_PAUSE_MS = 1000  # the same for an AI shopkeeper, who only ever hears our voice
TRANSLATE_SECS = 1.5  # how long the talker waits to have their reply translated
LETTERS_A_SEC = 13  # how fast our voice speaks

# What people say while they listen. It doesn't mean they want us to stop.
NODS = set(tokens(
    "हाँ जी हाँजी अच्छा ठीक है ओके ok okay सही हम्म हूँ हैलो hello नमस्ते बोलिए बोलो बताइए बताओ "
    "ஆமா ஆமாம் ஆமாங்க சரி சரிங்க ம் ம்ம் ஓகே ஓகேங்க ஹலோ வணக்கம் சொல்லு சொல்லுங்க அப்படியா"
))  # fmt: skip


def token(room: str, identity: str) -> str:
    """A LiveKit pass for one person in one room."""
    return (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity(identity)
        .with_ttl(timedelta(minutes=10))
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


def _rupees(status: str, amount: int | None) -> int | None:
    """Free only if the reader said so in words. It also writes 0 for "extra, but they didn't say how much"."""
    return 0 if status == "no_extra_cost" else amount or None


def cuts_in(words: str) -> bool:
    """Whether this is more than a "हाँ जी". The last word may be half heard, so "अच्" is still "अच्छा"."""
    return any(not any(nod.startswith(word) for nod in NODS) for word in tokens(words))


def heard_of(line: str, seconds: float) -> str:
    """The part of our line they had heard when they cut in. All of it goes on record as soon as it starts."""
    said = line[: round(seconds * LETTERS_A_SEC)]
    return line if said == line else f"{said.rpartition(' ')[0]}…"


class CutIn(BaseUserTurnStartStrategy):
    """Any word starts their turn while we are quiet. While we speak, it takes more than a "हाँ जी" to stop us."""

    def __init__(self):
        super().__init__()
        self._we_speak = False

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self._we_speak = isinstance(frame, BotStartedSpeakingFrame)
        elif isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame)):
            if self._we_speak and not cuts_in(frame.text):
                await self.trigger_reset_aggregation()
            else:
                await self.report_user_turn_started()


class LivePrompt(FrameProcessor):
    """Just before each reply, matches the system message to the board and mends the numbers we heard.

    If there is nothing to write, the model has nothing to add, so the line is only acknowledged.
    """

    def __init__(self, write: Callable[[list[dict]], Awaitable[str]], ok: str):
        super().__init__()
        self._write, self._ok = write, ok

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            talk = [m for m in frame.context.messages if m.get("role") != "system"]
            talk = [{**m, "content": mend_numbers(m["content"])} if m.get("role") == "user" else m for m in talk]
            if not (system := await self._write(talk)):
                return await self.push_frame(TTSSpeakFrame(self._ok), direction)
            frame.context.set_messages([{"role": "system", "content": system}, *talk])
        await self.push_frame(frame, direction)


class Pauses(SileroVADAnalyzer):
    """Hears whether someone is speaking, on the main thread.

    It takes half a millisecond. Pipecat hands each piece to another thread and waits for it, and when the main one is
    busy that takes longer than the sound itself. On the live server it fell 17 seconds behind.
    """

    async def analyze_audio(self, buffer: bytes) -> VADState:
        return self._run_analyzer(buffer)


class Ear(FrameProcessor):
    """Follows who is speaking, and keeps the sound of each reply so the customer can check any answer by ear."""

    LEAD, LIMIT = 1, 20  # seconds kept before the first word, and at most
    # LiveKit sends 10 ms at a time. Every later step handles each piece, and with three AI shopkeepers that kept the
    # one processor core we can use so busy that the calls fell behind and went silent.
    PIECE_SECS = 0.04

    def __init__(self):
        super().__init__()
        self._sound, self._piece, self._rate = bytearray(), bytearray(), 16000
        self._replying = self.they_speak = self.we_speak = False
        self.our_turn = True  # whether the line is waiting for us rather than for them
        self.we_began: float | None = None  # when our present line reached them
        self.last_sound = time.time()

    @property
    def quiet_secs(self) -> float:
        return 0 if self.they_speak or self.we_speak else time.time() - self.last_sound

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, ProposedUserStartedSpeakingFrame):
            self.they_speak = self._replying = True
        elif isinstance(frame, ProposedUserStoppedSpeakingFrame):
            self.they_speak, self.our_turn, self.last_sound = False, True, time.time()
        elif isinstance(frame, BotStartedSpeakingFrame):
            self.we_speak, self.we_began = True, time.time()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.we_speak, self.our_turn, self.last_sound = False, False, time.time()
            self._trim(self.LEAD)  # what they said over our line wasn't the reply to it
            self._replying = self.they_speak
        elif isinstance(frame, InputAudioRawFrame):
            self._rate = frame.sample_rate
            self._sound += frame.audio
            self._trim(self.LIMIT if self._replying else self.LEAD)
            self._piece += frame.audio
            if len(self._piece) < self.PIECE_SECS * self._rate * 2:
                return
            frame.audio, frame.num_frames = bytes(self._piece), len(self._piece) // 2
            self._piece.clear()
        await self.push_frame(frame, direction)

    def _trim(self, seconds: int) -> None:
        del self._sound[: -seconds * self._rate * 2]

    def take(self) -> bytes:
        """The reply that just ended, as a WAV file."""
        file = io.BytesIO()
        with wave.open(file, "wb") as clip:
            clip.setnchannels(1)
            clip.setsampwidth(2)
            clip.setframerate(self._rate)
            clip.writeframes(self._sound)
        self._sound, self._replying = bytearray(), False
        return file.getvalue()


class Voice:
    """Someone on the line: hears with Saaras, thinks with a Sarvam-hosted model, speaks with Bulbul."""

    def __init__(
        self,
        room: str,
        identity: str,
        voice: str,
        model: str,
        system: Callable[[list[dict]], Awaitable[str]],  # given the talk so far
        language: str,
        speaks_first: bool = False,
        hears_people: bool = True,
    ):
        key = os.environ["SARVAM_API_KEY"]
        self.transport = LiveKitTransport(
            url=os.environ["LIVEKIT_URL"],
            token=token(room, identity),
            room_name=room,
            # LiveKit takes sound a second ahead by default, so we'd think we had finished speaking too soon.
            params=LiveKitParams(audio_in_enabled=True, audio_out_enabled=True, audio_out_queue_size_ms=300),
        )
        stt = SarvamRealtimeSTTService(
            api_key=key,
            settings=SarvamRealtimeSTTService.Settings(
                model="saaras:v4",
                language=Language(language),
                # Tamil has one letter for k and g, so "gas" and "case" look the same unless English stays English.
                mode="transcribe" if language == HINDI else "codemix",
                stream_type="fast",
                silence_duration_ms=PAUSE_MS if hears_people else AI_PAUSE_MS,
            ),
        )
        llm = SarvamLLMService(
            api_key=key, settings=SarvamLLMService.Settings(model=model, temperature=0.3, max_tokens=120)
        )
        tts = SarvamTTSService(
            api_key=key,
            settings=SarvamTTSService.Settings(model="bulbul:v4-flash", voice=voice, language=Language(language)),
        )
        if not hears_people:
            stop = ExternalUserTurnStopStrategy()  # Saaras says when, which costs this server nothing
        elif SPEECH[language].knows_pauses:
            # A model listens for whether their sentence sounds finished, and Saaras for the silence after it.
            whole = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=LONG_PAUSE_SECS))
            stop = TurnAnalyzerUserTurnStopStrategy(turn_analyzer=whole)
        else:
            stop = SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=ANY_PAUSE_SECS)
        self.context = LLMContext([])
        self.user, self.assistant = LLMContextAggregatorPair(
            self.context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=Pauses() if hears_people else None,
                user_turn_strategies=UserTurnStrategies(start=[CutIn()], stop=[stop]),
                # People say hello as they pick up. That mustn't cut off the line that says we are an AI. The mute ends
                # with that line, so they can cut into the next one.
                user_mute_strategies=[MuteUntilFirstBotCompleteUserMuteStrategy()] if speaks_first else [],
            ),
        )
        self.ear = Ear()
        self.latency = UserBotLatencyObserver()
        self.worker = PipelineWorker(
            Pipeline([
                self.transport.input(), self.ear, stt, self.user, LivePrompt(system, SPEECH[language].ok),
                llm, tts, self.transport.output(), self.assistant,
            ]),
            name=f"{room}-{identity}",
            observers=[self.latency],
            enable_rtvi=False,
            enable_turn_tracking=False,  # nobody reads it, and it looks at every piece of sound
            cancel_runner_on_idle_timeout=False,
            # Hang up if Sarvam turns us away, rather than leave a shopkeeper listening to nothing.
            processor_unusable_policy=ProcessorUnusablePolicy.CANCEL,
        )  # fmt: skip


class Call:
    """Phones one shop and fills in its column on the board."""

    def __init__(self, board: Board, shop: str, room: str, on_change: Callable[[], None] = lambda: None):
        self.board, self.shop, self.room = board, shop, room
        self.language = board.shops[shop].language
        self.speech = SPEECH[self.language]
        self.talk: list[dict] = []
        self.clips: list[bytes] = []  # one per thing the shop said, numbered like the board's turns
        self.delays: list[float] = []
        self.started: float | None = None
        self.ended: float | None = None
        self._on_change = on_change
        self._reading = asyncio.Lock()
        self._unread: list[str] = []
        self.english = dict(ENGLISH) if self.language == HINDI else {}  # what was said, for the customer to read
        self._translations: dict[str, asyncio.Task] = {}
        self._translating = asyncio.Lock()
        self._jobs: set[asyncio.Task] = set()
        self._closing = self._prompted = self._hanging = self._stuck = False
        self._holds = self._stalled = 0
        self.voice: Voice | None = Voice(
            room, "caller", self.speech.caller, TALKER, self._instructions, self.language, speaks_first=True
        )
        self._listen()

    @property
    def said(self) -> list[str]:
        return [line["text"] for line in self.talk if line["who"] == "caller"]

    @property
    def seconds(self) -> int:
        return round((self.ended or time.time()) - self.started) if self.started else 0

    async def start(self, runner: WorkerRunner) -> None:
        self._job(self._watch())
        await runner.add_workers(self.voice.worker)

    async def tell(self, answer: str) -> bool:
        """Pass on the customer's answer to what this shop asked. False if the shop is no longer waiting."""
        question = self.board.shops[self.shop].asks
        if question is None or self._closing:
            return False
        self.board.shops[self.shop].asks = None
        self.board.details.append(f"{question} {answer}")
        self._holds = 0
        self._on_change()
        await self._nudge(prompts.customer_says(question, answer))
        return True

    async def hang_up(self) -> None:
        self._over()
        if self.voice:
            await self.voice.worker.cancel()

    def release(self) -> None:
        """Let go of the models and the audio pipeline. What was said, and the sound of it, stay."""
        if not self.ended:  # the pipeline died without a word, and would hold its line for ever
            self._over()
        self.voice = None

    def _listen(self) -> None:
        voice = self.voice

        @voice.transport.event_handler("on_audio_track_subscribed")
        async def picked_up(_, participant):
            if self.started:
                return  # their microphone came back after a dropout
            self.started = voice.ear.last_sound = time.time()
            self._on_change()
            await self._say(*prompts.opening(self.board, self.shop))

        @voice.transport.event_handler("on_participant_disconnected")
        async def left(_, participant):
            await self.hang_up()

        @voice.user.event_handler("on_user_turn_stopped")
        async def heard(_, strategy, message):
            clip = voice.ear.take()
            if message.content and message.content.strip() and not self._closing:
                self._prompted = self._hanging = False
                self._job(self._read(message.content.strip(), clip))

        @voice.assistant.event_handler("on_assistant_turn_stopped")
        async def spoke(_, message):
            line, began = message.content, voice.ear.we_began
            voice.ear.we_began = None
            if message.interrupted and line:  # the talker must know what they missed, or it never asks it again
                line = heard_of(line, time.time() - began if began else 0)
                ours = [said for said in voice.context.messages if said["role"] == "assistant"]
                if ours:
                    ours[-1]["content"] = line
            if line.strip("…"):
                self._we_said(line)
                logger.info(f"[{self.shop}] caller: {line}")
                # The opening's first line asks nothing, but its second is on the way.
                self._hanging = "?" not in line and not message.interrupted and len(self.said) > 1
                self._stuck = False
                self._on_change()
                await self._carry_on()

        @voice.latency.event_handler("on_latency_measured")
        async def measured(_, seconds):
            self.delays.append(seconds)

        @voice.worker.event_handler("on_pipeline_finished")
        async def finished(_, frame):
            if isinstance(frame, EndFrame):  # we said goodbye, rather than being cut off
                self._we_said(self.speech.closing)
            self._over()
            await self._delete_room()

        @voice.worker.event_handler("on_pipeline_error")
        async def broke(_, frame):
            logger.error(f"[{self.shop}] {frame.error}")

    def _we_said(self, line: str) -> None:
        self.talk.append({"who": "caller", "text": line})
        self._job(self._english(line))
        self._job(self._subtitles())

    async def _instructions(self, talk: list[dict]) -> str:
        """What the talker is told before each reply. It goes by our last line and what they said to that."""
        ours = [line for line in talk if line["role"] == "assistant"]
        last = ours[-1:] + [line for line in talk[-1:] if line["role"] == "user"]
        english = await asyncio.gather(*(self._english(line["content"], TRANSLATE_SECS) for line in last))
        in_english = [{**line, "content": text} for line, text in zip(last, english, strict=True)]
        return prompts.caller(self.board, self.shop, in_english)

    async def _english(self, text: str, patience: float | None = None) -> str:
        """The rules and the reader know Hindi and English. A line in another language is translated, once.

        If that fails or takes too long, they get the line as it is: a figure is still a figure.
        """
        line = text.rstrip("…")
        if (
            self.language == HINDI or not LETTERS.search(line) or line[:1] == "("
        ):  # a note from us is in English already
            return text
        if line not in self._translations:
            self._translations[line] = asyncio.create_task(translate([line], self.language))
        try:
            [english] = await asyncio.wait_for(asyncio.shield(self._translations[line]), patience)
        except (SarvamError, TimeoutError):
            return text
        if text not in self.english:
            self.english[text] = english + text[len(line) :]
            self._on_change()
        return self.english[text]

    async def _subtitles(self) -> None:
        """A Hindi shop's lines in English, for the customer alone. What fails goes along with the next line."""
        if self.language != HINDI:
            return
        async with self._translating:
            said = [line["text"] for line in self.talk]
            quotes = [answer.quote for answer in self.board.shops[self.shop].answers.values()]
            new = [text for text in dict.fromkeys(said + quotes) if LETTERS.search(text) and text not in self.english]
            if not new:
                return
            try:
                self.english |= zip(new, await translate(new, HINDI), strict=True)
            except SarvamError:
                return
        self._on_change()

    async def _read(self, reply: str, clip: bytes = b"") -> None:
        reply = mend_numbers(reply)
        logger.info(f"[{self.shop}] shop:   {reply}")
        asked = self.said[-1] if self.said else ""
        self.talk.append({"who": "shop", "text": reply})
        self._job(self._subtitles())
        self._on_change()
        async with self._reading:  # replies are read in the order they were spoken
            asked, own_words, reply = await self._english(asked), reply, await self._english(reply)
            self.board.hear(self.shop, reply, own_words if own_words != reply else "")
            self.clips.append(clip)
            self._unread.append(reply)
            was_open = self.board.pending(self.shop)
            column = self.board.shops[self.shop]
            when = next((q.id for q in self.board.questions.values() if q.kind == "when"), None)
            column.pushed |= when in column.answers and prompts.asked_for_sooner(asked)
            try:
                found = await self._ask_reader("\n".join(self._unread), asked)
            except SarvamError:
                return  # read again together with the next reply
            found = await self._look_again(found, "\n".join(self._unread), asked)
            self._unread.clear()
            self._apply(found, asked)
            if not self._charges(found) and nothing_else(reply) and "other" in {q.id for q in was_open}:
                self._try(self.board.record, "other", "No other charges", reply, 0)
            if found["shop_asks"] and not await self._known(found["shop_asks"]) and not self._closing:
                self._try(self.board.ask_customer, found["shop_asks"], found["asks_quote"])
            still_open = self.board.pending(self.shop)
            going_nowhere = still_open == was_open and not self.board.shops[self.shop].asks
            self._stalled = self._stalled + 1 if going_nowhere else 0
        if not still_open or self._stalled >= MAX_STALLED:
            await self._close()
            return
        self._on_change()
        await self._carry_on()

    async def _ask_reader(self, reply: str, asked: str, again: bool = False) -> dict:
        question = prompts.reader_input(self.board, self.shop, asked, reply)
        return await ask_json(prompts.READER, question, prompts.reader_schema(self.board, asked), again)

    def _charges(self, found: dict) -> bool:
        """Whether the reader found something that costs extra, or may do."""
        extras = {q.id for q in self.board.questions.values() if q.kind in ("extra", "maybe")}
        return any(c["kind"] in ("costs_money", "only_if_needed") for c in found["new_conditions"]) or any(
            a["question_id"] in extras and a["status"] in ("costs_money", "only_if_needed") for a in found["answers"]
        )

    async def _look_again(self, found: dict, reply: str, asked: str) -> dict:
        """The reader at times overlooks a charge, and then that shop looks cheaper than it is."""
        if self._charges(found) or not names_an_extra(reply):
            return found
        try:
            second = await self._ask_reader(reply, asked, True)
        except SarvamError:
            return found
        return second if self._charges(second) else found

    async def _known(self, question: str) -> bool:
        """Whether the talker can answer this by itself, if only by saying that the customer doesn't know either."""
        state = {
            "customer_needs": self.board.request, "known_facts": self.board.details, "shopkeeper_asks": question
        }  # fmt: skip
        try:
            return (await decide(state, answer=prompts.KNOWN))["answer"] != "missing"
        except SarvamError:
            return False  # better to ask the customer once too often than to leave the shop without an answer

    async def _carry_on(self) -> None:
        """If our last line asked nothing and there is now something to ask, speak up instead of waiting."""
        waiting = self._reading.locked() or self.board.shops[self.shop].asks
        if self._hanging and not waiting and not self._closing and self.board.pending(self.shop):
            self._hanging = False
            # Asked by the code, as a talker that thinks it is done would only say so again, for ever.
            await self._say(prompts.next_question(self.board, self.shop))

    async def _speak_up(self) -> None:
        """The line has gone quiet. Say something once, and if that changes nothing, end the call."""
        if self.voice.ear.our_turn:  # our reply never came, so a request to Sarvam has failed or is hanging
            if self._stuck:
                return await self.hang_up()
            self._stuck = True
            await self.voice.worker.queue_frames([InterruptionFrame()])  # or a hanging request would block the retry
            if not self._closing:
                await self._say(*self._next_lines())
        elif self.board.shops[self.shop].asks:
            self._holds += 1
            if self._holds > MAX_HOLDS:
                await self.tell("The customer isn't sure.")
            else:
                await self._say(self.speech.hold)
        elif self._prompted:
            await self._close()
        else:
            self._prompted = True
            await self._say(self.speech.still_there)

    def _next_lines(self) -> list[str]:
        if unsaid := prompts.opening(self.board, self.shop)[len(self.said) :]:
            return unsaid
        return [self.speech.hold if self.board.shops[self.shop].asks else prompts.next_question(self.board, self.shop)]

    async def _say(self, *lines: str) -> None:
        await self.voice.worker.queue_frames([TTSSpeakFrame(line) for line in lines])

    async def _nudge(self, note: str) -> None:
        await self.voice.worker.queue_frames(
            [LLMMessagesAppendFrame([{"role": "user", "content": note}], run_llm=True)]
        )

    def _apply(self, found: dict, asked: str) -> None:
        """Write the reader's findings to the board. The board refuses anything the shop didn't say."""
        # The reader at times repeats their own question, or the price, as something new.
        their_question = frozenset(tokens(found["asks_quote"]))
        repeats = {(their_question, None)} | {
            (frozenset(tokens(a["quote"])), a["amount"])
            for a in found["answers"]
            if a["question_id"] == "price" and a["amount"]
        }
        price = self.board.shops[self.shop].answers.get("price")

        def price_again(amount: int | None) -> bool:
            """ "जो विजिटिंग चार्ज है वो 500 है", after they gave 500 as the price."""
            return bool(amount and price and price.amount == amount)

        reply = self.board.shops[self.shop].heard[-1]

        def only_if_needed(item: dict, status: str) -> bool:
            """Their words decide, as it takes a charge off the bill. The reader at times cuts its quote too short."""
            return depends(item["quote"]) or (status == "only_if_needed" and depends(reply))

        # One figure settles one thing, or it would be in the bill twice. So do the words that bring up a charge.
        figures, brought_up, named_a_charge, unasked = set(), [], False, False
        last_question = prompts.last_sentence(asked)
        asked_about = subject(last_question)
        for item in found["new_conditions"]:
            if (frozenset(tokens(item["quote"])), item["amount"] or None) in repeats:
                continue
            name = prompts.charge_name(item["spoken"])
            kind, ask = "extra", prompts.charge_question(name)
            if item["kind"] == "quality":
                kind, ask = "info", item["ask"]
            elif only_if_needed(item, item["kind"]):
                kind, ask = "maybe", prompts.part_question(name)
            elif price_again(item["amount"]):
                continue
            added = self._try(self.board.add_question, item["label"], ask, item["quote"], kind, name)
            if added:
                question, new = added
                if new:
                    logger.info(f"[{self.shop}] NEW QUESTION for every live call: {question.label}")
                amount = _rupees(item["kind"], item["amount"])
                self._try(self.board.record, question.id, item["value"], item["quote"], amount)
                figures.add(amount)
                brought_up.append(subject(item["quote"]))
                named_a_charge |= question.kind != "info"
                about_it = subject(f"{question.label} {question.spoken}") & asked_about
                unasked |= question.kind == "extra" and amount != 0 and not about_it

        # What is still open comes first, so the cost of an extra can't replace the price they gave earlier.
        still_open = [q.id for q in self.board.pending(self.shop)]
        place = {name: n for n, name in enumerate(still_open)} | {"other": len(still_open) + 1}
        asked_if_that_is_all = any(q.id == "other" for q in prompts.listed(self.board, asked))
        for answer in sorted(found["answers"], key=lambda a: place.get(a["question_id"], len(still_open))):
            name, status, amount = answer["question_id"], answer["status"], _rupees(answer["status"], answer["amount"])
            question, about = self.board.questions[name], subject(answer["quote"])
            if status == "not_mentioned" or (amount and amount in figures):
                continue
            if not amount and any(about <= words for words in brought_up):
                continue
            asks_about_it = their_question.issuperset(tokens(answer["quote"]))
            if asks_about_it and not amount and question.kind != "when":
                continue  # "घर कहाँ है आपका?" is no refusal, and "कॉइल में है कि कंडेंसर में?" names no price
            named = subject(f"{question.label} {question.spoken}") & (about | asked_about)
            if amount == 0 and not named and (question.raised_by or asked_if_that_is_all):
                name = "other"  # "nothing more" doesn't make a charge free that neither side has just named
            if name == "other" and (not asked_if_that_is_all or price_again(amount) or (named_a_charge and not amount)):
                continue  # the charges they named have rows of their own
            refused = status == "refused" and not amount  # a figure is not a refusal
            if name == "price" and amount == 0 and question.label == "Price":
                continue  # checking what is wrong can be free, but not the job itself
            if (
                question.kind == "when"
                and not refused
                and days(reply) is None
                and not prompts.just_asked(question, asked)
            ):
                continue  # "मैं इलेक्ट्रीशियन भेजता हूँ" doesn't say when
            if question.kind == "when" and prompts.GUARANTEE.search(f"{answer['quote']} {last_question}"):
                continue  # "30 दिन" of guarantee
            if question.kind == "extra" and only_if_needed(answer, status):
                ask = prompts.part_question(question.spoken)
                self._try(self.board.add_question, question.label, ask, answer["quote"], "maybe")
            if self._try(self.board.record, name, answer["value"], answer["quote"], amount, refused, last_question):
                if question.kind not in ("when", "info"):
                    figures.add(amount)
                named_a_charge |= question.kind in ("extra", "maybe") and amount != 0
                unasked |= question.kind == "extra" and name != "other" and amount != 0 and not named
        # Whoever is asked what else there is, or brings it up by themselves, names it all in one go. Asked again, they
        # only get annoyed.
        if (unasked or (named_a_charge and asked_if_that_is_all)) and "other" in {
            q.id for q in self.board.pending(self.shop)
        }:
            self._try(self.board.record, "other", "Named above", reply, 0)

    def _try(self, write: Callable, *args):
        try:
            result = write(self.shop, *args)
            logger.info(f"[{self.shop}] board:  {result}")
            return result
        except Rejected as reason:
            logger.info(f"[{self.shop}] refused: {reason}")

    async def _close(self) -> None:
        if not self._closing:
            self._over()
            goodbye = TTSSpeakFrame(self.speech.closing, append_to_context=False)
            goodbye.interruptible = False
            # The talker may be about to ask what the reader has just settled. Drop that unless it has begun.
            drop = [] if self.voice.ear.we_speak else [InterruptionFrame()]
            await self.voice.worker.queue_frames([*drop, goodbye, EndFrame()])

    def _over(self) -> None:
        self._closing = True
        self.ended = self.ended or time.time()
        self.board.finish(self.shop)
        self._on_change()
        self._job(self._subtitles())

    async def _watch(self) -> None:
        """Speaks up when the line goes quiet, and ends a call that nobody joins or that runs too long."""
        made, ear = time.time(), self.voice.ear
        while not self._closing:
            await asyncio.sleep(0.5)
            if self.started is None:
                if time.time() - made > CONNECT_SECS:
                    logger.error(f"[{self.shop}] nobody joined within {CONNECT_SECS} seconds")
                    await self.hang_up()
            elif time.time() - self.started > MAX_CALL_SECS:
                await self._close()
            elif ear.quiet_secs > (REPLY_SECS if ear.our_turn else IDLE_SECS):
                ear.last_sound = time.time()
                await self._speak_up()

    async def _delete_room(self) -> None:
        """Ending the pipeline alone would leave the shopkeeper sitting in an open call."""
        try:
            async with api.LiveKitAPI() as livekit:
                await livekit.room.delete_room(api.DeleteRoomRequest(room=self.room))
        except (api.TwirpError, OSError) as error:  # OSError: LiveKit can't be reached
            logger.debug(f"[{self.shop}] room already gone: {error}")

    def _job(self, work: Coroutine) -> None:
        def done(job: asyncio.Task) -> None:
            self._jobs.discard(job)
            if not job.cancelled() and job.exception():
                logger.opt(exception=job.exception()).error(f"[{self.shop}] reading a reply failed")

        job = asyncio.create_task(work)
        self._jobs.add(job)
        job.add_done_callback(done)


class PracticeShop:
    """An AI shopkeeper for testing, and for anyone trying the demo alone. Always labelled as AI."""

    MODEL = "gemma4"  # from Sarvam's Token Factory, so it doesn't use up the 105B models' rate limit

    def __init__(self, room: str, facts: str, voice: str, language: str = HINDI):

        async def system(_: list[dict]) -> str:
            return prompts.practice_shop(facts, language)

        self.voice = Voice(room, "practice-shop", voice, self.MODEL, system, language, hears_people=False)

        @self.voice.transport.event_handler("on_participant_disconnected")
        async def left(_, participant):
            await self.voice.worker.cancel()

    async def start(self, runner: WorkerRunner) -> None:
        await runner.add_workers(self.voice.worker)
