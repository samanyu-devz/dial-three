"""The web server: the customer's page, the shopkeepers' call page, and live updates between them.

Everything about a request is held in memory and thrown away an hour after it is made.
"""

import asyncio
import gc
import io
import json
import os
import secrets
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

import segno
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pipecat.workers.runner import WorkerRunner
from pydantic import BaseModel, Field, StringConstraints

from app import planner
from app.board import Board
from app.call import Call, token
from app.languages import HINDI, SPEECH
from app.sarvam import SarvamError, transcribe
from app.shopkeepers import Shopkeepers

load_dotenv()
# Conversations are logged below this level, and we promise to delete them. Lower it only while testing.
logger.remove()
logger.add(sys.stderr, level=os.getenv("LOG_LEVEL", "WARNING"), diagnose=False)

KEYS = ["SARVAM_API_KEY", "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"]
WEB = Path(__file__).parent.parent / "web"
KEEP_SECS = 60 * 60
MAX_LIVE_CALLS = 3  # three Tamil calls make about 50 of the 60 requests a minute Sarvam allows on its 105B models
MAX_AUDIO_BYTES = 2_000_000
AUDIO_TYPES = {"audio/webm", "audio/mp4", "audio/ogg", "audio/wav"}


class Allowance:
    """Caps how often strangers can spend our credits in a day: all of them together, and each one."""

    def __init__(self, limit: int, each: int):
        self._limit, self._each, self._used = limit, each, deque()

    def spend(self, request: Request) -> None:
        # Behind a host's proxy, only this header says who the visitor is.
        visitor = request.headers.get("x-real-ip") or request.client.host
        while self._used and self._used[0][0] < time.time() - 86400:
            self._used.popleft()
        if len(self._used) >= self._limit:
            raise HTTPException(429, "Today's limit for this demo has been reached. Try again tomorrow.")
        if sum(who == visitor for _, who in self._used) >= self._each:
            raise HTTPException(429, "You've used your share of today's demo calls. Try again tomorrow.")
        self._used.append((time.time(), visitor))


REQUESTS_PER_DAY = int(os.getenv("REQUESTS_PER_DAY", "30"))
REQUESTS_PER_VISITOR = int(os.getenv("REQUESTS_PER_VISITOR", "5"))
requests_allowed = Allowance(REQUESTS_PER_DAY, REQUESTS_PER_VISITOR)
voice_notes_allowed = Allowance(REQUESTS_PER_DAY * 2, REQUESTS_PER_VISITOR * 2)


@dataclass
class Seat:
    """One of the three shops, reachable by its own private link."""

    name: str
    link: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    call: Call | None = None
    practice: bool = False


