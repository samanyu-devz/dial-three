"""The shared board: what we need to know, what each shop said, and what is still open.

No audio, no network, no AI. The calls write here only through methods that check
every claim against what the shop actually said.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field

MULTIPLIERS = {
    "सौ": 100, "sau": 100, "hundred": 100,
    "हजार": 1000, "hazaar": 1000, "hazar": 1000, "hajar": 1000, "thousand": 1000, "k": 1000,
    "लाख": 100_000, "lakh": 100_000,
}  # fmt: skip
WHOLE = {"डेढ": 1.5, "dedh": 1.5, "ढाई": 2.5, "dhai": 2.5}
OFFSET = {"सवा": 0.25, "sava": 0.25, "साढे": 0.5, "sadhe": 0.5, "पौने": -0.25, "paune": -0.25}
# shortcut: number words stop at ten, extend if Saaras writes bigger ones as words
WORDS = {w: n for n, w in enumerate("एक दो तीन चार पांच छह सात आठ नौ दस".split(), 1)} | {"पाँच": 5, "छे": 6}

FILLER = {"charge", "charges", "extra", "alag", "included", "cost", "price", "rate", "ka", "ki", "ke", "kitna"}


def tokens(text: str) -> list[str]:
    """Lowercase words and numbers, ignoring punctuation and the Hindi nukta dot."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("\u093c", "")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"(?<=\d)(?=[^\W\d])", " ", text)
    return re.findall(r"\d+(?:\.\d+)?|[^\s\d.,;:!?।₹\"'()/\-–—]+", text)


def amounts(text: str) -> set[int]:
    """Every rupee figure the text could mean: '2 हजार 500', '25 सौ', 'ढाई हजार', '₹2,500'."""
    found: set[float] = set()
    total, current, offset = 0.0, None, 0.0
    for token in [*tokens(text), ""]:
        number = WHOLE.get(token, WORDS.get(token))
        if number is None and token[:1].isdigit():
            number = float(token)
        if token in OFFSET:
            offset = OFFSET[token]
        elif number is not None:
            if current is not None:
                total = 0.0
            current, offset = number + offset, 0.0
            found |= {current, total + current}
        elif token in MULTIPLIERS:
            found.discard(current)
            value = (1.0 + offset if current is None else current) * MULTIPLIERS[token]
            found.discard(total + (current or 0))
            total, current, offset = total + value, None, 0.0
            found |= {value, total}
        else:
            total, current, offset = 0.0, None, 0.0
    return {int(n) for n in found if n > 0 and n == int(n)}


@dataclass
class Question:
    id: str
    label: str
    ask: str
    kind: str = "info"  # price: the base quote. extra: may add to it. info: never changes the total.
    raised_by: str | None = None


@dataclass
class Answer:
    value: str
    quote: str
    turn: int
    amount: int | None = None
    refused: bool = False


@dataclass
class Shop:
    name: str
    live: bool = True
    heard: list[str] = field(default_factory=list)
    answers: dict[str, Answer] = field(default_factory=dict)


class Rejected(ValueError):
    """The claim does not match what the shop said."""


