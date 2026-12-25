import asyncio
import io
import wave

import pytest
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    EndFrame,
    InputAudioRawFrame,
    InterruptionFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from app import prompts
from app.board import Board, Question
from app.call import Call, Ear
from app.sarvam import SarvamError


@pytest.fixture
def calls(monkeypatch):
    """Two calls sharing a board, with nothing connected. `replies` is what the reader will report next."""
    for name in ("SARVAM_API_KEY", "LIVEKIT_API_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.invalid")

    async def build():
        board = Board(
            "AC की सर्विस करवानी है।", ["1.5 ton"], [Question("price", "Price", "कितना लगेगा?", "price")], ["A", "B"]
        )
        made = {}
        for shop in board.shops:
            call = made[shop] = Call(board, shop, f"room-{shop}")
            call.sent, call.replies = [], []

            async def queue(frames, call=call):
                call.sent += frames

            async def reader(reply, asked, call=call):
                return call.replies.pop(0)

            call.voice.worker.queue_frames, call._ask_reader = queue, reader
        return board, made["A"], made["B"]

    return build


def found(answers=(), new_conditions=(), shop_asks=None):
    return {"answers": list(answers), "new_conditions": list(new_conditions), "shop_asks": shop_asks}


def price(amount, quote):
    return {"question_id": "price", "value": str(amount), "amount": amount, "quote": quote, "refused": False}


GAS = {"label": "Gas charge", "ask": "गैस अलग से लगेगी क्या?", "costs_money": True,
       "value": "Extra", "amount": None, "quote": "गैस अलग है"}  # fmt: skip


def test_a_condition_from_one_call_is_asked_in_the_other(calls):
    async def run():
        board, a, b = await calls()
        assert GAS["ask"] not in prompts.caller(board, "B")
        a.replies = [found([price(600, "600 लगेगा")], [GAS])]
        await a._read("600 लगेगा, गैस अलग है")
        assert GAS["ask"] in prompts.caller(board, "B")
        assert "Ask how much" in prompts.caller(board, "A")
        assert not a.sent and not b.sent

    asyncio.run(run())


def test_call_ends_only_when_everything_is_known(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(600, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert [type(f) for f in a.sent] == [InterruptionFrame, TTSSpeakFrame, EndFrame]
        assert a.sent[1].text == prompts.CLOSING and not a.sent[1].interruptible
        assert not board.shops["A"].live and board.shops["B"].live

    asyncio.run(run())


def test_an_invented_price_is_refused_and_asked_again(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(500, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert not board.shops["A"].answers and not a.sent
        assert [q.id for q in board.pending("A")] == ["price"]

    asyncio.run(run())


def test_the_customer_answers_a_question_from_one_shop(calls):
    async def run():
        board, a, b = await calls()
        a.replies = [found(shop_asks="Which brand?")]
        await a._read("कौन सी कंपनी का है")
        assert board.snapshot()["shops"][0]["asks"] == "Which brand?"
        assert await a.tell("Voltas")
        assert not await a.tell("Voltas"), "only the first answer is passed on"
        assert "Voltas" in a.sent[0].messages[0]["content"] and a.sent[0].run_llm
        assert "Which brand? Voltas" in prompts.caller(board, "B")
        assert not b.sent

    asyncio.run(run())


def test_a_reply_we_could_not_read_is_read_again_with_the_next(calls):
    async def run():
        board, a, _ = await calls()
        seen = []

        async def reader(reply, asked):
            seen.append(reply)
            if len(seen) == 1:
                raise SarvamError
            return found([price(600, "600 लगेगा")])

        a._ask_reader = reader
        await a._read("600 लगेगा")
        assert not board.shops["A"].answers
        await a._read("हाँ जी")
        assert seen[1] == "600 लगेगा\nहाँ जी"
        assert board.shops["A"].answers["price"].turn == 0 and len(a.clips) == 2

    asyncio.run(run())


def test_silence_after_a_line_that_asked_nothing_is_filled(calls):
    async def run():
        board, a, _ = await calls()
        a._hanging = True  # we said "ठीक है जी।" believing the price was settled
        a.replies = [found([price(500, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert a.sent[0].messages[0]["content"] == prompts.QUIET
        assert "say it once more" in prompts.caller(board, "A")

    asyncio.run(run())


def test_a_clip_holds_the_reply_with_a_second_before_it():
    async def run():
        ear = Ear()

        async def push(*_):
            pass

        ear.push_frame = push

        async def hear(byte, seconds):
            for _ in range(seconds * 10):
                frame = InputAudioRawFrame(audio=byte * 3200, sample_rate=16000, num_channels=1)
                await ear.process_frame(frame, FrameDirection.DOWNSTREAM)

        async def notice(event):
            await ear.process_frame(event(), FrameDirection.UPSTREAM)

        await notice(ProposedUserStartedSpeakingFrame)
        await hear(b"\x03", 4)  # hello, said over our opening line
        await notice(ProposedUserStoppedSpeakingFrame)
        await notice(BotStoppedSpeakingFrame)
        await hear(b"\x01", 5)
        await notice(ProposedUserStartedSpeakingFrame)
        await hear(b"\x02", 3)
        with wave.open(io.BytesIO(ear.take())) as clip:
            sound = clip.readframes(clip.getnframes())
        assert (sound.count(b"\x01"), sound.count(b"\x02")) == (32000, 96000)
        assert len(ear.take()) == 44, "nothing left over for the next reply"

    asyncio.run(run())
