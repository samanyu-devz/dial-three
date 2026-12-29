"""Turns a typed request into the questions to ask, and into facts for the AI practice shops."""

from collections.abc import Iterable

from app import prompts
from app.board import Board, Question, days, tokens
from app.languages import HINDI, SPEECH
from app.sarvam import ask_json, decide

# Asked last in every call. It brings out charges nobody mentioned, while the other shops are still on the line.
OTHER = Question("other", "Other charges", SPEECH[HINDI].other, "extra")

# How the AI shopkeepers differ: their price and extra against the typical ones, how much of the typical extra is
# already in the price, when it can be done, who brings the extra up, their price for a part, and their guarantee. The
# second sounds dearest, but its full bill is nearly always the lowest.
PRACTICE = [
    (1.0, 1.0, 0, "tomorrow, not sooner", True, 1.0, "30 days"),
    (1.0, 0, 0.5, "this evening", False, 1.2, "3 months"),
    (0.9, 1.4, 0, "in two days, or tomorrow evening if they ask for it sooner", False, 0.8, "none"),
]

TURNED_AWAY = {
    "not_for_shops": "That isn't something a shop could give a price for. Try a repair, a service or something to buy.",
    "unclear": "We couldn't tell what you need. Say what it is, and any detail a shop would ask, such as the model.",
    "not_allowed": "We can't ask shops about that.",
}


class NotAnEnquiry(ValueError):
    """The request isn't something to ask a shop. The message says what to change."""


async def plan(text: str, languages: Iterable[str] = ()) -> dict:
    """Prism decides what kind of request it is, and then the bigger model writes the questions.

    It writes them in Hindi first, and then puts them into the other languages the shops are called in.
    """
    decided = await decide({"customer_request": text}, shop=prompts.SHOP, job=prompts.JOB, needed=prompts.NEEDED)
    if decided["shop"] in TURNED_AWAY:
        raise NotAnEnquiry(TURNED_AWAY[decided["shop"]])
    look_first = decided["job"] == "look_first"
    found = await ask_json(
        prompts.PLANNER, f"LOOK FIRST: {'yes' if look_first else 'no'}\nREQUEST: {text}", prompts.PLANNER_SCHEMA
    )
    # It thinks of parts by itself, and we only ask about those the customer named.
    parts = [
        part for part in found["parts"]
        if look_first and set(tokens(f"{part['label']} {part['spoken']}")) & set(tokens(text))
    ][:3]  # fmt: skip
    # What we may tell a shop is the customer's own words. Asked to pick out the facts, a model told shops that a fridge
    # was "1.5 year old, single door".
    details = [text]
    if look_first:
        guess = " or ".join(part["label"].lower() for part in parts)
        details.append(f"nobody has checked what's wrong yet{guess and f', maybe the {guess}'}")
    named = days(text)
    within = {"now": 1 if named is None else min(named, 1), "named": named, "later": None}[decided["needed"]]
    also = found["questions"][0]["ask"] if found["questions"] else "none"
    in_hindi = (
        f"CUSTOMER: {text}\n"
        f"request: {found['request']}\nprice: {found['price_ask']}\nwhen: {found['when_ask']}\nalso: {also}"
    )
    wording = {
        language: await ask_json(prompts.wording(language), in_hindi, prompts.WORDING_SCHEMA)
        for language in set(languages) - {HINDI}
    }
    return found | {
        "details": details, "parts": parts, "look_first": look_first, "within": within, "wording": wording,
        "guarantee": decided["job"] != "supply" and not prompts.GUARANTEE.search(also),
    }  # fmt: skip


def make_board(plan: dict, shops: list[str], languages: Iterable[str] = ()) -> Board:
    # Nobody can name a price for a repair before they have seen it, so we ask what looking at it costs.
    ask = SPEECH[HINDI].look_first if plan["look_first"] else _question(plan["price_ask"])
    questions = [Question("price", _price_label(plan), ask, "price")]
    for n, part in enumerate(plan["parts"], 1):
        ask = prompts.part_question(part["spoken"])
        questions.append(Question(f"part{n}", part["label"], ask, "maybe", spoken=part["spoken"]))
    questions.append(Question("when", "When", _question(plan["when_ask"]), "when"))
    questions += [Question("also", item["label"], _question(item["ask"])) for item in plan["questions"][:1]]
    if plan.get("guarantee"):
        questions.append(Question("guarantee", "Guarantee", SPEECH[HINDI].guarantee))
    board = Board(plan["request"], plan["details"], [*questions, OTHER], shops, plan["within"])
    for shop, language in zip(shops, languages):
        board.shops[shop].language = language
    for language, lines in plan["wording"].items():
        board.wording[language] = {name: _question(line) for name, line in lines.items() if line and name != "request"}
        board.wording[language] |= {"request": lines["request"], "other": SPEECH[language].other}
        board.wording[language]["guarantee"] = SPEECH[language].guarantee
        if plan["look_first"]:
            board.wording[language]["price"] = SPEECH[language].look_first
    return board


def practice_facts(plan: dict, seat: int) -> str:
    price, extra, inside, when, brings_it_up, part, guarantee = PRACTICE[seat]
    usual = max(plan["typical_price"], 50)
    name, cost = plan["typical_extra"], plan["typical_extra_price"]
    if cost <= 0 or name.strip().lower() in ("", "none"):
        name, cost = "Home delivery", max(usual // 10, 20)
    parts = [(item["label"], _round(max(item["typical_price"], 50) * part)) for item in plan["parts"]]
    return prompts.practice_facts(
        _round(usual * price + cost * inside),
        name,
        _round(cost * extra),
        when,
        brings_it_up,
        parts,
        _price_label(plan),
        guarantee if plan.get("guarantee") else "",
    )


def _price_label(plan: dict) -> str:
    return "To check it" if plan["look_first"] else "Price"


def _question(ask: str) -> str:
    return ask.rstrip(" ।.?") + "?"


def _round(rupees: float) -> int:
    step = 50 if rupees >= 200 else 10
    return round(rupees / step) * step
