import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest

from app import planner, prompts, sarvam
from app.board import Question, days
from app.languages import HINDI, SPEECH
from tests.scripted import IN_TAMIL, PLAN

FAN = "my fan isn't working, may need a new condenser or coil"


def part(label, spoken):
    return {"label": label, "spoken": spoken, "typical_price": 300}


@pytest.fixture
def model(monkeypatch):
    """Sarvam's bigger model, giving these answers one after the other."""
    answers = []

    async def create(**_):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answers.pop(0)))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(sarvam, "_client", lambda: client)
    return answers


@pytest.fixture
def prism(monkeypatch):
    """What Sarvam Prism picks for a request."""
    picks = {"shop": "yes", "job": "clear", "needed": "later"}

    async def decide(state, **questions):
        assert all(picks[name] in question["criteria"] for name, question in questions.items())
        return {name: picks[name] for name in questions}

    monkeypatch.setattr(planner, "decide", decide)
    return picks


@pytest.mark.parametrize("verdict, message", planner.TURNED_AWAY.items())
def test_a_request_shops_cannot_answer_says_what_to_change(prism, verdict, message):
    prism["shop"] = verdict
    with pytest.raises(planner.NotAnEnquiry, match=re.escape(message)):
        asyncio.run(planner.plan("What is love?"))


def test_a_repair_nobody_has_looked_at_yet(prism, model):
    """We ask what checking it costs, and what each part they named would cost if it is needed."""
    prism |= {"job": "look_first", "needed": "now"}
    parts = [part("Condenser", "कंडेंसर"), part("Coil", "कॉइल"), part("Motor", "मोटर")]
    model.append(json.dumps(PLAN | {"parts": parts, "details": ["2 years old"]}))
    plan = asyncio.run(planner.plan(FAN))
    assert plan["details"] == [FAN, "nobody has checked what's wrong yet, maybe the condenser or coil"], (
        "nothing made up"
    )
    board = planner.make_board(plan, ["A", "B", "C"])
    assert [(q.label, q.kind) for q in board.questions.values()] == [
        ("To check it", "price"),
        ("Condenser", "maybe"),
        ("Coil", "maybe"),
        ("When", "when"),
        ("Guarantee", "info"),
        ("Other charges", "extra"),
    ]
    assert board.questions["price"].ask == SPEECH[HINDI].look_first and board.within == 1
    facts = planner.practice_facts(plan, 0)
    assert "To check it: 600 rupees" in facts and "If Coil is needed: 300 rupees more" in facts


@pytest.mark.parametrize(
    "text, needed, within",
    [
        ("fridge not cooling", "now", 1),
        ("fridge not cooling for 3 days", "now", 1),
        ("passport photos this evening", "now", 0),
        ("cake in 3 days", "named", 3),
        ("tent for 14 February", "named", days("14 February")),
        ("sofa cleaning before Diwali", "named", None),
        ("paint my house, it took 5 days last time", "later", None),
    ],
)
def test_how_soon_it_is_needed(prism, model, text, needed, within):
    prism["needed"] = needed
    model.append(json.dumps(PLAN | {"parts": [part("Sofa", "सोफ़ा")]}))
    plan = asyncio.run(planner.plan(text))
    assert plan["within"] == within and plan["parts"] == [], "no parts unless someone has to look first"


def test_the_enquiry_is_put_into_every_other_language_once(prism, model):
    """Two shops speak Tamil, and that is one more request. For Hindi alone there is none."""
    languages = [HINDI, "ta-IN", "ta-IN"]
    model += [json.dumps(PLAN), json.dumps(IN_TAMIL)]
    plan = asyncio.run(planner.plan("1.5 ton AC service", languages))
    assert plan["wording"] == {"ta-IN": IN_TAMIL} and not model
    # Seen live: shown as an example, it became the question about the price of a service.
    assert SPEECH["ta-IN"].look_first not in prompts.wording("ta-IN")
    board = planner.make_board(plan, ["A", "B", "C"], languages)
    assert prompts.opening(board, "C")[1] == "AC service பண்ணணும். Service எவ்வளவு ஆகும்?"
    model.append(json.dumps(PLAN))
    assert asyncio.run(planner.plan("1.5 ton AC service"))["wording"] == {}


