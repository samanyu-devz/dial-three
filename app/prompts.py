"""Everything the AI is told, and the fixed lines it speaks without being asked."""

import re

from app.board import (
    EXTRA,
    Board,
    Question,
    amounts,
    days,
    depends,
    names_an_extra,
    nothing_else,
    percents,
    says_no,
    subject,
    tokens,
)
from app.languages import HINDI, SPEECH


def customer_says(question: str, answer: str) -> str:
    return f"(The customer has replied. {question} {answer}. Tell the shopkeeper, then carry on.)"


def request_of(board: Board, shop: str) -> str:
    return board.worded(shop, "request") or board.request


def ask_of(board: Board, shop: str, question: Question) -> str:
    """The question as this shop hears it. What came up during the calls only has a name in English and in Hindi."""
    language = board.shops[shop].language
    if language == HINDI:
        return question.ask
    speech = SPEECH[language]
    ask = {"extra": speech.charge, "maybe": speech.part}.get(question.kind, speech.about)
    return board.worded(shop, question.id) or ask.format(question.label)


def opening(board: Board, shop: str) -> list[str]:
    """Two lines. The first can't be cut off, so everyone hears that we are an AI and the call is recorded."""
    first = next(iter(board.questions.values()))
    who = SPEECH[board.shops[shop].language].opening
    return [who, f"{request_of(board, shop)} {ask_of(board, shop, first)}"]


def charge_name(spoken: str) -> str:
    """Just the thing: "फ़िल्टर का पैसा अलग से होगा" is about "फ़िल्टर"."""
    return re.split(r" (?:का |के |की )?(?:पैसा|पैसे|खर्चा|खर्च|अलग|एक्स्ट्रा|extra)", spoken.strip(" ।?"))[0]


def charge_question(name: str) -> str:
    """What every other shop is asked, in Hindi, about a charge one shop brought up."""
    return SPEECH[HINDI].charge.format(name)


def part_question(name: str) -> str:
    """The same for something that is charged only if it turns out to be needed."""
    return SPEECH[HINDI].part.format(name)


def next_question(board: Board, shop: str) -> str:
    """The next thing to ask, word for word. The code says it when the talker leaves the line hanging."""
    question, column = board.pending(shop)[0], board.shops[shop]
    speech, ask = SPEECH[column.language], ask_of(board, shop, question)
    if question.id in column.unclear:
        return f"{speech.again} {ask}"
    if question.kind == "when" and question.id in column.answers:
        return earlier_day(board, shop)
    if question.id in column.answers:  # they said it is extra, but not how much
        return speech.how_much.format(_name(board, shop, question)) if question.spoken else speech.how_much_that
    return ask


def earlier_day(board: Board, shop: str) -> str:
    speech = SPEECH[board.shops[shop].language]
    return speech.sooner if board.named_day else speech.today


def asked_for_sooner(asked: str) -> bool:
    """Whether our last line asked a shop that had named a day for an earlier one, in whatever words."""
    return "?" in asked and bool(
        re.search(r"आज|जल्दी|\b(today|soon|sooner|earlier|quicker)\b", last_sentence(asked), re.I)
    )


GUARANTEE = re.compile("गारंटी|गारन्टी|वारंटी|वारन्टी|guarantee|warranty", re.I)


def unpriced_extra(reply: str) -> str:
    """The part of their reply that says something costs extra, if they didn't say how much. Else empty."""
    parts = re.split(r"[।;!?]|[.,](?!\d)|(?<!\S)(?:और|and)(?!\S)", reply)
    for n, part in enumerate(parts):
        extra = EXTRA.search(part)
        if not extra or says_no(part[: extra.start()] if extra[0].isascii() else part[extra.end() :]):
            continue
        if not percents(part) and max(amounts(" . ".join(parts[n:])), default=0) < 10:
            return part.strip()
    return ""


def _name(board: Board, shop: str, question: Question) -> str:
    return question.spoken if board.shops[shop].language == HINDI else question.label


