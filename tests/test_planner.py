import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from app import planner, sarvam
from tests.scripted import PLAN


@pytest.fixture
def model(monkeypatch):
    """Sarvam's model, giving these answers one after the other."""
    answers = []

    async def create(**_):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answers.pop(0)))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(sarvam, "_client", lambda: client)
    return answers


@pytest.mark.parametrize("verdict, message", planner.TURNED_AWAY.items())
def test_a_request_shops_cannot_answer_says_what_to_change(model, verdict, message):
    model.append(json.dumps(PLAN | {"verdict": verdict}))
    with pytest.raises(planner.NotAnEnquiry, match=re.escape(message)):
        asyncio.run(planner.plan("What is love?"))


def test_an_ai_shopkeeper_always_has_a_price_and_an_extra():
    """The real model at times gives neither for small things, such as a strip of tablets."""
    bare = PLAN | {"typical_price": 0, "typical_extra": "None", "typical_extra_price": 0}
    facts = planner.practice_facts(bare, 0)
    assert "Price: 50 rupees" in facts and "Home delivery is 20 rupees extra" in facts


def test_an_answer_that_never_ends_is_asked_for_again(model):
    model += ['{"wants": "AC",' + "\n" * 300, json.dumps(PLAN)]
    assert asyncio.run(planner.plan("AC service")) == PLAN


def test_the_word_null_means_nothing(model):
    """Taken as an answer, it would stop a shop's question from reaching the customer."""
    model.append('{"shop_asks": "Which colour?", "known_answer": "null"}')
    assert asyncio.run(sarvam.ask_json("", "", {"required": ["known_answer"]}))["known_answer"] is None