def test_an_ai_shopkeeper_always_has_a_price_and_an_extra():
    """The real model at times gives neither for small things, such as a strip of tablets."""
    bare = PLAN | {"typical_price": 0, "typical_extra": "None", "typical_extra_price": 0}
    facts = planner.practice_facts(bare, 0)
    assert "Price: 50 rupees" in facts and "Home delivery is 20 rupees extra" in facts


def test_an_answer_that_never_ends_is_asked_for_again(model):
    model += ['{"request": "AC",' + "\n" * 300, json.dumps(PLAN)]
    assert asyncio.run(sarvam.ask_json("", "", {"required": list(PLAN)})) == PLAN


def test_the_word_null_means_nothing(model):
    """Taken as an answer, it would put "null" on the customer's screen as a shop's question."""
    model.append('{"shop_asks": "null"}')
    assert asyncio.run(sarvam.ask_json("", "", {"required": ["shop_asks"]}))["shop_asks"] is None


@pytest.mark.parametrize("failures, picked", [(0, "now"), (1, "now"), (2, None)])
def test_a_decision_is_tried_twice(monkeypatch, failures, picked):
    monkeypatch.setenv("SARVAM_API_KEY", "test")
    replies = [httpx.Response(503)] * failures + [httpx.Response(200, json={"answers": {"needed": {"choice": "now"}}})]
    line, real = httpx.MockTransport(lambda _: replies.pop(0)), httpx.AsyncClient
    monkeypatch.setattr(sarvam.httpx, "AsyncClient", lambda **options: real(transport=line, **options))
    if picked:
        assert asyncio.run(sarvam.decide({}, needed={})) == {"needed": picked}
    else:
        with pytest.raises(sarvam.SarvamError):
            asyncio.run(sarvam.decide({}, needed={}))


def test_each_line_is_translated_by_itself(monkeypatch):
    async def ask_json(system, user, schema):
        assert "spoken Tamil." in system and user == "1. 600 ஆகும்.\n2. Gas தனி."
        assert schema["required"] == ["english_1", "english_2"]
        return {"english_2": "Gas is extra.", "english_1": "It will be 600."}

    monkeypatch.setattr(sarvam, "ask_json", ask_json)
    english = asyncio.run(sarvam.translate(["600 ஆகும்.", "Gas தனி."], "ta-IN"))
    assert english == ["It will be 600.", "Gas is extra."]


@pytest.mark.parametrize("first, second", [("Gas தனி.", "Gas is extra."), ("", "Gas is extra."), ("Gas தனி.", None)])
def test_a_line_handed_back_as_it_was_is_sent_again(monkeypatch, first, second):
    answers = [first, second or first]

    async def ask_json(system, user, schema):
        return {"english_1": answers.pop(0)}

    monkeypatch.setattr(sarvam, "ask_json", ask_json)
    if second:
        assert asyncio.run(sarvam.translate(["Gas தனி."], "ta-IN")) == [second]
    else:
        with pytest.raises(sarvam.SarvamError):
            asyncio.run(sarvam.translate(["Gas தனி."], "ta-IN"))


@pytest.mark.parametrize("job, asks, columns", [("clear", [], 1), ("supply", [], 0), ("clear", ["वारंटी मिलेगी?"], 1)])
def test_every_repair_is_asked_about_its_guarantee_once(prism, model, job, asks, columns):
    prism["job"] = job
    also = [{"label": "Warranty", "ask": ask} for ask in asks]
    model += [json.dumps(PLAN | {"questions": also}), json.dumps(IN_TAMIL)]
    languages = [HINDI, "ta-IN"]
    board = planner.make_board(asyncio.run(planner.plan("AC service", languages)), ["A", "B"], languages)
    assert sum(q.kind == "info" for q in board.questions.values()) == columns
    if job == "clear" and not asks:
        assert prompts.ask_of(board, "B", board.questions["guarantee"]) == SPEECH["ta-IN"].guarantee


def test_a_guarantee_in_days_is_not_a_delivery_time():
    when = Question("when", "When", "कब तक हो जाएगा?", "when")
    assert not prompts.just_told(when, SPEECH[HINDI].guarantee, "30 दिन की गारंटी है")
    assert not prompts.just_asked(when, "How long is the guarantee on the work?")
