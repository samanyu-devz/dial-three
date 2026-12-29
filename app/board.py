"""The shared board: what we need to know, what each shop said, and what is still open.

No audio, no network, no AI. The calls write here only through methods that check
every claim against what the shop actually said. The rules know Hindi and English:
a shop that speaks another language is heard in English translation.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

from app.languages import HINDI

MULTIPLIERS = {
    "सौ": 100, "sau": 100, "hundred": 100,
    "हजार": 1000, "hazaar": 1000, "hazar": 1000, "hajar": 1000, "thousand": 1000, "k": 1000,
    "लाख": 100_000, "lakh": 100_000,
}  # fmt: skip
WHOLE = {"डेढ": 1.5, "dedh": 1.5, "ढाई": 2.5, "dhai": 2.5}
OFFSET = {"सवा": 0.25, "sava": 0.25, "साढे": 0.5, "sadhe": 0.5, "पौने": -0.25, "paune": -0.25}
PERCENT = {"%", "percent", "प्रतिशत", "परसेंट", "फीसदी"}
# Words that say something costs money, but not what.
TAMIL_FIGURE = re.compile("[ஆா]யிர|நூ[றத]|லட்ச")  # hundreds, thousands or lakhs in words: "ரெண்டாயிரத்து 500"
FILLER = {
    "charge", "charges", "extra", "alag", "included", "cost", "price", "rate", "fee", "ka", "ki", "ke", "kitna",
    "चार्ज", "चार्जेज", "फीस", "रेट", "पैसा", "पैसे", "खर्चा", "एक्स्ट्रा", "अलग", "से", "का", "की", "के", "और", "भी",
    "the", "a", "it", "is", "are", "be", "will", "this", "that", "for", "of", "and", "also", "separate", "separately",
}  # fmt: skip


def tokens(text: str) -> list[str]:
    """Lowercase words and numbers, ignoring punctuation and the usual Hindi spelling differences."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("\u093c", "")
    text = text.replace("ँ", "ं").replace("न्", "ं")
    text = re.sub(r"n['’]t\b", " not", text)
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
ENGLISH = """one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen
eighteen nineteen"""
WORDS |= {word: n for n, word in enumerate(ENGLISH.split(), 1)}
WORDS |= {word: n * 10 for n, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}

INDIA = timezone(timedelta(hours=5.5))
NEVER = 999  # days: later than anyone who gives a time
DAYS = {
    word: n
    for n, words in {
        0: "आज अभी तुरंत शाम रात दोपहर बजे मिनट घंटा घंटे today tonight now immediately noon afternoon evening pm minutes "
        "hour hours",
        1: "कल सुबह tomorrow morning day",
        2: "परसों",
        7: "हफ़्ता हफ़्ते week",
        30: "महीना महीने month",
    }.items()
    for word in tokens(words)
}
UNITS = {"घंटे": 1 / 24, "hours": 1 / 24, "दिन": 1, "days": 1, "day": 1, "हफ्ते": 7, "weeks": 7, "महीने": 30}
WEEK = ["सोमवार मंडे monday", "मंगलवार मंगल ट्यूसडे tuesday", "बुधवार बुध वेडनेसडे wednesday", "गुरुवार थर्सडे thursday",
        "शुक्रवार फ्राइडे friday", "शनिवार सैटरडे saturday वीकेंड weekend", "रविवार इतवार संडे sunday"]  # fmt: skip
WEEKDAYS = {word: n for n, names in enumerate(WEEK) for word in tokens(names)}
YEAR = """जनवरी january jan | फरवरी february feb | मार्च march | अप्रैल april | मई may | जून june | जुलाई july | अगस्त august
| सितंबर सितम्बर september | अक्टूबर अक्तूबर october | नवंबर नवम्बर november | दिसंबर दिसम्बर december"""
MONTHS = {word: n for n, names in enumerate(YEAR.split("|"), 1) for word in tokens(names)} | {"तारीख": None}

