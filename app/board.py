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
PERCENT = {"%", "percent", "प्रतिशत", "परसेंट", "फीसदी"}
# Words that say something costs money, but not what.
FILLER = {
    "charge", "charges", "extra", "alag", "included", "cost", "price", "rate", "fee", "ka", "ki", "ke", "kitna",
    "चार्ज", "चार्जेज", "फीस", "रेट", "पैसा", "पैसे", "खर्चा", "एक्स्ट्रा", "अलग", "से", "का", "की", "के", "और", "भी",
}  # fmt: skip


def tokens(text: str) -> list[str]:
    """Lowercase words and numbers, ignoring punctuation and the usual Hindi spelling differences."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("\u093c", "")
    text = text.replace("ँ", "ं").replace("न्", "ं")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"(?<=\d)(?=[^\W\d])", " ", text)
    return re.findall(r"\d+(?:\.\d+)?|[^\s\d.,;:!?।₹\"'()/\-–—]+", text)


def subject(text: str) -> set[str]:
    """The words that say which charge is meant: {"गैस"} for "और गैस का चार्ज अलग से"."""
    return set(tokens(text)) - FILLER


HINDI_1_TO_99 = """
एक दो तीन चार पांच छह सात आठ नौ दस
ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस
इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस
इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस
इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास
इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ
इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर
इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी
इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे
इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे
"""
WORDS = {word: n for n, word in enumerate(tokens(HINDI_1_TO_99), 1)} | {"छे": 6, "छः": 6, "अट्ठारह": 18}


def percents(text: str) -> set[float]:
    """Every rate in the text: '18%', '18 प्रतिशत', 'अठारह परसेंट'."""
    words = tokens(text)
    return {
        float(WORDS.get(word, word))
        for word, unit in zip(words, words[1:])
        if unit in PERCENT and (word in WORDS or word[0].isdigit())
    }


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
        elif token in PERCENT and current is not None:
            found -= {current, total + current}
            total, current, offset = 0.0, None, 0.0
        else:
            total, current, offset = 0.0, None, 0.0
    return {int(n) for n in found if n > 0 and n == int(n)}


def mend_numbers(text: str) -> str:
    """The speech recognition writes "सवा दो सौ" (225) as "सवा 200", and at times "साढ़े चौदह सौ" (1450) as "साढ़े 1450"."""

    def mend(match: re.Match) -> str:
        number = int(match[2].replace(",", ""))
        if number < 100:  # a time, or a hundred or thousand still to come: "साढ़े 5 बजे", "साढ़े 5 हज़ार"
            return match[0]
        unit = max((unit for unit in MULTIPLIERS.values() if number % unit == 0), default=0)  # 0: worked out already
        return str(round(number + OFFSET[tokens(match[1])[0]] * unit))

    return re.sub(r"(सवा|साढ़े|पौने)\s+₹?(\d[\d,]*)", mend, unicodedata.normalize("NFC", text))


@dataclass
class Question:
    id: str
    label: str
    ask: str
    kind: str = "info"  # price: the base quote. extra: may add to it. info: never changes the total.
    raised_by: str | None = None
    spoken: str = ""  # what a charge is called in Hindi, for asking how much it is


@dataclass
class Answer:
    value: str
    quote: str
    turn: int
    amount: int | None = None
    refused: bool = False
    percent: float | None = None  # an extra given as a rate, such as 18% GST


@dataclass
class Shop:
    name: str
    live: bool = True
    heard: list[str] = field(default_factory=list)
    answers: dict[str, Answer] = field(default_factory=dict)
    unclear: set[str] = field(default_factory=set)  # answered, but not in a way we could use
    asks: str | None = None  # what this shop wants to know from the customer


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
        if refused and not self._open(shop, question):
            raise Rejected("they had already answered this")
        self.shops[shop].unclear.add(question_id)  # until everything below passes
        turn = self._turn_of(shop, quote)
        said = self.shops[shop].heard[turn]
        percent = None
        if refused:
            amount = None
        elif question.kind == "price" and not amount:
            raise Rejected("a price needs an amount")
        elif question.kind == "extra" and amount != 0 and amount not in amounts(said):
            if rates := percents(said) & percents(quote):
                amount, percent = None, max(rates)
        if amount and amount not in amounts(said):
            raise Rejected(f"{amount} was not said")
        answer = Answer(value, quote, turn, amount, refused, percent)
        self.shops[shop].answers[question_id] = answer
        self.shops[shop].unclear.discard(question_id)
        return answer

    def add_question(self, shop: str, label: str, ask: str, quote: str,
                     kind: str = "extra", spoken: str = "") -> tuple[Question, bool]:  # fmt: skip
        """Add something a shop brought up. Returns the question and whether it is new."""
        self._turn_of(shop, quote)
        words = subject(label)
        for question in self.questions.values():
            known = subject(question.label)
            if words and known and (words <= known or known <= words):
                return question, False
        slug = "_".join(sorted(words)) or "_".join(tokens(label))
        if not slug:
            raise Rejected("a question needs a label")
        if slug in self.questions:
            return self.questions[slug], False
        label = " ".join(word for word in label.split() if word.lower() not in FILLER) or label  # "Gas charge" is "Gas"
        question = Question(slug, label, ask, "info" if kind == "info" else "extra", shop, spoken)
        self.questions[slug] = question
        return question, True

    def ask_customer(self, shop: str, question: str, quote: str) -> None:
        """Keep something the shop wants to know, unless they are already waiting for another answer."""
        self._turn_of(shop, quote)
        self.shops[shop].asks = self.shops[shop].asks or question

    def pending(self, shop: str) -> list[Question]:
        """What this shop still has to tell us: the price, then what a shop brought up, then the rest.

        Empty once the call is over.
        """
        if not self.shops[shop].live:
            return []
        still = [q for q in self.questions.values() if self._open(shop, q)]
        return sorted(still, key=lambda q: (q.kind != "price", q.raised_by is None))

    def finish(self, shop: str) -> None:
        self.shops[shop].live = False
        self.shops[shop].asks = None

    def total(self, shop: str) -> tuple[int | None, bool]:
        """The known total, and whether every part of it is known."""
        answers = self.shops[shop].answers
        costs = [q for q in self.questions.values() if q.kind != "info"]
        priced = [a for q in costs if q.kind == "price" and (a := answers.get(q.id)) and a.amount]
        if not priced:
            return None, False
        given = [a for q in costs if (a := answers.get(q.id)) and not a.refused]
        known = sum(a.amount or 0 for a in given) * (100 + sum(a.percent or 0 for a in given)) / 100
        return round(known), not any(self._open(shop, q) or answers[q.id].refused for q in costs)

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
                    "asks": shop.asks,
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
        return question.kind == "extra" and answer.amount is None and answer.percent is None and not answer.refused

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
