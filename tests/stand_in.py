"""A stand-in for Sarvam and LiveKit on this computer, for running whole calls with no keys.

    python -m tests.stand_in        then open http://localhost:8000

Everything on our side is real: the pipelines, turn-taking, prompts, reader, board and hanging up. Only the far ends
are made up, so this says nothing about Sarvam's Hindi, hearing or speed.

Sound carries its own words. Each line is spoken as one steady level, and LINES[level] says what the words were.
"""

import asyncio
import base64
import contextlib
import itertools
import json
import re
import struct
import time
from collections import Counter, defaultdict
from types import SimpleNamespace

import numpy as np
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from livekit import api, rtc
from openai import AsyncOpenAI
from pipecat.audio.turn.smart_turn.base_smart_turn import BaseSmartTurn
from pipecat.audio.vad.vad_analyzer import VADAnalyzer
from pipecat.transports.livekit import transport as livekit

from app import call, prompts, server, shopkeepers
from app import sarvam as sarvam_requests
from app.languages import HINDI, SPEECH
from tests.scripted import FAKE_KEYS, IN_ENGLISH, IN_TAMIL, PLAN, TAMIL, NoShopkeepers, answer, condition, found

LETTER = 0.07  # seconds of speech per letter
THINK = 0.3  # seconds each service takes to begin its answer
SILENCE = 0.5  # seconds of quiet that end a reply

LINES: dict[int, str] = {}
MEANING: dict[str, dict] = {}  # what each shopkeeper's line settles, for the reader to find. A Tamil one by its English
ASKS: dict[str, str] = {}  # lines in which the shopkeeper asks the customer something
DECISIONS = {"shop": "yes", "job": "clear", "needed": "now", "answer": "missing"}
faults: Counter[str] = (
    Counter()
)  # how often each should fail: "talker", "reader", "voice", "ears", "translator", "hang"
deleted: list[str] = []
_count = itertools.count()


def spoken(text: str, rate: int) -> bytes:
    level = 50 * (next(_count) % 600 + 1)
    LINES[level] = text
    return struct.pack("<h", level) * int(len(text) * LETTER * rate)


def words(heard: dict[int, float]) -> str:
    """The words in the part of each line that was heard."""
    said = []
    for level, seconds in heard.items():
        line = LINES[level].split()
        said += line[: round(len(line) * seconds / (len(LINES[level]) * LETTER))]
    return " ".join(said)


class Room(livekit.LiveKitTransportClient):
    """One end of a call. The other end is in the same process."""

    rooms: dict[str, list["Room"]] = defaultdict(list)

    @property
    def others(self) -> list["Room"]:
        return [end for end in self.rooms[self._room_name] if end is not self]

    async def setup(self, setup) -> None:
        self._task_manager = setup.task_manager

    async def connect(self) -> None:
        self._disconnect_counter += 1
        if self._connected:
            return
        self._connected, self.heard = True, bytearray()
        self._audio_source = SimpleNamespace(clear_queue=lambda: [end.heard.clear() for end in self.others])
        self.rooms[self._room_name].append(self)
        for end in self.others:
            for one in (end, self):
                await one._participant_connected("them")
                await one._callbacks.on_audio_track_subscribed("them")

    async def disconnect(self) -> None:
        self._disconnect_counter -= 1
        if not self._connected or self._disconnect_counter > 0:
            return
        self._connected = False
        self.rooms[self._room_name].remove(self)
        for end in self.others:
            await end._callbacks.on_participant_disconnected("them")

    async def publish_audio(self, audio: rtc.AudioFrame) -> bool:
        samples = audio.samples_per_channel * 16000 // audio.sample_rate
        for end in self.others:
            end.heard += bytes(audio.data)[:2] * samples
        if not self.others:
            await asyncio.sleep(samples / 16000)
        while any(len(end.heard) > self._params.audio_out_queue_size_ms * 32 for end in self.others):
            await asyncio.sleep(0.01)
        return True

    async def get_next_audio_frame(self):
        """20 ms of sound every 20 ms, silence included, as a real room sends it."""
        due = time.monotonic()
        while True:
            due += 0.02
            await asyncio.sleep(max(0, due - time.monotonic()))
            sound = bytes(self.heard[:640]).ljust(640, b"\0")
            del self.heard[:640]
            if self.others:
                yield SimpleNamespace(frame=rtc.AudioFrame(sound, 16000, 1, 320)), "them"