def just_told(question: Question, asked: str, reply: str) -> bool:
    """Whether their last words seem to answer this. The reader finds out for sure, but only after the talker has spoken.

    A wrong guess costs little, as the question is back on the talker's list one reply later.
    """
    if question.kind == "when" and GUARANTEE.search(reply):
        return False  # "30 दिन की गारंटी"
    if question.kind == "when":  # unless we asked, "एक मिनट" and "अभी" are only manners of speaking
        named, by_then = days(reply), days(last_sentence(asked))
        heard_us = by_then is not None and not asked.endswith("…")
        in_english = re.search(r"\b(yes|sure|ok|okay|will|can)\b", reply, re.I) and not says_no(reply)
        if heard_us and (in_english or re.search("हाँ|हां|जाएगा|जाएगी", reply)):
            return True  # "संडे तक मिल जाएगा?" "हाँ मिल जाएगा"
        return named is not None and (named > 0 or just_asked(question, asked))
    if question.id == "other":
        if nothing_else(reply) or names_an_extra(reply) or re.search(ASKED["other"], reply, re.I):
            return True  # "और कोई चार्ज नहीं है", or they bring their charges up by themselves
        names_one = unpriced_extra(reply) or depends(reply) or max(amounts(reply), default=0) >= 10
        return bool(names_one and just_asked(question, asked))
    if question.kind == "info":  # "3 महीने की वारंटी है" names what we were about to ask
        same = subject(f"{question.ask} {question.label}") & subject(reply)
        return any(len(word) > 3 and not word.endswith(("गा", "गी", "गे")) for word in same)
    name = subject(f"{question.label} {question.spoken}")
    named = question.kind == "price" or name & (subject(reply) | subject(last_sentence(asked)))
    return bool(named and max(amounts(reply), default=0) >= 10)  # the "एक" in "एक मिनट" is no price


def last_sentence(line: str) -> str:
    """What our line asked, without the price it says back first."""
    return re.split(r"।|\. ", line.rstrip(" ।."))[-1]


