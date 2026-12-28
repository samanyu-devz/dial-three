"""Whole calls through the real pipelines, against the stand-in for Sarvam and LiveKit. Speech is sped up."""

import asyncio
import weakref

import pytest
from pipecat.workers.runner import WorkerRunner

from app import call, prompts, server
from app.board import Board, Question
from app.languages import HINDI, SPEECH
from tests import practice, stand_in
from tests.scripted import IN_ENGLISH, IN_TAMIL, PLAN
from tests.stand_in import ASKS, MEANING, Person, faults

PRICE, WHEN, BRAND = "600 रुपये लगेंगे।", "कल सुबह हो जाएगा।", "कौन सी कंपनी का है?"
MEANING[PRICE] = {"Price": ("₹600", 600)}
MEANING[WHEN] = {"When": ("Tomorrow morning", None)}
ASKS[BRAND] = "Which company made the AC?"
ANSWERS = {"कितना लगेगा?": PRICE, "कब तक": WHEN}

PRICE_IN_TAMIL, WHEN_IN_TAMIL, WELL = "600 ரூபாய் ஆகும்.", "நாளைக்கு காலையில முடிஞ்சிடும்.", "பாருங்க, அது வந்து..."
IN_ENGLISH |= {
    PRICE_IN_TAMIL: "It will be 600 rupees.",
    WHEN_IN_TAMIL: "It will be done tomorrow morning.",
    WELL: "Look, that is...",
}  # fmt: skip
MEANING[PRICE_IN_TAMIL] = MEANING[IN_ENGLISH[PRICE_IN_TAMIL]] = MEANING[PRICE]
MEANING[IN_ENGLISH[WHEN_IN_TAMIL]] = MEANING[WHEN]
ANSWERS_IN_TAMIL = {"எவ்வளவு ஆகும்?": PRICE_IN_TAMIL, "முடியுமா?": WHEN_IN_TAMIL}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(stand_in, "LETTER", 0.02)
    monkeypatch.setattr(stand_in, "THINK", 0.1)
    monkeypatch.setattr(stand_in, "SILENCE", 0.3)
    monkeypatch.setattr(call, "LETTERS_A_SEC", 50)
    monkeypatch.setattr(call, "IDLE_SECS", 3)
    monkeypatch.setattr(call, "REPLY_SECS", 2)
    faults.clear()


def phone(replies: dict[str, str], act=None, language: str = HINDI) -> tuple[call.Call, Person]:
    """Call one person, who gives these replies and does what `act` says, until the call ends by itself."""

    async def run():
        questions = [
            Question("price", "Price", "सर्विस का कितना लगेगा?", "price"),
            Question("when", "When", "कब तक हो जाएगा?", "when"),
        ]
        board = Board("1.5 टन AC की सर्विस करवानी है।", ["1.5 ton"], questions, ["A"])
        board.shops["A"].language, board.wording = language, {"ta-IN": IN_TAMIL}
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
    assert line == prompts.opening(made.board, "A")[0] and share > 0.95
    assert settled(made) and made.talk[-1]["text"] == SPEECH[HINDI].closing
    assert all(len(clip) < 32000 * 4 for clip in made.clips), "the hello is not part of the first answer"


def over_our_question(words: str) -> tuple[call.Call, float]:
    """Say this while the AI asks the price. Returns how much of the question still came through."""

    async def act(person, made):
        await person.hears(prompts.opening(made.board, "A")[0])
        await asyncio.sleep(0.2)
        person.say(words)

    made, person = phone(ANSWERS | {"एक मिनट": "ठीक है, मैं रुकता हूँ"}, act)
    return made, dict(person.lines[:2])[prompts.opening(made.board, "A")[1]]


def test_a_nod_over_our_line_neither_stops_us_nor_counts_as_an_answer():
    made, share = over_our_question("हाँ जी")
    assert share > 0.95 and settled(made)
    assert "हाँ जी" not in [line["text"] for line in made.talk]


def test_real_words_stop_us_and_what_they_missed_is_asked_again():
    made, share = over_our_question("रुकिए, अभी दुकान पर ग्राहक है")
    assert share < 0.95 and settled(made)
    cut = made.said[1]
    assert cut.endswith("…") and "कितना लगेगा?" not in cut
    assert "कितना लगेगा?" in made.said[2]


