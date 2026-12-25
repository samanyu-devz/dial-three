import asyncio
import io
import re
import wave

import pytest
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    EndFrame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMContextFrame,
    ProposedUserStartedSpeakingFrame,
    ProposedUserStoppedSpeakingFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection

from app import prompts
from app.board import Board, Question
from app.call import MAX_STALLED, Call, Ear, LivePrompt
from app.planner import OTHER
from app.sarvam import SarvamError
from tests.scripted import answer, condition, found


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


def price(amount, quote):
    return answer("price", str(amount), amount, quote)


GAS = condition("Gas charge", "गैस", "Extra", None, "गैस अलग है")


def test_a_condition_from_one_call_is_asked_in_the_other(calls):
    async def run():
        board, a, b = await calls()
        question = prompts.charge_question("गैस")
        assert question not in prompts.caller(board, "B")
        a.replies = [found([price(600, "600 लगेगा")], [GAS])]
        await a._read("600 लगेगा, गैस अलग है")
        assert question in prompts.caller(board, "B")
        assert "Ask how much" in prompts.caller(board, "A")
        assert not a.sent and not b.sent

    asyncio.run(run())


def test_both_models_read_a_half_worked_out_figure_right(calls):
    """ "सवा 200" is how the speech recognition writes 225. The talker once said it back as 220."""

    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(225, "225 रुपये")])]
        await a._read("सवा 200 रुपये")
        assert board.total("A")[0] == 225 and a.talk[-1]["text"] == "225 रुपये"

        prompt, seen = LivePrompt(lambda: "rules"), []

        async def push(frame, direction):
            seen.append(frame)

        prompt.push_frame = push
        context = LLMContext([{"role": "assistant", "content": "कितना?"}, {"role": "user", "content": "सवा 200 रुपये"}])
        await prompt.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        assert [m["content"] for m in seen[0].context.messages] == ["rules", "कितना?", "225 रुपये"]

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
        a.replies = [found(shop_asks="Which brand?", asks_quote="कौन सी कंपनी")]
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


def test_what_the_reader_gets_wrong_does_not_reach_the_bill(calls):
    """Each of these came from the real model."""

    async def run():
        board, a, _ = await calls()
        board.questions[OTHER.id] = OTHER
        extra = {**GAS, "amount": 0}  # it writes 0 when the shop says "extra" and no figure
        price_again = condition("Service charge", "सर्विस", "₹600", 600, "600 लगेगा")
        their_question = condition("AC brand", "कंपनी", "Not said", None, "कंपनी कौन सी है")
        a.replies = [found([price(600, "600 लगेगा")], [extra, price_again, their_question], None, "कंपनी कौन सी है")]
        await a._read("600 लगेगा, गैस अलग है। कंपनी कौन सी है?")
        assert list(board.questions) == ["price", "other", "gas"]
        assert [q.id for q in board.pending("A")] == ["gas", "other"], "extra with no figure is not free"

        a.replies = [found([answer("price", "Can't say", None, "देखकर बताएँगे", "refused")])]
        await a._read("गैस का देखकर बताएँगे")
        assert board.total("A") == (600, False), "a refusal does not undo a price they gave"

        a.replies = [found([price(50, "50 लगेंगे"), answer("gas", "₹50", 50, "50 लगेंगे")])]
        await a._read("50 लगेंगे")
        assert board.total("A") == (650, False), "the cost of the extra does not replace the price"

        visit = condition("Visit charge", "विज़िट", "₹200", 200, "विज़िट के 200")
        a.replies = [found([answer("other", "₹200", 200, "विज़िट के 200")], [visit])]
        await a._read("विज़िट के 200")
        assert board.total("A") == (850, False), "a charge with its own row counts once"
        assert [q.id for q in board.pending("A")] == ["other"], "and we still ask whether that is all"

    asyncio.run(run())


def test_a_charge_named_only_under_other_charges_still_counts(calls):
    async def run():
        board, a, _ = await calls()
        board.questions[OTHER.id] = OTHER
        a.talk.append({"who": "caller", "text": OTHER.ask})
        a.replies = [found([price(600, "600 लगेगा"), answer("other", "₹200 visit", 200, "विज़िट के 200")])]
        await a._read("600 लगेगा, विज़िट के 200")
        assert board.total("A") == (800, True)

    asyncio.run(run())