class Session:
    def __init__(self, text: str, plan: dict, names: list[str], languages: list[str]):
        self.id = secrets.token_urlsafe(16)
        self.text, self.plan = text, plan
        self.board: Board = planner.make_board(plan, names, languages)
        self.seats = [Seat(name) for name in names]
        self.created = time.time()
        self._changed = asyncio.Event()

    def touch(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def changes(self):
        """The whole state now, and again after every change."""
        while self.id in sessions:
            changed = self._changed
            yield f"data: {json.dumps(self.view(), ensure_ascii=False)}\n\n"
            try:
                await asyncio.wait_for(changed.wait(), 15)
            except TimeoutError:
                pass

    def view(self) -> dict:
        board = self.board.snapshot()
        for seat, shop in zip(self.seats, board["shops"], strict=True):
            shop |= {
                "link": seat.link,
                "practice": seat.practice,
                "state": self._state(seat, shop["live"]),
                "seconds": seat.call.seconds if seat.call else 0,
                "talk": seat.call.talk if seat.call else [],
                "english": seat.call.english if seat.call else {},
            }
        return {"text": self.text, "public_url": _public_url(), **board}

    @staticmethod
    def _state(seat: Seat, live: bool) -> str:
        if seat.call is None:
            return "ringing" if live else "skipped"
        if live:
            return "talking" if seat.call.started else "connecting"
        return "done" if seat.call.talk else "failed"

    async def answer(self, seat: Seat, practice: bool = False) -> str:
        """Put our caller on the line, as the shop picks up. Returns the room to meet in."""
        if seat.call or not self.board.shops[seat.name].live:
            raise HTTPException(409, "This call has already been answered.")
        if (
            sum(s.call is not None and s.call.ended is None for x in sessions.values() for s in x.seats)
            >= MAX_LIVE_CALLS
        ):
            raise HTTPException(503, "Every line is busy. Try again in a minute.")
        room = f"shop-{secrets.token_hex(8)}"
        seat.practice = practice
        seat.call = Call(self.board, seat.name, room, self.touch)
        runner = WorkerRunner(handle_sigint=False)
        await seat.call.start(runner)
        if practice:
            n, language = self.seats.index(seat), self.board.shops[seat.name].language
            facts, voice = planner.practice_facts(self.plan, n), SPEECH[language].shopkeepers[n]
            await shopkeepers.answer(room, facts, voice, language)
        line = asyncio.create_task(_run(runner, seat.call))
        lines.add(line)
        line.add_done_callback(lines.discard)
        self.touch()
        return room

    async def close(self) -> None:
        sessions.pop(self.id, None)
        self.touch()
        for seat in self.seats:
            if seat.call and not seat.call.ended:
                await seat.call.hang_up()


async def _run(runner: WorkerRunner, call: Call) -> None:
    """A runner never forgets a finished call, models and all, so each call has its own and is let go afterwards."""
    await runner.run()
    del runner
    call.release()
    await asyncio.sleep(1)  # the call's last jobs notice within half a second that it is over
    gc.collect()  # Python can't see how big the models are, so it is in no hurry


sessions: dict[str, Session] = {}
lines: set[asyncio.Task] = set()  # the calls now running
shopkeepers = Shopkeepers()


async def _forget_old_sessions() -> None:
    while True:
        await asyncio.sleep(60)
        for session in [s for s in sessions.values() if s.created < time.time() - KEEP_SECS]:
            await session.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    if missing := [key for key in KEYS if not os.getenv(key)]:
        raise RuntimeError(f"Fill these in in the .env file, then start again: {', '.join(missing)}")
    forgetting = asyncio.create_task(_forget_old_sessions())
    await shopkeepers.open()
    yield
    for session in list(sessions.values()):
        await session.close()
    jobs = [forgetting, *lines]
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)
    await shopkeepers.close()


app = FastAPI(title="Dial Three", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class NewRequest(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=400)]
    shops: Annotated[list[ShortText], Field(min_length=3, max_length=3)]
    languages: Annotated[list[Literal[tuple(SPEECH)]], Field(min_length=3, max_length=3)] = [HINDI] * 3


class Needed(BaseModel):
    within: Annotated[int, Field(ge=0, le=365)] | None  # days from today. None: no rush


class Reply(BaseModel):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _public_url() -> str:
    """Where phones can reach us, when that isn't the address the customer is using."""
    return os.getenv("PUBLIC_URL", "").rstrip("/")


def _session(session_id: str) -> Session:
    if session := sessions.get(session_id):
        return session
    raise HTTPException(404, "This request has expired. Start a new one.")


def _seat(session_id: str, number: int) -> tuple[Session, Seat]:
    session = _session(session_id)
    if 0 <= number < len(session.seats):
        return session, session.seats[number]
    raise HTTPException(404, "No such shop.")


def _shop(link: str) -> tuple[Session, Seat]:
    for session in sessions.values():
        for seat in session.seats:
            if secrets.compare_digest(seat.link.encode(), link.encode()):
                return session, seat
    raise HTTPException(404, "This call link has expired.")


@app.get("/s/{link}")
def shop_page(link: str):
    return FileResponse(WEB / "shop.html")


@app.post("/api/requests", status_code=201)
async def start_request(new: NewRequest, request: Request) -> dict:
    if len(set(new.shops)) < 3:
        raise HTTPException(422, "Give each shop a different name.")
    requests_allowed.spend(request)
    try:
        plan = await planner.plan(new.text, new.languages)
    except planner.NotAnEnquiry as problem:
        raise HTTPException(422, str(problem)) from None
    except SarvamError:
        raise HTTPException(502, "Couldn't work out the questions to ask. Try again.") from None
    session = Session(new.text, plan, new.shops, new.languages)
    sessions[session.id] = session
    return {"id": session.id}