def test_a_pause_in_the_middle_of_a_sentence_is_not_the_end_of_it():
    async def act(person, made):
        await person.hears(prompts.opening(made.board, "A")[1])
        person.say("देखिए, वो तो...")
        await asyncio.sleep(1.2)
        person.say(PRICE)

    made, _ = phone({"कब तक": WHEN}, act)
    assert made.board.shops["A"].heard[0].endswith(PRICE) and settled(made)


@pytest.mark.parametrize("service, times", [("talker", 3), ("hang", 1), ("voice", 1), ("reader", 2), ("ears", 1)])
def test_a_failed_service_does_not_leave_the_line_dead(service, times):
    faults[service] = times
    made, person = phone(ANSWERS)
    assert settled(made)
    assert [line for line, _ in person.lines[:2]] == prompts.opening(made.board, "A")


@pytest.mark.parametrize("failures", [0, 6])
def test_a_whole_call_in_tamil(failures):
    """Also if the opening and the price can't be translated: two lines and a reply, each tried twice."""
    faults["translator"] = failures
    made, person = phone(ANSWERS_IN_TAMIL, language="ta-IN")
    assert settled(made) and made.said[:2] == prompts.opening(made.board, "A")
    assert [line for line, _ in person.lines][-1] == SPEECH["ta-IN"].closing
    assert made.english.get(PRICE_IN_TAMIL) == (None if failures else "It will be 600 rupees.")
    assert not failures or faults["translator"] < 0, "or nothing went wrong after all"


def test_a_long_pause_in_a_tamil_sentence_loses_nothing():
    """Nothing tells us there whether a sentence is finished, so we may begin to answer. They go on, and are heard."""

    async def act(person, made):
        await person.hears(prompts.opening(made.board, "A")[1])
        person.say(WELL)
        await asyncio.sleep(1.5)
        person.say(PRICE_IN_TAMIL)

    made, _ = phone({"முடியுமா?": WHEN_IN_TAMIL}, act, "ta-IN")
    assert settled(made)


def test_a_talker_that_thinks_it_is_done_does_not_go_round_in_circles(monkeypatch):
    """Seen live: it said "ठीक है जी।" a hundred times over, each one paid for."""
    monkeypatch.setattr(stand_in, "talker", lambda *_: "ठीक है जी।")
    made, person = phone(ANSWERS)
    assert settled(made)
    assert len(person.lines) <= 6, "the opening's two lines, an OK, the second question, an OK and goodbye"


def test_a_silent_shop_is_asked_once_and_then_left():
    _, person = phone({})
    assert [line for line, _ in person.lines[2:]] == [SPEECH[HINDI].still_there, SPEECH[HINDI].closing]


def test_a_question_for_the_customer_holds_the_line():
    async def act(person, made):
        await person.hears(SPEECH[HINDI].hold)
        person.replies = ANSWERS
        assert await made.tell("Voltas")

    made, _ = phone({"कितना लगेगा?": BRAND}, act)
    assert settled(made) and "Which company made the AC? Voltas" in made.board.details


@pytest.mark.parametrize("number", [1, 6, 7])
def test_two_live_calls_share_what_they_learn(number):
    """Both in Hindi, or one in Hindi and one in Tamil, either way round."""

    async def run():
        async with stand_in.running():
            return await practice.play(number, practice.SESSIONS[number - 1])

    first, second = asyncio.run(run())["calls"]
    for result in (first, second):
        assert result["price_right"] and result["extra_right"] and not result["invented"] and result["delays"]
    assert second["crossed"] and not first["crossed"]


def test_a_finished_call_is_forgotten_but_can_still_be_read_and_heard():
    """Each holds about 40 MB of models and audio, and a small host was full after eight requests."""

    async def run():
        async with stand_in.running(), server.lifespan(server.app):
            session = server.Session("1.5 ton AC service", PLAN, ["A", "B", "C"], [HINDI] * 3)
            server.sessions[session.id] = session
            seat = session.seats[0]
            await session.answer(seat, practice=True)
            pipeline = weakref.ref(seat.call.voice.worker)
            for _ in range(200):
                if pipeline() is None:
                    break
                await asyncio.sleep(0.2)
            assert seat.call.ended and pipeline() is None
            assert session.view()["shops"][0]["state"] == "done"
            assert len(seat.call.clips) == len(session.board.shops["A"].heard) > 0

    asyncio.run(run())