NOT = {"not", "cannot"}
# "No problem, tomorrow" and "don't worry, today" are a yes.
NO_TROUBLE = re.compile(
    r"\bno (problem|issue|doubt|need to worry)|\bnot an? (problem|issue)|\bdo( not|n['’]t) worry", re.I
)

# "पाइप बदलना पड़ा तो 400", "अगर गैस कम है तो", "पार्ट बदलने पर": charged only if something turns out to be needed.
IF = set(tokens("अगर यदि if"))
WHATEVER = "जो .{0,30}(गा|गी|गे) (उस|वो)"  # "जो पार्ट लगेगा उसका अलग"
HAPPENS = set(tokens(
    "पड़ा पड़ी पड़े पड़ेगा पड़ेगी हो हुआ हुई हुए होगा होगी होंगे है हैं लगा लगी लगे लगेगा लगेगी निकला निकली निकले "
    "गया गई गयी गए आया आई बदला बदली डाला डाली"
))  # fmt: skip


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
        elif token != "and":  # "two hundred and fifty"
            total, current, offset = 0.0, None, 0.0
    return {int(n) for n in found if n > 0 and n == int(n)}


def says_no(text: str) -> bool:
    return bool({"नहीं", "no", *NOT} & set(tokens(NO_TROUBLE.sub(" ", text))))


def _ruled_out(clause: str) -> set[str]:
    """The days an English clause says no to: "can't come today", "today it is not possible"."""
    words, no, found = tokens(clause), False, set()
    for n, word in enumerate(words):
        if word in NOT:
            no = True
        elif word in ("until", "till", "before", "but", "only"):
            no = False
        elif word in DAYS:
            if no or NOT & set(words[n + 1 : n + 5]):
                found.add(word)
            no = False
    return found


def days(text: str, today: date | None = None) -> int | None:
    """In how many days they say it will be done, 0 for today. The latest if they name several, None if none."""
    found, not_then = _named_days(text, today)
    return max(found, default=max(not_then) + 1 if not_then else None)  # "आज तो नहीं" is tomorrow at best


def _named_days(text: str, today: date | None = None) -> tuple[list[int], set[int]]:
    """The days they name, and the days they say no to."""
    today = today or datetime.now(INDIA).date()
    text = re.sub(r"\bno need\b", "not", NO_TROUBLE.sub(" ", text), flags=re.I)
    text = re.sub(r"\bday after tomorrow\b", "परसों", text, flags=re.I)
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1 तारीख", text)
    ruled_out = set().union(*map(_ruled_out, re.split(r"[.,;!?](?!\d)", text)))
    words, found, not_then = [word for word in tokens(text) if word != "ही"], [], set()
    for n, word in enumerate(words):
        before = str(WORDS.get(words[n - 1], words[n - 1])) if n else ""
        if word in DAYS:
            after = words[n + 1 : n + 4]
            no = "नहीं" in after[:2] or after == ["की", "जरूरत", "नहीं"] or word in ruled_out
            not_then.add(DAYS[word]) if no else found.append(DAYS[word])
        if word in WEEKDAYS:
            found.append((WEEKDAYS[word] - today.weekday()) % 7 or 7)
        if word in MONTHS and before.isdigit():  # "2 जनवरी", or "2 तारीख" of whichever month comes next
            dates = ((n, today + timedelta(n)) for n in range(366))
            found += [n for n, day in dates if day.day == int(before) and MONTHS[word] in (None, day.month)][:1]
        if word in UNITS and before.isdigit():
            found.append(round(int(before) * UNITS[word]))
    return [day for day in found if day not in not_then], not_then


# "आज का मुश्किल है", "कोशिश करूँगा": no promise.
UNSURE = re.compile(
    r"कोशिश|शायद|मुश्किल|बिजी|बिज़ी|व्यस्त|देखता|देखते|\b(try|maybe|perhaps|might|difficult|hard|tough|busy)\b", re.I
)