def caller(board: Board, shop: str, talk: list[dict]) -> str:
    """Rebuilt before every reply, so a question raised in another call shows up at once.

    Empty once there is nothing left to say but OK. Left to itself the talker then makes up a question, or agrees to a
    repair.
    """
    column = board.shops[shop]
    speech = SPEECH[column.language]
    asked = next((said["content"] for said in reversed(talk) if said["role"] == "assistant"), "")
    # A note from us, such as the customer's answer, is in brackets.
    reply = talk[-1]["content"] if talk and talk[-1]["role"] == "user" and talk[-1]["content"][:1] != "(" else ""

    def line(q):
        if q.id in column.unclear:
            return f"- {q.label}: you couldn't make out their answer. Ask them to say it once more."
        if q.kind == "when" and (q.id in column.answers or q in told_a_late_day):
            return f"- {earlier_day(board, shop)}"
        if q.id in column.answers:
            return f"- {q.label}: they said it is extra but not how much. Ask how much."
        # Said in full again, the talker takes it for the last one.
        if q.kind == "maybe" and {"जरूरत", "need", "needed"} & set(tokens(asked)):
            return f"- {speech.and_part.format(_name(board, shop, q))}"
        return f"- {ask_of(board, shop, q)}"

    # The board is one reply behind, so what they have just said comes first here.
    unpriced = unpriced_extra(reply)
    told_a_late_day, open_still = [], []
    for q in board.pending(shop):
        if q.kind == "when" and q.id in column.answers:
            if not (reply and asked_for_sooner(asked)):  # or they have just answered that
                open_still.append(q)
        elif q.kind == "when" and just_told(q, asked, reply) and board.too_slow(days(reply)):
            told_a_late_day.append(q)
        elif (
            unpriced
            and q.kind == "extra"
            and subject(f"{q.label} {q.spoken}") & subject(f"{unpriced} {last_sentence(asked)}")
        ):
            continue  # asked about in a better way below
        elif not just_told(q, asked, reply):
            open_still.append(q)
    lines = [f"- {unpriced}: they said it is extra but not how much. Ask how much."] if unpriced else []
    lines += map(line, told_a_late_day + open_still)
    if reply and not lines and not column.asks and "?" not in reply:
        return ""
    # Shown the whole list, it skips ahead. With no way out, it makes something up.
    now, instead = [*lines, *2 * [f"- Nothing. Say only: {speech.ok}"]][:2]
    waiting = (
        f"\nYou are already checking this with the customer, so don't guess: {column.asks}\n" if column.asks else ""
    )
    known = "\n".join(f"- {d}" for d in board.details)
    return f"""You are an AI assistant, on the phone with a shopkeeper in India to find something out for a customer. You are a woman.

What the customer needs: {request_of(board, shop)}
What you know:
{known}

Ask this now:
{now}
Only if they have just told you that, or won't say, ask this instead:
{instead}
{waiting}
How to talk:
- Like a friendly person on a quick call: at most 14 words of everyday spoken {speech.style}. Common English words are fine.
- Get to the point, in the simplest words, the way people talk in a shop. No long or formal words.
- First react to what they just said, in two or three words that fit, such as: {speech.reactions} Never react the same way twice in a row.
- If they just told you a price, react by saying the figure back, such as: {speech.price_back} They will correct you if you misheard.
- If they want you to repeat, say your last question again in simpler words.
- If they asked you something about the job, such as the company, the model or the address, answer it from "What you know" before anything else. If it isn't there, say only: {speech.checking}
- Then ask what you have to ask now, one thing at a time, and end the question with "?".
- If they answered only in part, take what they said as settled and ask only for what is missing.
- If they didn't answer your last question at all, ask it again in other words. Never ask the same thing twice in the same words.
- A line of yours that ends in "…" was cut off there. They didn't hear the rest.

Limits:
- Ask only what you were told to ask, nothing else.
- If they won't tell you something, accept it and go on.
- You only collect information. Never bargain over the price, book, agree to anything, or offer to send or do anything.
- If they offer to send someone or to keep something ready, say you will ask the customer first.
- Never say a price they haven't said in this call.
- Never mention other shops, or that you are calling anyone else. If they ask about that, don't deny it either. Say you can't talk about that.
- If they ask who you are, say you are a customer's AI assistant, calling to ask for a rate.
- Plain spoken words only. No lists, symbols, brackets or notes."""