class Board:
    def __init__(self, request: str, details: list[str], questions: list[Question], shops: list[str]):
        self.request = request
        self.details = list(details)
        self.questions = {q.id: q for q in questions}
        self.shops = {name: Shop(name) for name in shops}

    def hear(self, shop: str, text: str) -> int:
        """Keep one thing the shop said. Returns its turn number."""
        self.shops[shop].heard.append(text)
        return len(self.shops[shop].heard) - 1

    def record(self, shop: str, question_id: str, value: str, quote: str,
               amount: int | None = None, refused: bool = False) -> Answer:  # fmt: skip
        """Store an answer, or raise Rejected if the shop didn't say it. A later answer replaces an earlier one."""
        question = self.questions.get(question_id)
        if question is None:
            raise Rejected(f"unknown question {question_id!r}")
        turn = self._turn_of(shop, quote)
        if refused:
            amount = None
        elif question.kind == "price" and not amount:
            raise Rejected("a price needs an amount")
        if amount and amount not in amounts(self.shops[shop].heard[turn]):
            raise Rejected(f"{amount} was not said")
        answer = Answer(value, quote, turn, amount, refused)
        self.shops[shop].answers[question_id] = answer
        return answer

    def add_question(self, shop: str, label: str, ask: str, quote: str, kind: str = "extra") -> tuple[Question, bool]:
        """Add something a shop brought up. Returns the question and whether it is new."""
        self._turn_of(shop, quote)
        words = set(tokens(label)) - FILLER
        for question in self.questions.values():
            known = set(tokens(question.label)) - FILLER
            if words and known and (words <= known or known <= words):
                return question, False
        slug = "_".join(sorted(words)) or "_".join(tokens(label))
        if not slug:
            raise Rejected("a question needs a label")
        if slug in self.questions:
            return self.questions[slug], False
        question = Question(slug, label, ask, "info" if kind == "info" else "extra", raised_by=shop)
        self.questions[slug] = question
        return question, True

    def pending(self, shop: str) -> list[Question]:
        """What this shop still has to tell us. Empty once the call is over."""
        if not self.shops[shop].live:
            return []
        return [q for q in self.questions.values() if self._open(shop, q)]

    def finish(self, shop: str) -> None:
        self.shops[shop].live = False

    def total(self, shop: str) -> tuple[int | None, bool]:
        """The known total, and whether every part of it is known."""
        answers = self.shops[shop].answers
        costs = [q for q in self.questions.values() if q.kind != "info"]
        priced = [a for q in costs if q.kind == "price" and (a := answers.get(q.id)) and a.amount]
        if not priced:
            return None, False
        known = sum(a.amount for q in costs if (a := answers.get(q.id)) and a.amount)
        return known, all((a := answers.get(q.id)) and a.amount is not None for q in costs)

    def cheapest(self) -> tuple[str | None, list[str]]:
        """The lowest fully known total, and the shops that could still turn out cheaper."""
        totals = {name: self.total(name) for name in self.shops}
        full = {name: total for name, (total, complete) in totals.items() if complete}
        if not full:
            return None, []
        best = min(full, key=full.get)
        unsure = [
            name for name, (total, complete) in totals.items()
            if not complete and (total < full[best] if total is not None else self.shops[name].live)
        ]  # fmt: skip
        return best, unsure

    def snapshot(self) -> dict:
        """Everything a screen needs to draw the table."""
        best, unsure = self.cheapest()
        return {
            "request": self.request,
            "details": self.details,
            "questions": [asdict(q) for q in self.questions.values()],
            "shops": [
                {
                    "name": shop.name,
                    "live": shop.live,
                    "total": self.total(shop.name)[0],
                    "complete": self.total(shop.name)[1],
                    "cells": {q.id: self._cell(shop, q) for q in self.questions.values()},
                }
                for shop in self.shops.values()
            ],
            "cheapest": best,
            "could_be_cheaper": unsure,
        }

    def _open(self, shop: str, question: Question) -> bool:
        answer = self.shops[shop].answers.get(question.id)
        if answer is None:
            return True
        return question.kind == "extra" and answer.amount is None and not answer.refused

    def _cell(self, shop: Shop, question: Question) -> dict:
        answer = shop.answers.get(question.id)
        if answer is None:
            return {"state": "asking" if shop.live else "not_asked"}
        return {"state": "wont_say" if answer.refused else "answered", **asdict(answer)}

    def _turn_of(self, shop: str, quote: str) -> int:
        """The latest turn holding the quote. Four words in five must match, as models tidy up what they copy."""
        wanted = tokens(quote)
        if not wanted:
            raise Rejected("no quote given")
        best_turn, best_share = -1, 0.0
        for turn, text in enumerate(self.shops[shop].heard):
            said = set(tokens(text))
            share = sum(word in said for word in wanted) / len(wanted)
            if share >= best_share:
                best_turn, best_share = turn, share
        if best_share < 0.8:
            raise Rejected(f"the shop did not say {quote!r}")
        return best_turn
