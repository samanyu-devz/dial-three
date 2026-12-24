import asyncio

import pytest
from pipecat.frames.frames import EndFrame, TTSSpeakFrame

from app import prompts
from app.board import Board, Question
from app.call import Call


@pytest.fixture
def calls(monkeypatch):
    """Two calls sharing a board, with nothing connected. `replies` is what the reader will report next."""
    for name in ("SARVAM_API_KEY", "LIVEKIT_API_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.invalid")

    async def build():
        board = Board("AC की सर्विस करवानी है।", ["1.5 ton"], [Question("price", "Price", "कितना लगेगा?", "price")], ["A", "B"])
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
        await a._read("600 लगेगा, गैस अलग है", "")
        assert GAS["ask"] in prompts.caller(board, "B")
        assert "Ask how much" in prompts.caller(board, "A")
        assert not a.sent and not b.sent

    asyncio.run(run())


def test_call_ends_only_when_everything_is_known(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(600, "600 लगेगा")])]
        await a._read("600 लगेगा", "")
        assert [type(f) for f in a.sent] == [TTSSpeakFrame, EndFrame]
        assert a.sent[0].text == prompts.CLOSING and not a.sent[0].interruptible
        assert not board.shops["A"].live and board.shops["B"].live

    asyncio.run(run())


def test_an_invented_price_is_refused_and_asked_again(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(500, "600 लगेगा")])]
        await a._read("600 लगेगा", "")
        assert not board.shops["A"].answers and not a.sent
        assert [q.id for q in board.pending("A")] == ["price"]

    asyncio.run(run())