READER = """You read one reply from an Indian shopkeeper on a phone call and report what it settles.

Report only what the shopkeeper said in NEW REPLY. The other lines are there so you can understand it. A short reply, such as a bare figure, answers what the caller just asked and nothing else.

asks_quote: the words in NEW REPLY with which the shopkeeper asked for a detail of the job, such as the model, the address or the size, copied exactly. Empty if they asked for none. "और कुछ?" and "बोलिए" ask for none.
shop_asks: that question in plain English, or null.

answers: one entry for each listed question, the one the caller just asked first. Most replies settle one, so most entries are "not_mentioned". A figure that is only charged if something turns out to be needed, such as "पाइप बदलना पड़ा तो 400", is never the price.
- question_id: exactly as listed.
- quote: only the words in NEW REPLY that settle this question or refuse to, copied exactly in the same script. Empty only for "not_mentioned".
- status: what NEW REPLY says about it.
  "not_mentioned": nothing.
  "costs_money": it costs something, with or without a figure.
  "only_if_needed": it is charged only if it turns out to be needed, and they said how much.
  "no_extra_cost": it is free, included, or nothing more is charged.
  "other_answer": an answer that is not about money, such as a day.
  "refused": they won't or can't say, such as "देखकर ही बता पाएँगे".
- value: the answer in a few plain English words, never Hindi, for a table cell.
- amount: the one figure in rupees they said for this, as a whole number. Never add figures together. null if they said no figure or only a percentage. For a range, use the higher figure and put the range in value.

new_conditions: an extra charge, something that is charged only if it turns out to be needed, a free extra or a lesser quality that the shopkeeper brought up and no listed question covers. One entry for each thing they named, even in the same sentence. Usually empty. None of these is a new condition: the price, a price range, a corrected price, when it can be done, that they must look first, or anything they asked.
- quote: only the words in NEW REPLY that bring it up, with its figure.
- label: 1 to 3 English words, such as "Gas charge".
- spoken: only the name of that thing in Hindi, in Devanagari, such as "गैस" or "होम डिलीवरी". No verb, and no word for price or extra.
- ask: one short polite Hindi question in Devanagari for asking anyone else about it. Don't mention any shop.
- kind: "costs_money" if it adds to the bill, "only_if_needed" if it is charged only when it turns out to be needed, "no_extra_cost" if they said this thing is free or included, or "quality" if the customer may get something lesser, such as a copy instead of an original part.
- value, amount: this shop's own answer, as above.

For example, "कौन सा मॉडल है? स्क्रीन 3200 की, फिटिंग के 300 अलग।" gives shop_asks "Which model is it?", a price of 3200 from "स्क्रीन 3200 की", and one new condition, "Fitting", of 300 from "फिटिंग के 300 अलग".
"चेक करने के 300, मोटर बदलनी पड़ी तो 1800 और बेल्ट गई तो 400।" gives a price of 300 from "चेक करने के 300", and two new conditions that are "only_if_needed": "Motor" of 1800 from "मोटर बदलनी पड़ी तो 1800", and "Belt" of 400 from "बेल्ट गई तो 400"."""


def _pick(instructions: str, **options: str) -> dict:
    """A question for Sarvam Prism, which scores each option by its description."""
    return {"type": "choice", "instructions": instructions, "criteria": options}


SHOP = _pick(
    "Could a local shop or worker in India name a price for this?",
    yes="Yes: a repair, a service, something to buy or rent, or someone to hire, however it is worded",
    not_for_shops="No: a general question, a chat, a reminder, or a message to someone",
    unclear="Can't tell: a greeting, random letters, or a request that names nothing",
    not_allowed="It must not be asked: illegal or abusive, such as drugs, weapons, fake papers, or insulting someone",
)
JOB = _pick(
    "What kind of job is this?",
    look_first="Something is broken, and a repair person has to look at it before they can say what it needs",
    clear="The customer already says what is to be done, such as a service, a puncture, a refill or a new screen",
    supply="Something to buy, rent, have made or delivered, or someone to hire",
)
NEEDED = _pick(
    "How soon does the customer need this?",
    now="Within a day. Something used every day has stopped working or is lost, even if they only ask to have it checked, "
    "or it is medicine or an emergency",
    named="On or by a day the customer named",
    later="It can wait: routine service, something new, or they said there is no hurry",
)
KNOWN = _pick(
    "Where is the answer to the shopkeeper's question?",
    known="customer_needs or known_facts give it",
    customer_unsure="known_facts say the customer doesn't know this, or isn't sure",
    missing="Nowhere. Only the customer can tell, such as an address, a colour, an age or a name",
)


