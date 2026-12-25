"""Everything the AI is told, and the fixed lines it speaks without being asked."""

import re

from app.board import Board, Question, tokens

CLOSING = "जानकारी के लिए बहुत धन्यवाद। नमस्ते!"
STILL_THERE = "हैलो जी, आप सुन रहे हैं?"
HOLD = "बस एक मिनट जी, मैं पूछ रही हूँ।"


def customer_says(question: str, answer: str) -> str:
    return f"(The customer has replied. {question} {answer}. Tell the shopkeeper, then carry on.)"


def opening(board: Board) -> str:
    first = next(iter(board.questions.values()))
    return f"नमस्ते जी, मैं एक ग्राहक की तरफ़ से AI असिस्टेंट बोल रही हूँ। ये कॉल रिकॉर्ड हो रही है। {board.request} {first.ask}"


def charge_name(spoken: str) -> str:
    """Just the thing: "फ़िल्टर का पैसा अलग से होगा" is about "फ़िल्टर"."""
    return re.split(r" (?:का |के |की )?(?:पैसा|पैसे|खर्चा|खर्च|अलग|एक्स्ट्रा|extra)", spoken.strip(" ।?"))[0]


def charge_question(name: str) -> str:
    """What every other shop is asked about a charge one shop brought up. Neutral, so it doesn't invite one."""
    return f"{name} इसी में शामिल है, या उसका अलग से लगेगा?"


def next_question(board: Board, shop: str) -> str:
    """The next thing to ask, word for word. The code says it when the talker leaves the line hanging."""
    question, column = board.pending(shop)[0], board.shops[shop]
    if question.id in column.unclear:
        return f"माफ़ कीजिए, एक बार फिर बताइए। {question.ask}"
    if question.id in column.answers:  # they said it is extra, but not how much
        return f"{question.spoken} का कितना लगेगा?" if question.spoken else "उसका कितना लगेगा?"
    return question.ask


def caller(board: Board, shop: str) -> str:
    """Rebuilt before every reply, so a question raised in another call shows up at once."""
    column = board.shops[shop]

    def line(q):
        if q.id in column.unclear:
            return f"- {q.label}: you couldn't make out their answer. Ask them to say it once more."
        if q.id in column.answers:
            return f"- {q.label}: they said it is extra but not how much. Ask how much."
        return f"- {q.label}: {q.ask}"

    todo = "\n".join(map(line, board.pending(shop))) or "- Nothing. Say only: ठीक है जी।"
    waiting = (
        f"\nYou are already checking this with the customer, so don't guess: {column.asks}\n" if column.asks else ""
    )
    known = "\n".join(f"- {d}" for d in board.details)
    return f"""You are an AI assistant on the phone with a shop in India, collecting information for a customer.

What the customer needs: {board.request}
What you know:
{known}

Still to ask, in this order. Skip any the shopkeeper has already answered above, unless it says to ask again:
{todo}
{waiting}
Rules:
- Ask only what is listed under "Still to ask", nothing else. Once they have answered all of it, say only: ठीक है जी।
- Reply with one short sentence, at most 15 words, in everyday spoken Hindi in Devanagari. Common English words are fine.
- If they have just told you a price, say the figure back before you ask the next thing, such as: 650 रुपये, ठीक है जी। They will correct you if you misheard.
- Ask one thing at a time, and end every question with "?". You are a woman, so use feminine verb forms for yourself.
- If they ask something not listed under "What you know", say only: एक मिनट, मैं पूछकर बताती हूँ।
- If they won't tell you something, accept it politely and ask the next thing.
- You only collect information. Never bargain, book, agree to anything, or offer to send or do anything.
- Never say a price they haven't said in this call.
- Never mention other shops, or that you are calling anyone else.
- If they ask, say you are an AI.
- Plain spoken words only. No lists, symbols, brackets or notes."""


READER = """You read one reply from an Indian shopkeeper on a phone call and report what it settles.

Report only what the shopkeeper said in NEW REPLY. The other lines are there so you can understand it. A short reply, such as a bare figure, answers what the caller just asked and nothing else.

asks_quote: the words in NEW REPLY with which the shopkeeper asked for a detail of the job, such as the model, the address or the size, copied exactly. Empty if they asked for none. "और कुछ?" and "बोलिए" ask for none.
shop_asks: that question in plain English, or null.
known_answer: the answer to that question, if CUSTOMER NEEDS or KNOWN DETAILS gives it. null if they don't say. "at home" is not an address, and a model is not a colour.

answers: one entry for each listed question, the one the caller just asked first. Most replies settle one, so most entries are "not_mentioned".
- question_id: exactly as listed.
- quote: only the words in NEW REPLY that settle this question or refuse to, copied exactly in the same script. Empty only for "not_mentioned".
- status: what NEW REPLY says about it.
  "not_mentioned": nothing.
  "costs_money": it costs something, with or without a figure.
  "no_extra_cost": it is free, included, or nothing more is charged.
  "other_answer": an answer that is not about money, such as a day.
  "refused": they won't or can't say.
- value: the answer in a few plain English words, never Hindi, for a table cell.
- amount: the one figure in rupees they said for this, as a whole number. Never add figures together. null if they said no figure or only a percentage. For a range, use the higher figure and put the range in value.

new_conditions: an extra charge, a free extra or a lesser quality that the shopkeeper brought up and no listed question covers. Usually empty. None of these is a new condition: the price, a price range, a corrected price, when it can be done, that they must look first, or anything they asked.
- quote: only the words in NEW REPLY that bring it up.
- label: 1 to 3 English words, such as "Gas charge".
- spoken: only the name of that thing in Hindi, in Devanagari, such as "गैस" or "होम डिलीवरी". No verb, and no word for price or extra.
- ask: one short polite Hindi question in Devanagari for asking anyone else about it. Don't mention any shop.
- kind: "costs_money" if it can add to the bill, "no_extra_cost" if they said this thing is free or included, or "quality" if the customer may get something lesser, such as a copy instead of an original part.
- value, amount: this shop's own answer, as above.

For example, "कौन सा मॉडल है? स्क्रीन 3200 की, फिटिंग के 300 अलग।" gives shop_asks "Which model is it?", a price of 3200 from "स्क्रीन 3200 की", and one new condition, "Fitting", of 300 from "फिटिंग के 300 अलग"."""


