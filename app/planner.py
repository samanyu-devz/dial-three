"""Turns a typed request into the questions to ask, and into facts for the AI practice shops."""

from app import prompts
from app.board import Board, Question
from app.sarvam import ask_json

# Asked last in every call. It brings out charges nobody mentioned, while the other shops are still on the line.
OTHER = Question("other", "Other charges", "इसके अलावा और कोई चार्ज तो नहीं लगेगा?")

# Price and extra charge against the typical figures, when it can be done, and who brings the extra up.
PRACTICE = [(1.0, 1.0, "tomorrow", True), (1.25, 0, "this evening", False), (0.9, 1.4, "in two days", False)]


class NotAnEnquiry(ValueError):
    """The request isn't something to ask a shop. The message says what to change."""


async def plan(text: str) -> dict:
    found = await ask_json(prompts.PLANNER, text, prompts.PLANNER_SCHEMA)
    if found["problem"]:
        raise NotAnEnquiry(found["problem"])
    return found


def make_board(plan: dict, shops: list[str]) -> Board:
    questions = [Question("price", "Price", _question(plan["price_ask"]), "price")]
    for n, item in enumerate(plan["questions"][:2], 1):
        questions.append(Question(f"q{n}", item["label"], _question(item["ask"])))
    return Board(plan["request"], plan["details"][:8], [*questions, OTHER], shops)


def practice_facts(plan: dict, seat: int) -> str:
    price, extra, when, brings_it_up = PRACTICE[seat]
    return prompts.practice_facts(
        _round(plan["typical_price"] * price),
        plan["typical_extra"],
        _round(plan["typical_extra_price"] * extra),
        when,
        brings_it_up,
    )


def _question(ask: str) -> str:
    return ask.rstrip(" ।.?") + "?"


def _round(rupees: float) -> int:
    step = 50 if rupees >= 200 else 10
    return round(rupees / step) * step