PLANNER = """You turn a customer's request in India into a short phone enquiry that will be read out to three shops. LOOK FIRST says whether something is broken that a repair person must look at before anyone knows what it needs.

- request: what the customer needs, as one short polite Hindi sentence in Devanagari that ends in चाहिए, करवानी है or करवाना है, such as: Activa की सर्विस करवानी है। If something is broken, say what is wrong and nothing about parts, such as: फ्रिज ठंडा नहीं कर रहा, ठीक करवाना है।
- price_ask: one short Hindi question asking what the thing or the work itself costs, such as: सर्विस का कितना लगेगा? or: एक पत्ते का कितना लगेगा?
- parts: if LOOK FIRST is yes, one entry for each part they think may be the cause, such as two for "maybe the motor or the belt". Otherwise empty.
  - label: 1 or 2 English words, such as "Motor". spoken: its name in Hindi, in Devanagari, such as "मोटर". typical_price: a realistic price in rupees, as a whole number.
- when_ask: one short Hindi question asking how soon it can be done or delivered, such as: कब तक हो जाएगा? If they named a day, ask about that day instead, such as: संडे तक मिल जाएगा?
- questions: what else they asked to know, only if it isn't covered above. Usually empty. Never what the customer wants, such as which model or which day, and never price, extra charges or time.
  - label: 1 or 2 English words, such as "Warranty". ask: one short polite Hindi question in Devanagari.
- typical_price: a realistic price in rupees for what price_ask asks about, in an Indian city, as a whole number. If LOOK FIRST is yes, what it costs to have someone look at it, such as 300.
- typical_extra: the extra charge shops most often add on top of this, in 1 to 3 English words, such as "Gas refill" or "Home delivery". If LOOK FIRST is yes, "Repair labour". Always give one.
- typical_extra_price: a realistic price in rupees for that extra."""


def wording(language: str) -> str:
    speech = SPEECH[language]
    return f"""You put a short phone enquiry to a shop in India into everyday spoken {speech.style}. You get the customer's own words and the lines of the enquiry in Hindi. Say the same as each Hindi line, the way a friendly person would on a quick call, and add nothing. The rest of the call sounds like this: {speech.other}

- request: what the customer needs, as one short polite sentence that ends in a full stop.
- price: the question about the price, as one short question.
- when: the question about how soon, as one short question. If it names a day, name the same day.
- also: the last question, as one short question. Empty if there is none."""


def translator(language: str) -> str:
    return f"""You translate a phone call with a shopkeeper in India into plain English. A machine wrote the lines down, in everyday spoken {SPEECH[language].style.split()[0]}. You get one or more lines, numbered. Translate each by itself, under its own number.

- Write English only, even if most of the line is in English already. Say what the line says, and nothing it doesn't. Never answer it, explain it or leave a part out.
- Write each figure as one number in digits, even if part of it is in words. Keep every day and time, every yes and no, and every "if".
- What costs extra stays extra, what is included stays included, and what they won't say stays unsaid.
- A question stays a question."""


def translation_schema(lines: int) -> dict:
    """Named after the language, or it hands back a line that is half in English already."""
    return _object({f"english_{n}": {"type": "string"} for n in range(1, lines + 1)})


ASKED = {
    "other": r"अलावा|और (कोई|कुछ)|इतना ही|\b(any|no) other|\b(any|no)thing (else|more)|apart from|that('s| is) all",
    "when": r"कब|देर|दिन|जल्दी|टाइम|समय|आज|कल|\bwhen\b|\bhow (long|soon)|\btime\b",
}


def just_asked(question: Question, asked: str) -> bool:
    """Whether our last sentence asked this, in whatever words the talker chose. Only knows the two it is used for."""
    last = last_sentence(asked)
    if question.id == "when" and GUARANTEE.search(last):
        return False
    return bool(re.search(ASKED[question.id], last, re.I)) or (question.id == "when" and days(last) is not None)


def listed(board: Board, asked: str) -> list[Question]:
    """The questions the reader may settle. "Any other charge?" is only one of them when we have just asked it.

    Otherwise a new charge gets filed under it, and the other shops never hear the question.
    """
    return [q for q in board.questions.values() if q.id != "other" or just_asked(q, asked)]


def reader_input(board: Board, shop: str, asked: str, reply: str) -> str:
    answers = board.shops[shop].answers
    questions = "\n".join(
        f"- {q.id} ({q.label}): {q.ask} {answers[q.id].value if q.id in answers else 'Not answered yet.'}"
        for q in listed(board, asked)
    )
    return (
        f"CUSTOMER NEEDS: {board.request}\n\nQUESTIONS, AND WHAT THIS SHOP HAS SAID SO FAR:\n{questions}\n\n"
        f"CALLER JUST SAID: {asked}\nNEW REPLY: {reply}"
    )