NOTHING_ELSE = re.compile(
    r"(और कोई|कोई और|अलावा).*(चार्ज|पैसा|पैसे|खर्च).*नहीं|(अलावा|और) कुछ( भी)? नहीं"
    r"|\bno (other|more|extra|additional) (charge|cost|fee)|\bnothing (else|more|extra)"
    r"|(n['’]t|\bnot)\b.*\bany (other|more|extra|additional) (charge|cost|fee)",
    re.I,
)
EXTRA = re.compile(r"अलग से|एक्स्ट्रा|\b(extra|separate|separately|additional)\b", re.I)


def nothing_else(text: str) -> bool:
    """Whether they said that nothing more is charged, whatever we had asked."""
    clauses = re.split(r"[।.,;!?]", unicodedata.normalize("NFC", text))
    return not depends(text) and any(NOTHING_ELSE.search(clause) and "पता" not in clause for clause in clauses)


def names_an_extra(text: str) -> bool:
    """Whether they seem to say that something is charged on top."""
    return bool(EXTRA.search(text)) and not says_no(text)


def depends(text: str) -> bool:
    """Whether the words make a charge hang on something that may not happen."""
    words = tokens(text)
    return bool(IF & set(words) or re.search(rf"in case |{WHATEVER}", " ".join(words))) or any(
        (word == "तो" and before in HAPPENS) or (word == "पर" and before.endswith("ने") and before not in ("आने", "जाने"))
        for before, word in zip(words, words[1:])
    )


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
    # price: the base quote. extra: may add to it. maybe: charged only if something turns out to be needed, so kept out
    # of the total. when: how soon. info: anything else.
    kind: str = "info"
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
    days: int | None = None  # how soon, if they named a time
    was: str = ""  # the later day they gave before we asked for a sooner one


@dataclass
class Shop:
    name: str
    language: str = HINDI
    live: bool = True
    heard: list[str] = field(default_factory=list)  # in Hindi or English
    own_words: list[str] = field(default_factory=list)  # the same in their language, if it was translated
    answers: dict[str, Answer] = field(default_factory=dict)
    unclear: set[str] = field(default_factory=set)  # answered, but not in a way we could use
    asks: str | None = None  # what this shop wants to know from the customer
    pushed: bool = False  # whether we have asked if it can be done sooner


class Rejected(ValueError):
    """The claim does not match what the shop said."""


