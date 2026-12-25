"""Whole calls through the real pipelines, against the stand-in for Sarvam and LiveKit. Speech is sped up."""

import asyncio

import pytest
from pipecat.workers.runner import WorkerRunner

from app import call, prompts
from app.board import Board, Question
from tests import practice, stand_in
from tests.stand_in import ASKS, MEANING, Person, faults

PRICE, WHEN, BRAND = "600 रुपये लगेंगे।", "कल सुबह हो जाएगा।", "कौन सी कंपनी का है?"
MEANING[PRICE] = {"Price": ("₹600", 600)}
MEANING[WHEN] = {"When": ("Tomorrow morning", None)}
ASKS[BRAND] = "Which company made the AC?"
ANSWERS = {"कितना लगेगा?": PRICE, "कब तक": WHEN}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(stand_in, "LETTER", 0.02)
    monkeypatch.setattr(stand_in, "THINK", 0.1)
    monkeypatch.setattr(stand_in, "SILENCE", 0.3)
    monkeypatch.setattr(call, "IDLE_SECS", 3)
    monkeypatch.setattr(call, "REPLY_SECS", 2)
    faults.clear()


def phone(replies: dict[str, str], act=None) -> tuple[call.Call, Person]:
    """Call one person, who gives these replies and does what `act` says, until the call ends by itself."""

    async def run():
        questions = [
            Question("price", "Price", "सर्विस का कितना लगेगा?", "price"),
            Question("when", "When", "कब तक हो जाएगा?"),
        ]
        board = Board("1.5 टन AC की सर्विस करवानी है।", ["1.5 ton"], questions, ["A"])
        async with stand_in.running():
            runner = WorkerRunner(handle_sigint=False)
            made = call.Call(board, "A", "room")
            await made.start(runner)
            calls = asyncio.create_task(runner.run())
            person = Person("room", replies)
            await person.connect()
            listening = asyncio.create_task(person.listen())
            if act:
                await act(person, made)
            await asyncio.wait_for(calls, 40)
            listening.cancel()
        return made, person

    return asyncio.run(run())


def settled(made: call.Call) -> bool:
    answers = {name: a.value for name, a in made.board.shops["A"].answers.items()}
    return answers == {"price": "₹600", "when": "Tomorrow morning"}


def test_hello_does_not_cut_off_the_line_that_says_we_are_an_ai():
    async def act(person, made):
        await asyncio.sleep(0.1)
        person.say("हैलो जी बोलिए")

    made, person = phone(ANSWERS, act)
    line, share = person.lines[0]
    assert line == prompts.opening(made.board) and share > 0.95
    assert settled(made) and made.talk[-1]["text"] == prompts.CLOSING
    assert all(len(clip) < 32000 * 4 for clip in made.clips), "the hello is not part of the first answer"


@pytest.mark.parametrize("service, times", [("talker", 3), ("hang", 1), ("voice", 1), ("reader", 2), ("ears", 1)])
def test_a_failed_service_does_not_leave_the_line_dead(service, times):
    faults[service] = times
    made, person = phone(ANSWERS)
    assert settled(made)
    assert person.lines[0][0] == prompts.opening(made.board)


def test_a_talker_that_thinks_it_is_done_does_not_go_round_in_circles(monkeypatch):
    """Seen live: it said "ठीक है जी।" a hundred times over, each one paid for."""
    monkeypatch.setattr(stand_in, "talker", lambda *_: "ठीक है जी।")
    made, person = phone(ANSWERS)
    assert settled(made)
    assert len(person.lines) <= 5, "the opening, an OK, the second question, an OK and goodbye"


def test_a_silent_shop_is_asked_once_and_then_left():
    _, person = phone({})
    assert [line for line, _ in person.lines[1:]] == [prompts.STILL_THERE, prompts.CLOSING]


def test_a_question_for_the_customer_holds_the_line():
    async def act(person, made):
        await person.hears(prompts.HOLD)
        person.replies = ANSWERS
        assert await made.tell("Voltas")

    made, _ = phone({"कितना लगेगा?": BRAND}, act)
    assert settled(made) and "Which company made the AC? Voltas" in made.board.details


def test_two_live_calls_share_what_they_learn():
    async def run():
        async with stand_in.running():
            return await practice.play(1, practice.SESSIONS[0])

    first, second = asyncio.run(run())["calls"]
    for result in (first, second):
        assert result["price_right"] and result["extra_right"] and not result["invented"] and result["delays"]
    assert second["crossed"] and not first["crossed"]