_VALUE = {"value": {"type": "string"}, "amount": {"type": ["integer", "null"]}}
_QUOTE = {"quote": {"type": "string"}}  # comes first, so the answer is worked out from the shop's own words


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _list(**properties: dict) -> dict:
    return {"type": "array", "items": _object(properties)}


def _one_of(*words: str) -> dict:
    return {"type": "string", "enum": list(words)}


# The prompts must describe the fields in the order they have here. The model can only write them in this order, and
# when it expects another one it fills the answer with blank lines until it runs out.
def reader_schema(board: Board, asked: str) -> dict:
    return _object(
        {
            "asks_quote": {"type": "string"},
            "shop_asks": {"type": ["string", "null"]},
            "answers": _list(
                question_id=_one_of(*(q.id for q in listed(board, asked))),
                **_QUOTE,
                status=_one_of(
                    "not_mentioned", "costs_money", "only_if_needed", "no_extra_cost", "other_answer", "refused"
                ),
                **_VALUE,
            ),
            "new_conditions": _list(
                **_QUOTE,
                label={"type": "string"},
                spoken={"type": "string"},
                ask={"type": "string"},
                kind=_one_of("costs_money", "only_if_needed", "no_extra_cost", "quality"),
                **_VALUE,
            ),
        }
    )


PLANNER_SCHEMA = _object(
    {
        "request": {"type": "string"},
        "price_ask": {"type": "string"},
        "parts": _list(label={"type": "string"}, spoken={"type": "string"}, typical_price={"type": "integer"}),
        "when_ask": {"type": "string"},
        "questions": _list(label={"type": "string"}, ask={"type": "string"}),
        "typical_price": {"type": "integer"},
        "typical_extra": {"type": "string"},
        "typical_extra_price": {"type": "integer"},
    }
)


WORDING_SCHEMA = _object({name: {"type": "string"} for name in ("request", "price", "when", "also")})


def practice_facts(
    price: int,
    extra: str,
    cost: int,
    when: str,
    brings_it_up: bool,
    parts: list[tuple[str, int]] = (),
    what: str = "Price",
    guarantee: str = "",
) -> str:
    """What an AI shopkeeper knows. One that doesn't bring up the extra shows whether the question reached it."""
    terms = f"{extra} is {cost} rupees extra." if cost else f"{extra} is included, no extra charge."
    habit = (
        "Mention that it is separate when you tell the price, but say how much only if asked."
        if brings_it_up
        else "Never bring this up yourself, only if asked."
    )
    needed = "".join(f"\n- If {part} is needed: {rupees} rupees more. Say so only if asked." for part, rupees in parts)
    promise = f"\n- Guarantee on the work: {guarantee}." if guarantee else ""
    return f"- {what}: {price} rupees.\n- {terms} {habit}{needed}\n- Can be done: {when}.{promise}"


def practice_shop(facts: str, language: str) -> str:
    return f"""You are a busy shopkeeper in India, talking to a caller on the phone. You are a man.

Facts about your shop. Never change them:
{facts}

Rules:
- Reply with one short sentence, at most 14 words, in everyday spoken {SPEECH[language].style}, the way a shopkeeper really talks: friendly and a little hurried.
- Say numbers {SPEECH[language].figures}.
- Answer only what you are asked, unless your facts say to mention something.
- If the caller says one of your figures back wrongly, correct it before anything else.
- If you are asked what some part or work would cost if it is needed, and your facts don't say, name one realistic price in rupees and keep to it.
- If you are asked whether there is any other charge, say there is none. If you are asked anything else your facts don't cover, say it is not a problem.
- Plain spoken words only. No lists, symbols or notes."""