class Person(Room):
    """Someone answering on a phone. `replies` says what to answer when certain words come through."""

    def __init__(self, room: str, replies: dict[str, str]):
        super().__init__("", "", room, None, self, "person")
        self.replies = replies
        self.lines: list[tuple[str, float]] = []  # each line heard, and how much of it came through

    def __getattr__(self, name: str):
        if name.startswith("on_"):
            return lambda *_: asyncio.sleep(0)  # a person needs none of the transport's events
        raise AttributeError(name)

    def say(self, text: str) -> None:
        for end in self.others:
            end.heard += spoken(text, 16000)

    async def listen(self) -> None:
        level, seconds = 0, 0.0
        async for event, _ in self.get_next_audio_frame():
            now = struct.unpack_from("<h", bytes(event.frame.data), 320)[0]
            if now != level:
                if level:
                    line = LINES[level]
                    self.lines.append((line, seconds / (len(line) * LETTER)))
                    came_through = words({level: seconds})
                    for part, reply in self.replies.items():
                        if part in came_through:
                            self.say(reply)
                level, seconds = now, 0.0
            seconds += 0.02

    async def hears(self, line: str) -> None:
        async with asyncio.timeout(25):
            while line not in dict(self.lines):
                await asyncio.sleep(0.02)


class Meter(VADAnalyzer):
    """Takes any sound for speech."""

    def num_frames_required(self) -> int:
        return 512

    def voice_confidence(self, buffer: bytes) -> float:
        return float(any(buffer))

    def _get_smoothed_volume(self, audio: bytes) -> float:
        return 1.0


class Ending(BaseSmartTurn):
    """Takes a sentence for finished unless it trails off in "..."."""

    def _predict_endpoint(self, sound: np.ndarray) -> dict:
        last = round(float(sound[sound > 0][-1]) * 32768) if sound.any() else 0
        return {"prediction": int(not LINES.get(last, "").endswith("...")), "probability": 1.0}


class Shopkeepers(NoShopkeepers):
    """In this process, because that is where the stand-in's rooms are."""

    def __init__(self):
        self._playing: set[asyncio.Task] = set()

    async def answer(self, room: str, facts: str, voice: str, language: str) -> None:
        job = {"room": room, "facts": facts, "voice": voice, "language": language}
        playing = asyncio.create_task(shopkeepers._play(job))
        self._playing.add(playing)
        playing.add_done_callback(self._playing.discard)


sarvam = FastAPI()


