import asyncio
import io
import re
import wave

import pytest
from pipecat.audio.vad.vad_analyzer import VADState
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
from app.call import MAX_STALLED, Call, Ear, LivePrompt, Pauses, PracticeShop, cuts_in
from app.languages import HINDI, SPEECH
from app.planner import OTHER
from app.sarvam import SarvamError
from tests.scripted import FAKE_KEYS, answer, condition, found


@pytest.fixture
def calls(monkeypatch):
    """Two calls sharing a board, with nothing connected. `replies` is what the reader will report next.

    Shop A speaks Hindi, and so does shop B unless told otherwise.
    """
    for name in ("SARVAM_API_KEY", "LIVEKIT_API_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.invalid")

    async def build(language=HINDI):
        board = Board(
            "AC की सर्विस करवानी है।", ["1.5 ton"], [Question("price", "Price", "कितना लगेगा?", "price")], ["A", "B"]
        )
        board.shops["B"].language = language
        made = {}
        for shop in board.shops:
            call = made[shop] = Call(board, shop, f"room-{shop}")
            call.sent, call.replies, call.knows = [], [], set()

            async def queue(frames, call=call):
                call.sent += frames

            async def reader(reply, asked, again=False, call=call):
                return call.replies.pop(0)

            async def known(question, call=call):
                return question in call.knows

            call.voice.worker.queue_frames, call._ask_reader, call._known = queue, reader, known
        return board, made["A"], made["B"]

    return build


def price(amount, quote):
    return answer("price", str(amount), amount, quote)


GAS = condition("Gas charge", "गैस", "Extra", None, "गैस अलग है")


def test_a_condition_from_one_call_is_asked_in_the_other(calls):
    async def run():
        board, a, b = await calls()
        question = prompts.charge_question("गैस")
        assert question not in prompts.caller(board, "B", [])
        a.replies = [found([price(600, "600 लगेगा")], [GAS])]
        await a._read("600 लगेगा, गैस अलग है")
        assert question in prompts.caller(board, "B", [])
        assert "Ask how much" in prompts.caller(board, "A", [])
        assert not a.sent and not b.sent

    asyncio.run(run())


def test_both_models_read_a_half_worked_out_figure_right(calls):
    """ "सवा 200" is how the speech recognition writes 225. The talker once said it back as 220."""

    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(225, "225 रुपये")])]
        await a._read("सवा 200 रुपये")
        assert board.total("A")[0] == 225 and a.talk[-1]["text"] == "225 रुपये"

        def written(system):
            async def write(_):
                return system

            return write

        prompt, seen = LivePrompt(written("rules"), "ok"), []

        async def push(frame, direction):
            seen.append(frame)

        prompt.push_frame = push
        context = LLMContext([{"role": "assistant", "content": "कितना?"}, {"role": "user", "content": "सवा 200 रुपये"}])
        await prompt.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        assert [m["content"] for m in seen[0].context.messages] == ["rules", "कितना?", "225 रुपये"]

        done = LivePrompt(written(""), "ok")
        done.push_frame = push
        await done.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        assert seen[1].text == "ok", "with nothing left to ask, the model isn't called at all"

    asyncio.run(run())


