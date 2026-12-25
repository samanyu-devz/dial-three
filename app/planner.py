"""Turns a typed request into the questions to ask, and into facts for the AI practice shops."""

from app import prompts
from app.board import Board, Question
from app.sarvam import ask_json

# Asked last in every call. It brings out charges nobody mentioned, while the other shops are still on the line.
OTHER = Question("other", "Other charges", "इसके अलावा और कोई चार्ज तो नहीं लगेगा?", "extra")

# How the AI shopkeepers differ: their price and extra against the typical ones, how much of the typical extra is
# already in the price, when it can be done, and who brings the extra up. The second sounds dearest, but its full bill
# is nearly always the lowest.
PRACTICE = [
    (1.0, 1.0, 0, "tomorrow", True),
    (1.0, 0, 0.5, "this evening", False),
    (0.9, 1.4, 0, "in two days", False),
]

TURNED_AWAY = {
    "not_for_shops": "That isn't something a shop could give a price for. Try a repair, a service or something to buy.",
    "unclear": "We couldn't tell what you need. Say what it is, and any detail a shop would ask, such as the model.",
    "not_allowed": "We can't ask shops about that.",
}


class NotAnEnquiry(ValueError):
    """The request isn't something to ask a shop. The message says what to change."""


async def plan(text: str) -> dict:
    found = await ask_json(prompts.PLANNER, text, prompts.PLANNER_SCHEMA)
    if found["verdict"] in TURNED_AWAY:
        raise NotAnEnquiry(TURNED_AWAY[found["verdict"]])
    return found


def make_board(plan: dict, shops: list[str]) -> Board:
    questions = [Question("price", "Price", _question(plan["price_ask"]), "price")]
    for n, item in enumerate(plan["questions"][:2], 1):
        questions.append(Question(f"q{n}", item["label"], _question(item["ask"])))
    return Board(plan["request"], plan["details"][:8], [*questions, OTHER], shops)


def practice_facts(plan: dict, seat: int) -> str:
    price, extra, inside, when, brings_it_up = PRACTICE[seat]
    usual = max(plan["typical_price"], 50)
    name, cost = plan["typical_extra"], plan["typical_extra_price"]
    if cost <= 0 or name.strip().lower() in ("", "none"):
        name, cost = "Home delivery", max(usual // 10, 20)
    return prompts.practice_facts(_round(usual * price + cost * inside), name, _round(cost * extra), when, brings_it_up)


def _question(ask: str) -> str:
    return ask.rstrip(" ।.?") + "?"


def _round(rupees: float) -> int:
    step = 50 if rupees >= 200 else 10
    return round(rupees / step) * step