@app.post("/api/voice-note")
async def voice_note(request: Request) -> dict:
    kind = request.headers.get("content-type", "").split(";")[0]
    if kind not in AUDIO_TYPES:
        raise HTTPException(415, "That recording format isn't supported. Type your request instead.")
    audio = bytearray()
    async for chunk in request.stream():
        audio += chunk
        if len(audio) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "That recording is too long. Keep it under 30 seconds.")
    voice_notes_allowed.spend(request)
    try:
        return {"text": await transcribe(bytes(audio), kind)}
    except SarvamError:
        raise HTTPException(502, "Couldn't make out that recording. Try again, or type it.") from None


@app.get("/api/requests/{session_id}/events")
async def events(session_id: str) -> StreamingResponse:
    return StreamingResponse(
        _session(session_id).changes(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.post("/api/requests/{session_id}/needed", status_code=204)
async def change_deadline(session_id: str, needed: Needed) -> None:
    """The customer knows better than we do how soon they need it."""
    session = _session(session_id)
    session.board.within = needed.within
    session.touch()


@app.post("/api/requests/{session_id}/shops/{number}/practice", status_code=204)
async def use_practice_shop(session_id: str, number: int) -> None:
    session, seat = _seat(session_id, number)
    await session.answer(seat, practice=True)


@app.post("/api/requests/{session_id}/shops/{number}/skip", status_code=204)
async def skip_shop(session_id: str, number: int) -> None:
    session, seat = _seat(session_id, number)
    await _skip(session, seat)


@app.post("/api/requests/{session_id}/shops/{number}/tell", status_code=204)
async def tell_shop(session_id: str, number: int, reply: Reply) -> None:
    _, seat = _seat(session_id, number)
    if not seat.call or not await seat.call.tell(reply.answer):
        raise HTTPException(409, f"{seat.name} is no longer waiting for this.")


@app.get("/api/requests/{session_id}/shops/{number}/clips/{turn}.wav")
def clip(session_id: str, number: int, turn: int) -> Response:
    _, seat = _seat(session_id, number)
    if not seat.call or not 0 <= turn < len(seat.call.clips) or not seat.call.clips[turn]:
        raise HTTPException(404, "No recording for this answer.")
    return Response(seat.call.clips[turn], media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.get("/api/requests/{session_id}/shops/{number}/qr")
def qr(session_id: str, number: int, request: Request) -> Response:
    _, seat = _seat(session_id, number)
    image = io.BytesIO()
    home = _public_url() or str(request.base_url).rstrip("/")
    segno.make(f"{home}/s/{seat.link}", micro=False).save(image, kind="svg", border=2, light="#fff", omitsize=True)
    return Response(image.getvalue(), media_type="image/svg+xml")


@app.get("/api/shops/{link}")
def shop_details(link: str) -> dict:
    session, seat = _shop(link)
    shop = session.board.shops[seat.name]
    return {
        "text": session.text,
        "language": shop.language,
        "extra": session.plan["typical_extra"],
        "state": session._state(seat, shop.live),
    }


@app.post("/api/shops/{link}/answer")
async def answer_call(link: str) -> dict:
    session, seat = _shop(link)
    room = await session.answer(seat)
    return {"url": os.environ["LIVEKIT_URL"], "token": token(room, "shop")}


@app.post("/api/shops/{link}/decline", status_code=204)
async def decline_call(link: str) -> None:
    session, seat = _shop(link)
    if not seat.call:  # or the same link, open on a second phone, would cut off whoever answered
        await _skip(session, seat)


async def _skip(session: Session, seat: Seat) -> None:
    if seat.call:
        await seat.call.hang_up()
    else:
        session.board.finish(seat.name)
        session.touch()


app.mount("/", StaticFiles(directory=WEB, html=True))  # the customer's page, and the recorded session if there is one