class Board:
    def __init__(
        self, request: str, details: list[str], questions: list[Question], shops: list[str], within: int | None = None
    ):
        self.request = request
        self.wording: dict[str, dict[str, str]] = {}  # the request and the questions in languages other than Hindi
        self.within = within  # in how many days the customer needs it. None: it can wait
        self.details = list(details)
        self.questions = {q.id: replace(q) for q in questions}
        self.shops = {name: Shop(name) for name in shops}

    def worded(self, shop: str, what: str) -> str | None:
        """How the request or a question was put into this shop's language, if it was."""
        return self.wording.get(self.shops[shop].language, {}).get(what)

    def hear(self, shop: str, text: str, own_words: str = "") -> int:
        """Keep one thing the shop said, and its own words if this is a translation. Returns its turn number."""
        self.shops[shop].heard.append(text)
        self.shops[shop].own_words.append(own_words)
        return len(self.shops[shop].heard) - 1

    def record(self, shop: str, question_id: str, value: str, quote: str,
               amount: int | None = None, refused: bool = False, asked: str = "") -> Answer:  # fmt: skip
        """Store an answer, or raise Rejected if the shop didn't say it. A later answer replaces an earlier one.

        `asked` is what we had just asked, as a plain "हाँ" to "कल तक हो जाएगा?" means tomorrow.
        """
        question = self.questions.get(question_id)
        if question is None:
            raise Rejected(f"unknown question {question_id!r}")
        if refused and not self._open(shop, question):
            raise Rejected("they had already answered this")
        self.shops[shop].unclear.add(question_id)  # until everything below passes
        turn = self._turn_of(shop, quote)
        said = self.shops[shop].heard[turn]
        own_words = self.shops[shop].own_words[turn]
        in_their_words = set() if TAMIL_FIGURE.search(own_words) else amounts(own_words)
        percent = None
        if refused:
            amount = None
        elif question.kind == "price" and (amount is None or (amount == 0 and not self._open(shop, question))):
            raise Rejected("a price needs an amount")
        elif question.kind in ("extra", "maybe") and amount != 0 and amount not in amounts(said):
            if rates := percents(said) & percents(quote):
                amount, percent = None, max(rates)
        if amount and (amount not in amounts(said) or (in_their_words and amount not in in_their_words)):
            raise Rejected(f"{amount} was not said")
        answer, before = Answer(value, quote, turn, amount, refused, percent), self.shops[shop].answers.get(question_id)
        if before and amount is not None and before.amount == amount:
            answer = before  # said again, mostly in fewer words
        elif before and question.kind == "price" and amount == self.total(shop)[0]:
            answer = before  # the full bill said back. As the price, its extras would be added twice
        if question.kind == "when" and not refused:
            spoken = set(tokens(said))  # the reader may reword its quote
            named = days(" ".join(part for part in quote.split() if spoken.issuperset(tokens(part))))
            named = days(said) if named is None else named
            no = says_no(said)
            answer.days = days(asked) if named is None and not no else named
            if before and before.days is not None:
                if self._no_new_day(said, asked, answer.days, before.days):
                    self.shops[shop].unclear.discard(question_id)
                    raise Rejected("they had already named a day")
                if answer.days is not None and answer.days < before.days:
                    answer.was = before.value
        self.shops[shop].answers[question_id] = answer
        self.shops[shop].unclear.discard(question_id)
        return answer

    @staticmethod
    def _no_new_day(said: str, asked: str, new: int | None, before: int) -> bool:
        """Whether this leaves the day they gave as it was. Only a clear yes makes it an earlier one."""
        found, ruled_out = _named_days(said)
        if not says_no(said) and new is None:
            return True  # only the tail of what they said, such as "आएगा।"
        if (new is None or new < before) and UNSURE.search(unicodedata.normalize("NFC", said)):
            return True
        # "आज नहीं हो पाएगा", or a plain no to "आज हो सकता है?"
        turned_down = max(ruled_out) if ruled_out else days(asked)
        return not found and says_no(said) and (turned_down is None or turned_down < before)

    @property
    def named_day(self) -> bool:
        """Whether the customer's own words say when they need it."""
        return bool(self.details) and days(self.details[0]) is not None

    def too_slow(self, in_days: int | None) -> bool:
        """Whether it is worth asking for an earlier day: today if it is urgent, or else the day they need it."""
        hoped = 1 if self.within is None else 0 if self.within == 1 and not self.named_day else self.within
        return in_days is not None and in_days > hoped

    def add_question(self, shop: str, label: str, ask: str, quote: str,
                     kind: str = "extra", spoken: str = "") -> tuple[Question, bool]:  # fmt: skip
        """Add something a shop brought up. Returns the question and whether it is new.

        Whether a part is needed depends on the job, not the shop. So once one shop says a charge is only for if it is
        needed, that holds for every shop.
        """
        self._turn_of(shop, quote)
        words = subject(label)
        for question in self.questions.values():
            known = subject(question.label)
            if words and known and (words <= known or known <= words):
                if kind == "maybe" and question.kind == "extra" and question.spoken:
                    question.kind, question.ask = kind, ask
                return question, False
        slug = "_".join(sorted(words)) or "_".join(tokens(label))
        if not slug:
            raise Rejected("a question needs a label")
        if slug in self.questions:
            return self.questions[slug], False
        label = " ".join(word for word in label.split() if word.lower() not in FILLER) or label  # "Gas charge" is "Gas"
        question = Question(slug, label, ask, kind, shop, spoken)
        self.questions[slug] = question
        return question, True

    def ask_customer(self, shop: str, question: str, quote: str) -> None:
        """Keep something the shop wants to know, unless they are already waiting for another answer."""
        self._turn_of(shop, quote)
        self.shops[shop].asks = self.shops[shop].asks or question

    def pending(self, shop: str) -> list[Question]:
        """What this shop still has to tell us: the price, then what a shop brought up, then the rest.

        That includes when it can be done, if they are slow and we haven't asked yet whether it can be sooner.

        Empty once the call is over.
        """
        if not self.shops[shop].live:
            return []
        column = self.shops[shop]
        still = [
            q for q in self.questions.values()
            if self._open(shop, q)
            or (q.kind == "when" and not column.pushed and self.too_slow(column.answers[q.id].days))
        ]  # fmt: skip
        return sorted(still, key=lambda q: (q.kind != "price", q.raised_by is None))

    def finish(self, shop: str) -> None:
        self.shops[shop].live = False
        self.shops[shop].asks = None

    def total(self, shop: str, needed: str | None = None) -> tuple[int | None, bool]:
        """The known total, and whether every charge in it is known. `needed` is a "maybe" to count as well."""
        answers = self.shops[shop].answers
        costs = [q for q in self.questions.values() if q.kind in ("price", "extra") or q.id == needed]
        priced = [a for q in costs if q.kind == "price" and (a := answers.get(q.id)) and a.amount is not None]
        if not priced:
            return None, False
        given = [a for q in costs if (a := answers.get(q.id)) and not a.refused]
        known = sum(a.amount or 0 for a in given) * (100 + sum(a.percent or 0 for a in given)) / 100
        return round(known), not any(self._open(shop, q) or answers[q.id].refused for q in costs)

    def late(self, shop: str) -> int | None:
        """How many days after the customer needs it this shop would be done. None while it may still tell us."""
        when = next((q.id for q in self.questions.values() if q.kind == "when"), None)
        if self.within is None or when is None:
            return 0
        answer = self.shops[shop].answers.get(when)
        if answer is None and self.shops[shop].live:
            return None
        return NEVER if answer is None or answer.days is None else max(0, answer.days - self.within)

    def best(self, needed: str | None = None) -> tuple[str | None, list[str]]:
        """The shop to pick, and the shops that could still turn out better.

        Being in time comes first, or else being the least late, and then the lowest total.
        """
        bills = {name: (self.late(name), *self.total(name, needed)) for name in self.shops}
        full = {name: (late, total) for name, (late, total, complete) in bills.items() if complete and late is not None}
        if not full:
            return None, []
        best = min(full, key=full.get)
        unsure = [
            name for name, (late, total, _) in bills.items()
            if name not in full and ((late or 0, total) < full[best] if total is not None else self.shops[name].live)
        ]  # fmt: skip
        return best, unsure

    def snapshot(self) -> dict:
        """Everything a screen needs to draw the table."""
        best, unsure = self.best()
        in_case = [(q.id, *self.best(q.id)) for q in self.questions.values() if q.kind == "maybe"]
        return {
            "request": self.request,
            "details": self.details,
            "within": self.within,
            "questions": [asdict(q) for q in self.questions.values()],
            "shops": [
                {
                    "name": shop.name,
                    "language": shop.language,
                    "live": shop.live,
                    "asks": shop.asks,
                    "total": self.total(shop.name)[0],
                    "complete": self.total(shop.name)[1],
                    "late": self.late(shop.name),
                    "cells": {q.id: self._cell(shop, q) for q in self.questions.values()},
                }
                for shop in self.shops.values()
            ],
            "best": best,
            "could_be_better": unsure,
            # Who to pick if this part turns out to be needed, once no other shop can change that.
            "in_case": {part: {"best": name, "total": self.total(name, part)[0]}
                        for part, name, others in in_case if name and not others},
        }  # fmt: skip

    def _open(self, shop: str, question: Question) -> bool:
        answer = self.shops[shop].answers.get(question.id)
        if answer is None:
            return True
        unpriced = answer.amount is None and answer.percent is None and not answer.refused
        return unpriced and question.kind in ("extra", "maybe")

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