def test_call_ends_only_when_everything_is_known(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [found([price(600, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert [type(f) for f in a.sent] == [InterruptionFrame, TTSSpeakFrame, EndFrame]
        assert a.sent[1].text == SPEECH[HINDI].closing and not a.sent[1].interruptible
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
        assert "Which brand? Voltas" in prompts.caller(board, "B", [])
        assert not b.sent

    asyncio.run(run())


def test_a_reply_we_could_not_read_is_read_again_with_the_next(calls):
    async def run():
        board, a, _ = await calls()
        seen = []

        async def reader(reply, asked, again=False):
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
        assert [q.id for q in board.pending("A")] == ["gas"], "extra with no figure is not free"

        a.replies = [found([answer("price", "Can't say", None, "देखकर बताएँगे", "refused")])]
        await a._read("गैस का देखकर बताएँगे")
        assert board.total("A") == (600, False), "a refusal does not undo a price they gave"

        a.replies = [found([price(50, "50 लगेंगे"), answer("gas", "₹50", 50, "50 लगेंगे")])]
        await a._read("50 लगेंगे")
        assert board.total("A") == (650, True), "the cost of the extra does not replace the price"

        visit = condition("Visit charge", "विज़िट", "₹200", 200, "विज़िट के 200")
        a.replies = [found([answer("other", "₹200", 200, "विज़िट के 200")], [visit])]
        await a._read("विज़िट के 200")
        assert board.total("A") == (850, True), "a charge with its own row counts once"
        assert not board.pending("A"), "they bring charges up by themselves, so we don't ask whether that is all"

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


def test_a_charge_the_reader_overlooked_is_looked_for_again(calls):
    """Seen live: the screen assembly was lost, and the shop was picked at ₹3,500."""

    async def run():
        board, a, b = await calls()
        said = "3500 रुपये और स्क्रीन असेंबली अलग से लगेगी।"
        only_the_price = found([price(3500, "3500 रुपये")])
        assembly = condition("Screen assembly", "स्क्रीन असेंबली", "Extra", None, "स्क्रीन असेंबली अलग से लगेगी")
        a.replies = [only_the_price, found([price(3500, "3500 रुपये")], [assembly])]
        await a._read(said)
        assert not a.replies and board.total("A") == (3500, False)
        assert [q.label for q in board.pending("B")] == ["Price", "Screen assembly"]

        b.replies = [only_the_price, only_the_price]
        await b._read(said)
        assert not b.replies and board.total("B")[0] == 3500, "twice at most"

        a.replies = [found([answer("assembly_screen", "₹300", 300, "अलग से 300")])]
        await a._read("अलग से 300")
        assert board.total("A") == (3800, True), "a charge that was read is not looked for again"

    asyncio.run(run())


def test_a_second_look_that_fails_keeps_the_first(calls):
    async def run():
        board, a, _ = await calls()
        first = [found([price(3500, "3500 रुपये")])]

        async def reader(reply, asked, again=False):
            if first:
                return first.pop()
            raise SarvamError

        a._ask_reader = reader
        await a._read("3500 रुपये, असेंबली अलग से")
        assert board.total("A")[0] == 3500

    asyncio.run(run())


def test_a_shop_that_said_nothing_else_is_not_asked_again(calls):
    """Seen live: all three shops had said so already, and were asked once more at the end."""

    async def run():
        board, a, _ = await calls()
        fitting = Question("fitting", "Fitting", "फिटिंग का अलग से लगेगा?", "extra", "B", "फिटिंग")
        board.questions |= {"fitting": fitting, OTHER.id: OTHER}
        a.replies = [found([price(3500, "3500 रुपये")])]
        await a._read("3500 रुपये")
        a.talk.append({"who": "caller", "text": fitting.ask})
        no_more = "नहीं, कोई और चार्ज नहीं लगेगा।"
        assert prompts.just_told(OTHER, fitting.ask, no_more), "nor by the talker, which answers before the board knows"
        a.replies = [found([answer("fitting", "included", 0, "कोई और चार्ज नहीं लगेगा")])]
        await a._read(no_more)
        assert board.total("A") == (3500, True) and not board.pending("A")

    asyncio.run(run())


def test_whoever_names_their_charges_is_not_asked_for_more(calls):
    async def run():
        board, a, _ = await calls()
        board.questions[OTHER.id] = OTHER
        fitting = condition("Fitting", "फिटिंग", "₹200", 200, "200 फिटिंग के")
        a.replies = [found([price(5000, "5000")], [fitting])]
        await a._read("5000, और कोई चार्ज नहीं, बस 200 फिटिंग के।")
        assert not board.pending("A") and board.total("A") == (5200, True)
        assert [q.id for q in board.pending("B")] == ["price", "fitting", "other"], "the other shop hasn't said"

    asyncio.run(run())


@pytest.mark.parametrize("cost", [200, None])
def test_any_other_charge_is_asked_once(calls, cost):
    """Seen by its first users: they named the fitting, and were asked again whether there was anything else."""

    async def run():
        board, a, _ = await calls()
        board.questions[OTHER.id] = OTHER
        a.replies = [found([price(5000, "5000")])]
        await a._read("5000 लगेंगे")
        a.talk.append({"who": "caller", "text": f"अच्छा, 5000 रुपये। {OTHER.ask}"})
        said = f"हाँ जी, फिटिंग के {cost} अलग से" if cost else "हाँ जी, फिटिंग का अलग से लगेगा"
        quote = said.split(", ")[1]
        a.replies = [found([answer("other", "Fitting", cost, quote)], [condition("Fitting", "फिटिंग", "", cost, quote)])]
        await a._read(said)
        assert [q.id for q in board.pending("A")] == ([] if cost else ["fitting"]), (
            "only what it costs, if they didn't say"
        )
        assert board.total("A") == (5000 + (cost or 0), bool(cost))

    asyncio.run(run())


def test_a_second_figure_after_a_named_charge_is_not_lost(calls):
    async def run():
        board, a, _ = await calls()
        board.questions[OTHER.id] = OTHER
        a.talk.append({"who": "caller", "text": OTHER.ask})
        fitting = condition("Fitting", "फिटिंग", "₹200", 200, "फिटिंग के 200")
        a.replies = [found([price(5000, "5000"), answer("other", "₹100", 100, "100 ऊपर से")], [fitting])]
        await a._read("5000, फिटिंग के 200, और 100 ऊपर से")
        assert board.total("A") == (5300, True)

    asyncio.run(run())


def prompt_after(board, asked, reply):
    talk = [{"role": "assistant", "content": asked}, {"role": "user", "content": reply}]
    return prompts.caller(board, "A", talk)


def test_the_talker_follows_up_on_a_charge_at_once(calls):
    """It speaks before the board knows, and used to repeat the question they had just answered."""

    async def run():
        board, a, _ = await calls()
        board.questions |= {OTHER.id: OTHER, "when": Question("when", "When", "कब तक हो जाएगा?", "when")}
        a.replies = [found([price(600, "600")])]
        await a._read("600")
        now = prompt_after(board, OTHER.ask, "हाँ, फिटिंग का अलग से लगेगा").split("Only if")[0]
        assert "फिटिंग का अलग से लगेगा: " in now and "Ask how much" in now and OTHER.ask not in now
        for told in ("हाँ, फिटिंग के 200 अलग से", "फिटिंग के 200 लगेंगे", "पाइप बदला तो अलग"):
            assert OTHER.ask not in prompt_after(board, OTHER.ask, told)

        gas = Question("gas", "Gas", prompts.charge_question("गैस"), "extra", "B", "गैस")
        board.questions["gas"] = gas
        again = prompt_after(board, gas.ask, "नहीं जी अलग से लगेगा")
        assert "Ask how much" in again and f"- {gas.ask}" not in again

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply, unpriced",
    [
        ("600 लगेगा और गैस का अलग से लगेगा", True),
        ("नहीं, अलग से लगेगा", True),
        ("Gas is extra.", True),
        ("गैस का अलग से, ढाई हज़ार", False),
        ("गैस के 2,500 अलग से", False),
        ("18% GST अलग से", False),
        ("अलग से कुछ नहीं लगेगा", False),
        ("No extra charge.", False),
        ("600 लगेगा", False),
    ],
)
def test_an_extra_without_its_cost(reply, unpriced):
    assert bool(prompts.unpriced_extra(reply)) == unpriced


def test_a_slow_shop_is_asked_once_whether_it_can_be_sooner(calls):
    async def run():
        board, a, _ = await calls()
        board.questions["when"] = Question("when", "When", "कब तक हो जाएगा?", "when")
        board.within, today = 1, SPEECH[HINDI].today
        a.replies = [found([price(600, "600")])]
        await a._read("600")
        asked = board.questions["when"].ask
        a.talk.append({"who": "caller", "text": asked})
        assert today in prompt_after(board, asked, "3-4 दिन लगेंगे"), "at once, before the board knows"
        assert today not in prompt_after(board, asked, "आज शाम तक")
        a.replies = [found([answer("when", "In 4 days", None, "3-4 दिन लगेंगे")])]
        await a._read("3-4 दिन लगेंगे")
        assert board.shops["A"].live and prompts.next_question(board, "A") == today

        a.talk.append({"who": "caller", "text": today})
        assert not prompt_after(board, today, "नहीं जी, मुश्किल है"), "a no is a no"
        a.replies = [found([answer("when", "Tomorrow evening", None, "कल शाम तक कर दूँगा")])]
        await a._read("आज तो नहीं, कल शाम तक कर दूँगा")
        when = board.shops["A"].answers["when"]
        assert (when.days, when.was) == (1, "In 4 days") and not board.shops["A"].live, "asked once and no more"

    asyncio.run(run())


def test_nothing_more_does_not_make_a_named_charge_free(calls):
    """The real model once did this, and the shop was called cheapest without its home visit charge."""

    async def run():
        board, a, _ = await calls()
        board.questions |= {"when": Question("when", "When", "कब तक हो जाएगा?", "when"), OTHER.id: OTHER}
        visit = condition("Home visit", "होम विज़िट", "Extra", None, "होम विज़िट का अलग से चार्ज होगा")
        misfiled = answer("when", "home visit is extra", None, "और होम विज़िट का अलग से चार्ज होगा", "costs_money")
        a.replies = [found([price(800, "800 रुपये लगेंगे"), misfiled], [visit])]
        await a._read("800 रुपये लगेंगे और होम विज़िट का अलग से चार्ज होगा।")
        assert [q.id for q in board.pending("A")] == ["home_visit", "when"], "it says nothing about when"

        a.talk.append({"who": "caller", "text": f"Home visit के 200, ठीक है जी। {OTHER.ask}"})
        nothing_more = answer("home_visit", "No extra charge", 0, "और कोई चार्ज नहीं लगेगा")
        a.replies = [found([nothing_more])]
        await a._read("नहीं, इसके अलावा और कोई चार्ज नहीं लगेगा।")
        assert [q.id for q in board.pending("A")] == ["home_visit", "when"], "it answers only what we asked"
        assert board.total("A") == (800, False)

        board.shops["A"].answers.pop("other", None)
        a.replies = [found([{**nothing_more, "question_id": "price"}])]
        await a._read("नहीं, इसके अलावा और कोई चार्ज नहीं लगेगा।")
        assert board.shops["A"].answers["other"].amount == 0, "even when the reader files it under the price"

        a.talk.append({"who": "caller", "text": "Home visit का कितना लगेगा?"})
        a.replies = [found([{**nothing_more, "quote": "वो फ्री है"}])]
        await a._read("वो फ्री है।")
        assert [q.id for q in board.pending("A")] == ["when"], "unless we have just asked about it"

    asyncio.run(run())


def test_the_fan_call_that_added_up_to_3140(calls):
    """The first call with a person: ₹500 to come, then ₹240 or ₹2,400 only if a part has to be changed."""

    async def run():
        board, a, b = await calls()
        when = Question("when", "When", "कब तक हो जाएगा?", "when")
        board.questions |= {"when": when, OTHER.id: OTHER}
        a.replies = [found([price(500, "₹500 लगेगा"), answer("when", "Will send someone", None, "इलेक्ट्रीशियन भेजता हूँ")])]
        await a._read("मैं अपना इलेक्ट्रीशियन भेजता हूँ, आने का ₹500 लगेगा।")
        assert "when" not in board.shops["A"].answers, "sending someone doesn't say when"

        a.talk.append({"who": "caller", "text": OTHER.ask})
        visit, condenser = "जो विजिटिंग चार्ज है वो 500 है", "अगर कंडेंसर का चार्ज होगा तो वो 240 होगा"
        coil = "कॉइल बदलना होगा तो वो 2400 होगा"
        a.replies = [
            found(
                [answer("other", "₹500", 500, visit)],
                [
                    condition("Visiting charge", "विजिटिंग चार्ज", "₹500", 500, visit),
                    condition("Condenser", "कंडेंसर", "₹240", 240, condenser, "only_if_needed"),
                    condition("Coil", "कॉइल", "₹2,400", 2400, coil, "costs_money"),  # the reader misses it at times
                ],
            )
        ]
        await a._read(f"नहीं, {visit} और उसके ऊपर {condenser} और {coil}।")
        assert board.total("A")[0] == 500
        assert board.total("A", "condenser")[0] == 740 and board.total("A", "coil")[0] == 2900
        assert [q.ask for q in board.pending("B")][1:3] == [
            prompts.part_question("कंडेंसर"), prompts.part_question("कॉइल")
        ]  # fmt: skip

        b.replies = [
            found([price(350, "350 लगेंगे")]),
            found([answer("coil", "₹900", 900, "कॉइल के 900"), price(900, "कॉइल के 900")]),
        ]
        await b._read("350 लगेंगे")
        b.talk.append({"who": "caller", "text": prompts.part_question("कॉइल")})
        await b._read("कॉइल के 900")
        assert board.total("B")[0] == 350 and board.total("B", "coil")[0] == 1250, "a part doesn't replace the price"

    asyncio.run(run())


def test_a_known_charge_becomes_only_if_needed_when_a_shop_says_so(calls):
    async def run():
        board, a, b = await calls()
        a.replies = [found([price(600, "600 लगेगा")], [GAS])]
        await a._read("600 लगेगा, गैस अलग है")
        assert board.questions["gas"].kind == "extra"
        b.talk.append({"who": "caller", "text": board.questions["gas"].ask})
        b.replies = [found([answer("gas", "₹2,200", 2200, "गैस कम हुई तो 2200")])]
        await b._read("गैस कम हुई तो 2200 लगेंगे")
        gas = board.questions["gas"]
        assert gas.kind == "maybe" and gas.ask == prompts.part_question("गैस")
        assert board.shops["B"].answers["gas"].amount == 2200

    asyncio.run(run())


def test_what_the_reader_files_under_the_wrong_question(calls):
    async def run():
        board, a, b = await calls()
        board.questions[OTHER.id] = OTHER
        any_part = "कोई पार्ट बदलना पड़ा तो उसका अलग लगेगा।"
        a.replies = [
            found([price(600, "600 लगेगा")]),
            found(
                [answer("price", "not mentioned", None, any_part), answer("other", "Part is extra", None, any_part)],
                [condition("Part", "पार्ट", "Extra", None, any_part, "only_if_needed")],
            ),
        ]
        await a._read("600 लगेगा")
        a.talk.append({"who": "caller", "text": OTHER.ask})
        await a._read(any_part)
        assert board.questions["part"].kind == "maybe" and board.shops["A"].answers["other"].amount == 0
        assert [q.id for q in board.pending("A")] == ["part"]

        asks = "पार्ट ओरिजिनल चाहिए क्या?"
        refused = answer("price", "Not mentioned", None, asks) | {"status": "refused"}
        b.replies = [found([refused, answer("part", "Not known", None, asks)], [], "An original part?", asks)]
        await b._read(asks)
        assert not board.shops["B"].answers and board.shops["B"].asks, "a question is neither an answer nor a refusal"

    asyncio.run(run())


def test_only_checking_what_is_wrong_can_be_free(calls):
    async def run():
        board, a, b = await calls()
        a.replies = [found([price(0, "कुछ नहीं लगेगा")])]
        await a._read("कुछ नहीं लगेगा")
        assert not board.shops["A"].answers, "the job itself is never free"
        board.questions["price"].label = "To check it"
        b.replies = [found([price(0, "देखने का कुछ नहीं लगेगा")])]
        await b._read("देखने का कुछ नहीं लगेगा")
        assert board.total("B")[0] == 0

    asyncio.run(run())


def test_the_talker_skips_what_it_was_told_a_moment_ago(calls):
    """The board only knows once the reader is done, which is after the talker has answered."""

    async def run():
        board, _, _ = await calls()
        when = Question("when", "When", "कब तक हो जाएगा?", "when")
        coil = Question("coil", "Coil", prompts.part_question("कॉइल"), "maybe", spoken="कॉइल")
        board.questions |= {q.id: q for q in (when, coil, OTHER)}

        def still_asks(reply, asked=""):
            talk = [{"role": "assistant", "content": asked}, {"role": "user", "content": reply}]
            system = prompts.caller(board, "A", talk)
            assert bool(system) == any(not prompts.just_told(q, asked, reply) for q in board.pending("A"))
            return [q.label for q in board.pending("A") if f"- {q.ask}\n" in system]

        # It is shown the next two only, or it skips ahead.
        assert still_asks("हाँ जी, बोलिए") == still_asks("एक मिनट, अभी बताता हूँ") == ["Price", "When"]
        assert still_asks("500 लगेंगे") == ["When", "Coil"]
        assert still_asks("500 लगेंगे, कल आ जाएगा") == ["Coil", "Other charges"]
        assert still_asks("500, 2400 रुपये, आज शाम तक", f"अच्छा जी। {coil.ask}") == ["When", "Other charges"]
        assert still_asks("500 लगेंगे, आज शाम तक", when.ask) == ["Coil", "Other charges"]
        assert still_asks(prompts.customer_says("When do you need it?", "By tomorrow")) == ["Price", "When"]
        assert still_asks("500 लगेंगे, और कॉइल गई तो 2400, कल आ जाएगा, और कोई चार्ज नहीं") == []

        # Said in full right after another part's question, the talker takes it for the one just answered.
        board.questions |= {"motor": Question("motor", "Motor", "", "maybe", spoken="मोटर")}
        after_coil = [{"role": "assistant", "content": coil.ask}, {"role": "user", "content": "500, 2400, कल"}]
        assert "\n- और मोटर का कितना लगेगा?\n" in prompts.caller(board, "A", after_coil)

        sunday = Question("when", "When", "संडे तक मिल जाएगा?", "when")
        assert prompts.just_told(sunday, "अच्छा, 650 रुपये। संडे तक मिल जाएगा?", "हाँ, मिल जाएगा")
        assert not prompts.just_told(sunday, "अच्छा, 650 रुपये। संडे तक…", "हाँ जी, अब बोलिए"), "they didn't hear it"
        assert not prompts.just_told(sunday, "अच्छा, 650 रुपये। संडे तक मिल जाएगा?", "नहीं हो पाएगा जी")

        warranty = Question("info", "Warranty", "कितने दिन की वारंटी मिलेगी?", "info")
        assert prompts.just_told(warranty, "", "600 लगेंगे, 3 महीने की वारंटी है")
        assert not prompts.just_told(warranty, "", "कल मिलेगी")

    asyncio.run(run())


@pytest.mark.parametrize("spoken", ["फ़िल्टर", "फ़िल्टर का पैसा अलग से", "फ़िल्टर अलग से होगा", "फ़िल्टर का खर्चा।"])
def test_a_charge_is_asked_about_by_name(spoken):
    """The real model often adds the rest of the sentence."""
    assert prompts.charge_question(prompts.charge_name(spoken)) == "फ़िल्टर इसी में है, या अलग से लगेगा?"


def test_any_other_charge_is_only_for_the_reader_to_settle_when_just_asked():
    """Otherwise it files a new charge there, and the other shops never hear of it."""
    board = Board("", [], [Question("price", "Price", "कितना लगेगा?", "price"), OTHER], ["A"])
    for asked, names in (
        ("ठीक है जी। कितना लगेगा?", ["price"]),
        ("ठीक है जी। और कोई charge तो नहीं लगेगा?", ["price", "other"]),
    ):
        assert [q.id for q in prompts.listed(board, asked)] == names
        ids = prompts.reader_schema(board, asked)["properties"]["answers"]["items"]["properties"]["question_id"]["enum"]
        assert ids == names and ("Other charges" in prompts.reader_input(board, "A", asked, "")) == ("other" in names)


def test_the_customer_is_not_asked_what_the_shop_did_not_ask(calls):
    async def run():
        board, a, _ = await calls()
        a.replies = [
            found(shop_asks="When will it be done?", asks_quote="कब तक हो जाएगा"),  # our own question, handed back
            found(shop_asks="Is it 1.5 ton?", asks_quote="डेढ़ टन है ना"),
        ]
        a.knows = {"Is it 1.5 ton?"}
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
    in_tamil = prompts.wording("ta-IN"), prompts.WORDING_SCHEMA
    for prompt, schema in ((prompts.READER, reader), (prompts.PLANNER, prompts.PLANNER_SCHEMA), in_tamil):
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
        assert not board.shops["A"].live and a.sent[-2].text == SPEECH[HINDI].closing

    asyncio.run(run())


def test_silence_after_a_line_that_asked_nothing_is_filled(calls):
    async def run():
        board, a, _ = await calls()
        a._hanging = True  # we said "ठीक है जी।" believing the price was settled
        a.replies = [found([price(500, "600 लगेगा")])]
        await a._read("600 लगेगा")
        assert "कितना लगेगा?" in a.sent[0].text, "the code asks, so a talker that thinks it is done can't loop"
        assert "say it once more" in prompts.caller(board, "A", [])

    asyncio.run(run())


def test_sound_goes_on_in_pieces_big_enough_for_the_server_to_keep_up_with():
    async def run():
        ear, sent = Ear(), []

        async def push(frame, _):
            sent.append((frame.audio, frame.num_frames))

        ear.push_frame = push
        for n in range(10):  # LiveKit sends 10 ms at a time
            frame = InputAudioRawFrame(audio=bytes([n]) * 320, sample_rate=16000, num_channels=1)
            await ear.process_frame(frame, FrameDirection.DOWNSTREAM)
        assert [(len(sound), frames) for sound, frames in sent] == [(1280, 640)] * 2
        assert b"".join(sound for sound, _ in sent) == b"".join(bytes([n]) * 320 for n in range(8))

    asyncio.run(run())


def test_finding_the_pauses_never_waits_for_another_thread():
    """Handing over each piece of sound and back took longer than the sound itself on a busy server."""

    async def run():
        pauses = Pauses(sample_rate=16000)
        pauses.set_sample_rate(16000)
        pauses._executor.shutdown()
        assert await pauses.analyze_audio(bytes(4096)) == VADState.QUIET

    asyncio.run(run())


def test_an_ai_shopkeeper_goes_by_saaras_alone(monkeypatch):
    """Finding the pauses ourselves fell 20 seconds behind on the live server, and they never got a word in."""
    for name, value in FAKE_KEYS.items():
        monkeypatch.setenv(name, value)

    async def run():
        for language in SPEECH:
            hears = PracticeShop("room", "Price: 600 rupees", "voice", language).voice.user._params
            assert hears.vad_analyzer is None and not hears.user_turn_strategies.requires_vad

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


ASKED_IN_TAMIL, SAID_IN_TAMIL = "Service எவ்வளவு ஆகும்?", "600 ரூபாய் ஆகும், gas தனி."
IN_ENGLISH = {ASKED_IN_TAMIL: "How much is the service?", SAID_IN_TAMIL: "It will be 600 rupees, gas is extra."}
TAMIL_TALK = [{"role": "assistant", "content": ASKED_IN_TAMIL}, {"role": "user", "content": SAID_IN_TAMIL}]


@pytest.fixture
def translated(monkeypatch):
    """What was sent off to be translated."""
    sent = []

    async def translate(lines, language):
        sent.append((lines, language))
        return [IN_ENGLISH[line] for line in lines]

    monkeypatch.setattr("app.call.translate", translate)
    return sent


def test_a_tamil_shop_is_read_in_english(calls, translated):
    async def run():
        board, _, b = await calls("ta-IN")
        board.questions["when"] = Question("when", "When", "", "when")
        system = await b._instructions(TAMIL_TALK)
        now = system.split("Ask this now:\n")[1]
        assert now.startswith("- gas is extra: ") and "- When பத்தி" in now, "it knows that much before the reader does"

        async def reader(reply, asked, again=False):
            assert (reply, asked) == (IN_ENGLISH[SAID_IN_TAMIL], IN_ENGLISH[ASKED_IN_TAMIL])
            return found([price(600, "600 rupees")], [{**GAS, "quote": "gas is extra"}])

        b._ask_reader = reader
        b.talk.append({"who": "caller", "text": ASKED_IN_TAMIL})
        await b._read(SAID_IN_TAMIL)
        assert b.english == IN_ENGLISH, "for the customer to read"
        assert board.shops["B"].own_words == [SAID_IN_TAMIL] and board.total("B")[0] == 600
        assert prompts.charge_question("गैस") in prompts.caller(board, "A", []), "and the Hindi shop is asked in Hindi"
        assert sorted(translated) == [([line], "ta-IN") for line in sorted(IN_ENGLISH)], "each line once"

    asyncio.run(run())


def test_the_talker_goes_by_the_english_too(calls, translated, monkeypatch):
    """A figure is a figure in any language, but a yes isn't."""
    asked, yes = "நாளைக்குள்ள முடியுமா?", "ஆமாங்க, முடிஞ்சிடும்."
    monkeypatch.setitem(IN_ENGLISH, asked, "Can it be done by tomorrow?")
    monkeypatch.setitem(IN_ENGLISH, yes, "Yes, it will be done.")

    async def run():
        board, _, b = await calls("ta-IN")
        board.questions["when"] = Question("when", "When", "", "when")
        board.hear("B", "600 rupees")
        board.record("B", "price", "₹600", "600 rupees", 600)
        talk = [{"role": "assistant", "content": asked}, {"role": "user", "content": yes}]
        assert await b._instructions(talk) == "", "or it asks again what they have just answered"

    asyncio.run(run())


def test_a_hindi_shop_is_read_in_hindi_and_shown_in_english(calls, translated, monkeypatch):
    said = {
        "कितना लगेगा?": "How much will it be?",
        "जी, 600 लगेगा।": "Yes, it will be 600.",
        "600 लगेगा": "it will be 600",
    }
    for line, english in said.items():
        monkeypatch.setitem(IN_ENGLISH, line, english)

    async def run():
        board, a, _ = await calls("ta-IN")
        await a._instructions([{"role": "assistant", "content": "कितना लगेगा?"}, {"role": "user", "content": "600"}])
        assert a.english[a.speech.opening].startswith("Hello"), "our fixed lines need no request"
        ready = dict(a.english)
        a._we_said("कितना लगेगा?")
        await asyncio.sleep(0.01)
        assert translated == [(["कितना लगेगा?"], "hi-IN")], "the customer is reading along, so it can't wait"

        async def reader(reply, asked, again=False):
            assert (reply, asked) == ("जी, 600 लगेगा।", "कितना लगेगा?")
            await asyncio.sleep(0.01)
            assert "जी, 600 लगेगा।" in a.english, "before the reader is done with it"
            return found([price(600, "600 लगेगा")])

        a._ask_reader = reader
        await a._read("जी, 600 लगेगा।")
        a._we_said(a.speech.ok)
        await asyncio.sleep(0.01)
        assert board.shops["A"].heard == ["जी, 600 लगेगा।"] and board.total("A")[0] == 600
        assert translated == [([line], "hi-IN") for line in said], "the quote in the table went with our next line"
        assert a.english == ready | said

    asyncio.run(run())


def test_english_that_failed_to_come_is_asked_for_again(calls, monkeypatch):
    tries = []

    async def translate(lines, language):
        tries.append(lines)
        if len(tries) == 1:
            raise SarvamError
        return ["English"] * len(lines)

    async def run():
        monkeypatch.setattr("app.call.translate", translate)
        _, a, _ = await calls()
        a.replies = [found()]
        await a._read("एक मिनट।")
        await asyncio.sleep(0.01)
        assert tries == [["एक मिनट।"]] and "एक मिनट।" not in a.english
        a._over()
        await asyncio.sleep(0.01)
        assert a.english["एक मिनट।"] == "English"

    asyncio.run(run())


@pytest.mark.parametrize("fails", [True, False])
def test_without_a_translation_the_call_goes_on(calls, monkeypatch, fails):
    """It failed, or takes too long for the talker to wait. A figure is a figure in any language."""

    async def translate(lines, language):
        if fails:
            raise SarvamError
        await asyncio.sleep(0.2)
        return [IN_ENGLISH[line] for line in lines]

    async def run():
        board, _, b = await calls("ta-IN")
        board.questions["when"] = Question("when", "When", "", "when")
        monkeypatch.setattr("app.call.translate", translate)
        monkeypatch.setattr("app.call.TRANSLATE_SECS", 0.05)
        system = await b._instructions(TAMIL_TALK)
        assert "- When பத்தி" in system.split("Only if")[0], "600 is taken for the price"
        said = SAID_IN_TAMIL if fails else IN_ENGLISH[SAID_IN_TAMIL]
        b.replies = 2 * [found([price(600, said)])]  # their line names an extra, so it is read twice
        await b._read(SAID_IN_TAMIL)
        assert board.shops["B"].heard == [said] and board.total("B")[0] == 600

    asyncio.run(run())


def test_what_is_not_theirs_to_say_is_not_translated(calls, translated):
    async def run():
        _, _, b = await calls("ta-IN")
        note = prompts.customer_says("Which company?", "வோல்டாஸ்")
        assert await b._instructions([TAMIL_TALK[0], {"role": "user", "content": note}]), "or nobody passes it on"
        assert translated == [([ASKED_IN_TAMIL], "ta-IN")]
        assert await b._english("₹600") == "₹600" and len(translated) == 1
        assert await b._english(f"{ASKED_IN_TAMIL}…") == "How much is the service?…", "they didn't hear the rest"

    asyncio.run(run())


@pytest.mark.parametrize(
    "words, stops_us",
    [("हाँ जी", False), ("ஆமா, சரிங்க", False), ("ம்ம்", False), ("இருங்க, customer வந்திருக்காங்க", True)],
)
def test_a_nod_does_not_stop_us_in_either_language(words, stops_us):
    assert cuts_in(words) == stops_us