@sarvam.websocket("/hear")
async def hear(ws: WebSocket) -> None:
    await ws.accept()
    await ws.send_json({"event": "session.begin", "request_id": "stand-in"})
    heard, quiet = {}, 0.0
    async for message in ws.iter_json():
        if message["event"] != "audio_input":
            continue
        sound = base64.b64decode(message["audio"])
        seconds = len(sound) / 32000
        level = struct.unpack_from("<h", sound, len(sound) // 4 * 2)[0]
        if level:
            if failing("ears"):
                return await ws.close(1011)
            if not heard:
                await ws.send_json({"event": "vad.speech_start"})
            heard[level], quiet = heard.get(level, 0) + seconds, 0.0
            await ws.send_json({"event": "transcript.partial", "text": words(heard)})
        elif heard:
            quiet += seconds
            if quiet >= SILENCE:
                await ws.send_json({"event": "vad.speech_end"})
                await asyncio.sleep(THINK / 3)
                await ws.send_json({"event": "transcript.final", "text": words(heard)})
                heard = {}


@sarvam.websocket("/speak")
async def speak(ws: WebSocket) -> None:
    await ws.accept()
    text, rate = "", 24000
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # hung up on while speaking
        async for message in ws.iter_json():
            if message["type"] == "config":
                rate = int(message["data"]["speech_sample_rate"])
            elif message["type"] == "text":
                text += message["data"]["text"]
            elif message["type"] == "flush" and text.strip():
                await asyncio.sleep(THINK)
                if failing("voice"):
                    return await ws.close()
                sound = base64.b64encode(spoken(text.strip(), rate)).decode()
                text = ""
                await ws.send_json({"type": "audio", "data": {"audio": sound}})
                await ws.send_json({"type": "event", "data": {"event_type": "final"}})


@sarvam.post("/{version}/chat/completions")
async def think(request: Request):
    body = await request.json()
    system, last = body["messages"][0]["content"], body["messages"][-1]["content"]
    to_english = system in map(prompts.translator, SPEECH)
    await asyncio.sleep(THINK)
    if failing("talker" if body.get("stream") else "translator" if to_english else "reader"):
        return Response(status_code=500)
    while body.get("stream") and faults["hang"] > 0:  # takes the talker's request and never answers
        if await request.is_disconnected():
            faults["hang"] -= 1
        await asyncio.sleep(0.05)
    if to_english:
        lines = re.findall(r"^\d+\. (.+)$", last, re.M)
        return completion("message", json.dumps({f"english_{n}": english(line) for n, line in enumerate(lines, 1)}))
    if not body.get("stream"):
        written = {prompts.PLANNER: PLAN, prompts.wording("ta-IN"): IN_TAMIL}
        reply = written[system] if system in written else reader(last)
        return completion("message", json.dumps(reply, ensure_ascii=False))
    reply = shopkeeper(system, last) if body["model"] == "gemma4" else talker(system, body["messages"])
    pieces = [completion("delta", word) for word in re.findall(r"\S+\s*", reply)]
    lines = [f"data: {json.dumps(piece)}\n\n" for piece in pieces] + ["data: [DONE]\n\n"]
    return StreamingResponse(iter(lines), media_type="text/event-stream")


@sarvam.post("/v2/systemone")
async def decide(request: Request) -> dict:
    questions = (await request.json())["questions"]
    return {"answers": {name: {"type": "choice", "choice": DECISIONS[name]} for name in questions}}


def english(line: str) -> str:
    for speech in SPEECH.values():
        for ours, theirs in (
            (speech.charge, "Will {} be included in this, or will it be separate?"),
            (speech.how_much, "How much will {} cost?"),
        ):
            if named := re.fullmatch(re.escape(ours).replace(r"\{\}", "([ -~]+)"), line):
                return theirs.format(named[1])
    return IN_ENGLISH.get(line, "(not written out in English)")


def failing(service: str) -> bool:
    faults[service] -= 1
    return faults[service] >= 0


def completion(part: str, text: str) -> dict:
    choice = {"index": 0, part: {"role": "assistant", "content": text}, "finish_reason": None}
    return {"id": "stand-in", "object": "chat.completion", "created": 0, "model": "stand-in", "choices": [choice]}


@sarvam.post("/twirp/livekit.RoomService/DeleteRoom")
async def delete_room(request: Request) -> Response:
    deleted.append(api.DeleteRoomRequest.FromString(await request.body()).room)
    return Response(media_type="application/protobuf")


def talker(system: str, talk: list[dict]) -> str:
    """Asks the next open thing, taking whatever it asked last as answered."""
    speech = TAMIL if "Tamil" in system else SPEECH[HINDI]
    if "already checking this" in system or talk[-1]["content"] in ASKS:
        return speech.checking
    todo = system.split("Ask this now:")[1].split("How to talk:")[0]
    asks = []
    for ask in re.findall("^- (.+)$", todo, re.M):
        label = ask.split(":")[0]
        if "Ask how much" in ask:
            ask = speech.how_much.format(label)
        elif "once more" in ask:
            ask = f"{speech.again} {label}?"
        elif "Say only" in ask:
            ask = speech.ok
        asks.append(ask)
    last = next((line["content"] for line in reversed(talk) if line["role"] == "assistant"), "")
    return next((ask for ask in asks if ask not in last), speech.ok)


def shopkeeper(system: str, heard: str) -> str:
    """Answers from the facts it was given, in the plainest words."""
    price = int(re.search(r"Price: (\d+)", system)[1])
    extra, cost = re.search(r"- (.+) is (?:(\d+) rupees extra|included)", system).groups()
    when = re.search(r"Can be done: (.+)\.", system)[1]
    if extra in heard and cost:
        hindi, tamil, english = f"{extra} का {cost} रुपये।", f"{extra}-க்கு {cost} ரூபாய்.", f"{cost} rupees for {extra}."
        means = {extra: (f"₹{cost}", int(cost))}
    elif extra in heard:
        hindi, tamil, english = f"{extra} इसी में है।", f"{extra} இதுலயே வந்துடும்.", f"{extra} is included in this."
        means = {extra: ("Included", 0)}
    elif "तक" in heard or "முடி" in heard:
        hindi, tamil, english = f"{when} तक हो जाएगा।", f"{when} முடிஞ்சிடும்.", f"It will be done {when}."
        means = {"When": (when, None)}
    elif "और कोई चार्ज" in heard or "வேற ஏதாவது" in heard:
        hindi, tamil, english = "नहीं जी, बस इतना ही।", "இல்லங்க, அவ்வளவுதான்.", "No, that's all."
        means = {"Other charges": ("None", 0)}
    elif "कितन" in heard or "எவ்வளவு" in heard:
        hindi, tamil, english = f"{price} रुपये लगेंगे।", f"{price} ரூபாய் ஆகும்.", f"It will be {price} rupees."
        means = {"Price": (f"₹{price}", price)}
        if "Mention that it is separate" in system:
            hindi, tamil = f"{price} रुपये, {extra} का अलग से।", f"{price} ரூபாய், {extra} தனி."
            english = f"{price} rupees, {extra} is extra."
            means[extra] = ("Extra", None)
    else:
        hindi, tamil, english, means = "हाँ जी, बोलिए।", "சொல்லுங்க.", "Tell me.", {}
    IN_ENGLISH[hindi] = IN_ENGLISH[tamil] = english
    MEANING[hindi] = MEANING[english] = means
    return tamil if "Tamil" in system else hindi


def reader(prompt: str) -> dict:
    known = {label: name for name, label in re.findall(r"^- (\w+) \((.+?)\): ", prompt, re.M)}
    reply = prompt.split("NEW REPLY: ")[1]
    line, asks = next(((line, asks) for line, asks in ASKS.items() if line in reply), ("", None))
    result = found(shop_asks=asks, asks_quote=line)
    for line, means in MEANING.items():
        if line in reply:
            for label, (value, amount) in means.items():
                if label in known:
                    result["answers"].append(answer(known[label], value, amount, line))
                else:
                    result["new_conditions"].append(condition(label, label, value, amount, line))
    return result


@contextlib.asynccontextmanager
async def running():
    """Start the stand-in and point the app at it."""
    stand_in = uvicorn.Server(uvicorn.Config(sarvam, port=0, log_level="error"))
    stand_in.capture_signals = contextlib.nullcontext  # Ctrl+C belongs to the app
    serving = asyncio.create_task(stand_in.serve())
    while not stand_in.started:
        await asyncio.sleep(0.01)
    here = f"127.0.0.1:{stand_in.servers[0].sockets[0].getsockname()[1]}"

    class Hearing(call.SarvamRealtimeSTTService):
        def __init__(self, **options):
            super().__init__(base_url=f"ws://{here}/hear", **options)

    class Speaking(call.SarvamTTSService):
        def __init__(self, **options):
            super().__init__(url=f"ws://{here}/speak", **options)

    class Thinking(call.SarvamLLMService):
        _DEFAULT_BASE_URL = f"http://{here}"

    client = AsyncOpenAI(api_key="test", base_url=f"http://{here}/v2", max_retries=0)
    with pytest.MonkeyPatch.context() as swap:
        for name, value in (FAKE_KEYS | {"LIVEKIT_URL": f"http://{here}"}).items():
            swap.setenv(name, value)
        swap.setattr(call, "SarvamRealtimeSTTService", Hearing)
        swap.setattr(call, "SarvamTTSService", Speaking)
        swap.setattr(call, "SarvamLLMService", Thinking)
        swap.setattr(call, "SileroVADAnalyzer", Meter)
        swap.setattr(call, "LocalSmartTurnAnalyzerV3", Ending)
        swap.setattr(livekit, "LiveKitTransportClient", Room)
        swap.setattr(server, "shopkeepers", Shopkeepers())
        swap.setattr(sarvam_requests, "_client", lambda: client)
        swap.setattr(sarvam_requests, "URL", f"http://{here}")
        yield
    Room.rooms.clear()
    stand_in.should_exit = True
    await serving


async def main() -> None:
    async with running():
        await uvicorn.Server(uvicorn.Config("app.server:app", port=8000)).serve()


if __name__ == "__main__":
    asyncio.run(main())