def test_nothing_more_does_not_make_a_named_charge_free(calls):
    """The real model once did this, and the shop was called cheapest without its home visit charge."""

    async def run():
        board, a, _ = await calls()
        board.questions |= {"when": Question("when", "When", "कब तक हो जाएगा?"), OTHER.id: OTHER}
        visit = condition("Home visit", "होम विज़िट", "Extra", None, "होम विज़िट का अलग से चार्ज होगा")
        misfiled = answer("when", "home visit is extra", None, "और होम विज़िट का अलग से चार्ज होगा", "costs_money")
        a.replies = [found([price(800, "800 रुपये लगेंगे"), misfiled], [visit])]
        await a._read("800 रुपये लगेंगे और होम विज़िट का अलग से चार्ज होगा।")
        assert [q.id for q in board.pending("A")] == ["home_visit", "when", "other"], "it says nothing about when"

        a.talk.append({"who": "caller", "text": f"Home visit के 200, ठीक है जी। {OTHER.ask}"})
        nothing_more = answer("home_visit", "No extra charge", 0, "और कोई चार्ज नहीं लगेगा")
        a.replies = [found([nothing_more])]
        await a._read("नहीं, इसके अलावा और कोई चार्ज नहीं लगेगा।")
        assert [q.id for q in board.pending("A")] == ["home_visit", "when"], "it answers only what we asked"
        assert board.total("A") == (800, False)

        del board.shops["A"].answers["other"]
        a.replies = [found([{**nothing_more, "question_id": "price"}])]
        await a._read("नहीं, इसके अलावा और कोई चार्ज नहीं लगेगा।")
        assert board.shops["A"].answers["other"].amount == 0, "even when the reader files it under the price"

        a.talk.append({"who": "caller", "text": "Home visit का कितना लगेगा?"})
        a.replies = [found([{**nothing_more, "quote": "वो फ्री है"}])]
        await a._read("वो फ्री है।")
        assert [q.id for q in board.pending("A")] == ["when"], "unless we have just asked about it"

    asyncio.run(run())


@pytest.mark.parametrize("spoken", ["फ़िल्टर", "फ़िल्टर का पैसा अलग से", "फ़िल्टर अलग से होगा", "फ़िल्टर का खर्चा।"])
def test_a_charge_is_asked_about_by_name(spoken):
    """The real model often adds the rest of the sentence."""
    assert prompts.charge_question(prompts.charge_name(spoken)) == "फ़िल्टर इसी में शामिल है, या उसका अलग से लगेगा?"


def test_any_other_charge_is_only_for_the_reader_to_settle_when_just_asked():
    """Otherwise it files a new charge there, and the other shops never hear of it."""
    board = Board("", [], [Question("price", "Price", "कितना लगेगा?", "price"), OTHER], ["A"])
    for asked, names in (
        ("ठीक है जी। कितना लगेगा?", ["price"]),
        ("ठीक है जी। इसके अलावा और कोई charge तो नहीं लगेगा?", ["price", "other"]),
    ):
        assert [q.id for q in prompts.listed(board, asked)] == names
        ids = prompts.reader_schema(board, asked)["properties"]["answers"]["items"]["properties"]["question_id"]["enum"]
        assert ids == names and ("Other charges" in prompts.reader_input(board, "A", asked, "")) == ("other" in names)


def test_the_customer_is_not_asked_what_the_shop_did_not_ask(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [
            found(shop_asks="When will it be done?", asks_quote="कब तक हो जाएगा"),  # our own question, handed back
            found(shop_asks="Is it 1.5 ton?", asks_quote="डेढ़ टन है ना", known_answer="1.5 ton"),
        ]
        await a._read("हाँ जी")
        await a._read("डेढ़ टन है ना")
        assert board.shops["A"].asks is None

    asyncio.run(run())


def test_prompts_describe_the_fields_in_the_order_of_their_schema():
    """In any other order the real model can fill its answer with blank lines until it runs out."""

    def fields(shape):
        for name, inner in shape.get("items", shape).get("properties", {}).items():
            yield name
            yield from fields(inner)

    reader = prompts.reader_schema(Board("", [], [Question("price", "Price", "", "price")], []), "")
    for prompt, schema in ((prompts.READER, reader), (prompts.PLANNER, prompts.PLANNER_SCHEMA)):
        place = 0
        for name in fields(schema):
            described = re.compile(rf"\b{name}\b[:,]").search(prompt, place)
            assert described, f"{name} is described too early, or not at all"
            place = described.end()


def test_a_call_that_is_going_nowhere_is_ended(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found(shop_asks="Which brand?", asks_quote="कौन सी कंपनी")] + [found()] * MAX_STALLED * 2
        await a._read("कौन सी कंपनी का है")
        for _ in range(MAX_STALLED):
            await a._read("हाँ जी")
        assert board.shops["A"].live, "the shop is waiting for the customer, not wasting time"
        await a.tell("Voltas")
        for _ in range(MAX_STALLED):
            assert board.shops["A"].live
            await a._read("हाँ जी")
        assert not board.shops["A"].live and a.sent[-2].text == prompts.CLOSING

    asyncio.run(run())


def test_silence_after_a_line_that_asked_nothing_is_filled(calls):
    async def run():
        board, a, _ = await calls()
        a._hanging = True  # we said "ठीक है जी।" believing the price was settled
        a.replies = [found([price(500, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert "कितना लगेगा?" in a.sent[0].text, "the code asks, so a talker that thinks it is done can't loop"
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