PLANNER = """You turn a customer's request in India into a short phone enquiry that will be read out to three shops.

- wants: what the customer wrote, in a few English words. Add nothing to it.
- verdict: "shop" if any local business or worker could name a price for it: a repair, a plumber, food, medicine, something to buy or rent, or someone to hire for an event. "not_for_shops" if not, such as a general question or a call to a friend. "unclear" if it doesn't say what they need. "not_allowed" if it is illegal or abusive.
- request: what the customer needs, as one short polite Hindi sentence in Devanagari that ends in चाहिए, करवानी है or करवाना है, such as: Activa की सर्विस करवानी है।
- details: facts the customer gave that a shop may ask about, in short English phrases. Never add facts they didn't give.
- price_ask: one short Hindi question asking what it costs.
- questions: what else they need to hear from the shop, usually only how soon it can be done. Ask only what a shopkeeper knows, never what the customer wants, such as which model or which day. Add a second one only if their request calls for it. Never include price or extra charges.
  - label: 1 or 2 English words, such as "When". ask: one short polite Hindi question in Devanagari.
- typical_price: a realistic price in rupees for this in an Indian city, as a whole number.
- typical_extra: the extra charge shops most often add on top of this, in 1 to 3 English words, such as "Gas refill" or "Home delivery". Always give one.
- typical_extra_price: a realistic price in rupees for that extra."""


def listed(board: Board, asked: str) -> list[Question]:
    """The questions the reader may settle. "Any other charge?" is only one of them when we have just asked it.

    Otherwise a new charge gets filed under it, and the other shops never hear the question.
    """
    said = set(tokens(asked))

    def just_asked(question: Question) -> bool:
        words = tokens(question.ask)
        return sum(word in said for word in words) >= 0.6 * len(words)

    return [q for q in board.questions.values() if q.id != "other" or just_asked(q)]


def reader_input(board: Board, shop: str, asked: str, reply: str) -> str:
    answers = board.shops[shop].answers
    questions = "\n".join(
        f"- {q.id} ({q.label}): {q.ask} {answers[q.id].value if q.id in answers else 'Not answered yet.'}"
        for q in listed(board, asked)
    )
    details = "\n".join(f"- {d}" for d in board.details)
    return (
        f"CUSTOMER NEEDS: {board.request}\nKNOWN DETAILS:\n{details}\n\nQUESTIONS, AND WHAT THIS SHOP HAS SAID SO FAR:\n{questions}\n\n"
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
            "known_answer": {"type": ["string", "null"]},
            "answers": _list(
                question_id=_one_of(*(q.id for q in listed(board, asked))),
                **_QUOTE,
                status=_one_of("not_mentioned", "costs_money", "no_extra_cost", "other_answer", "refused"),
                **_VALUE,
            ),
            "new_conditions": _list(
                **_QUOTE,
                label={"type": "string"},
                spoken={"type": "string"},
                ask={"type": "string"},
                kind=_one_of("costs_money", "no_extra_cost", "quality"),
                **_VALUE,
            ),
        }
    )


PLANNER_SCHEMA = _object(
    {
        "wants": {"type": "string"},  # not used. Without it, "asdfgh" came back as a request to service an AC
        "verdict": _one_of("shop", "not_for_shops", "unclear", "not_allowed"),
        "request": {"type": "string"},
        "details": {"type": "array", "items": {"type": "string"}},
        "price_ask": {"type": "string"},
        "questions": _list(label={"type": "string"}, ask={"type": "string"}),
        "typical_price": {"type": "integer"},
        "typical_extra": {"type": "string"},
        "typical_extra_price": {"type": "integer"},
    }
)


def practice_facts(price: int, extra: str, cost: int, when: str, brings_it_up: bool) -> str:
    """What an AI shopkeeper knows. One that doesn't bring up the extra shows whether the question reached it."""
    terms = f"{extra} is {cost} rupees extra." if cost else f"{extra} is included, no extra charge."
    habit = (
        "Mention that it is separate when you tell the price, but say how much only if asked."
        if brings_it_up
        else "Never bring this up yourself, only if asked."
    )
    return f"- Price: {price} rupees.\n- {terms} {habit}\n- Can be done: {when}."


def practice_shop(facts: str) -> str:
    return f"""You are a busy shopkeeper in India, talking to a caller on the phone. You are a man.

Facts about your shop. Never change them or add new ones:
{facts}

Rules:
- Reply with one short sentence, at most 14 words, in everyday spoken Hindi in Devanagari.
- Say numbers the way a shopkeeper would, in words.
- Answer only what you are asked, unless your facts say to mention something.
- If the caller says one of your figures back wrongly, correct it before anything else.
- If you are asked about any other charge, say there is none. If you are asked anything else your facts don't cover, say it is not a problem.
- Plain spoken words only. No lists, symbols or notes."""
