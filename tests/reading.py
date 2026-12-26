"""How well replies are read: real shopkeeper lines, the real reader model, the real board. Costs a few paise.

    python -m tests.reading           each reply three times, about two minutes
    python -m tests.reading 1         once
    python -m tests.reading 1 tamil   the Tamil ones instead, which also takes a few rupees of translation

The model doesn't answer the same way every time, so one pass proves little. Each case says what the caller had just
asked, what the shop replied, and what the board should hold afterwards.
"""

import asyncio
import sys
from dataclasses import dataclass, field

from dotenv import load_dotenv
from loguru import logger

from app.board import Board, Question
from app.call import Call
from app.languages import HINDI, SPEECH
from app.planner import OTHER
from app.prompts import part_question
from app.sarvam import SarvamError

PRICE, WHEN = "सर्विस का कितना लगेगा?", "ये काम कब तक हो जाएगा?"
GAS, GST = "गैस रिफिल का अलग से कितना लगेगा?", "क्या GST अलग से लगेगा?"
SCREEN, HOW_LONG, FITTING = "स्क्रीन बदलने का कितना लगेगा?", "कितनी देर में हो जाएगा?", "फिटिंग का अलग से लगेगा क्या?"
CONDENSER, COIL = part_question("कंडेंसर"), part_question("कॉइल")
LOOK_FIRST = SPEECH[HINDI].look_first
SOME, ANY = "any answer", object()  # it must be settled somehow; it may be settled or not


@dataclass
class Case:
    asked: str
    reply: str
    settles: dict = field(default_factory=dict)  # question id to the amount, "18%", "refused" or a word in the answer
    raises: dict = field(default_factory=dict)  # words in the new question's label and kind to its amount
    asks: bool = False  # whether the shop wants to know something from the customer
    known: dict = field(default_factory=dict)  # what this shop had already told us. None: extra, but not how much
    job: str = "ac"
    language: str = HINDI


KNOWN = {"price": 600}
GAS_IS_EXTRA = KNOWN | {"gas_refill": None}
CASES = [
    Case(PRICE, "₹750 लगेंगे।", {"price": 750}),
    Case(PRICE, "सात सौ पचास।", {"price": 750}),
    Case(PRICE, "600 रुपये लगेंगे और गैस रिफिल का पैसा अलग से होगा।", {"price": 600, "gas_refill": None}),
    Case(PRICE, "₹540 प्लस 18% GST।", {"price": 540, "gst": "18%"}),
    Case(PRICE, "पाँच सौ से सात सौ के बीच लग जाएगा।", {"price": 700}),
    Case(PRICE, "डेढ़ टन है ना? 700 लगेंगे।", {"price": 700}),
    Case(PRICE, "सर्विस के 600 और विज़िटिंग चार्ज 200 अलग।", {"price": 600, "other": ANY}, {"visit": 200}),
    Case(PRICE, "हाँ जी, बोलिए।"),
    Case(PRICE, "एक मिनट रुकिए।"),
    Case(PRICE, "AC किस कंपनी का है?", asks=True),
    Case(PRICE, "कहाँ आना है, एड्रेस बताइए।", asks=True),
    Case(PRICE, "फोन पर रेट नहीं बताते, दुकान पर आ जाइए।", {"price": "refused"}),
    Case(WHEN, "कल हो जाएगा।", {"when": "tomorrow"}, known=KNOWN),
    Case(WHEN, "आज शाम को आ जाएगा।", {"when": "evening"}, known=KNOWN),
    Case(WHEN, "कारीगर आज नहीं है, परसों आएगा।", {"when": "day after"}, known=KNOWN),
    Case(WHEN, "कल सुबह, और पाइप बदलना पड़ा तो 400 अलग।", {"when": "tomorrow", "other": ANY}, {"pipe maybe": 400},
         known=KNOWN),
    Case(WHEN, "कल हो जाएगा, और सुनिए, सर्विस के 700 लगेंगे, 600 नहीं।", {"when": "tomorrow", "price": 700}, known=KNOWN),
    Case(GAS, "गैस रिफिल के ₹2200 अलग से लगेंगे।", {"gas_refill": 2200}, known=KNOWN),
    Case(GAS, "2200 रुपये लगेंगे।", {"gas_refill": 2200}, known=KNOWN),
    Case(GAS, "वो इसी में शामिल है।", {"gas_refill": 0}, known=KNOWN),
    Case(GAS, "नहीं जी, गैस का कुछ नहीं लगेगा।", {"gas_refill": 0}, known=KNOWN),
    Case(GAS, "वो तो देखकर ही बता पाएँगे।", {"gas_refill": "refused"}, known=KNOWN),
    Case(GST, "हाँ, 18% अलग से।", {"gst": "18%"}, known=KNOWN),
    Case(GST, "GST इसी में है।", {"gst": 0}, known=KNOWN),
    Case(OTHER.ask, "नहीं जी, बस इतना ही।", {"other": 0}, known=KNOWN),
    Case(OTHER.ask, "नहीं, सब मिलाकर 600 ही है।", {"other": 0}, known=KNOWN),
    Case(OTHER.ask, "नहीं जी, और कोई चार्ज नहीं लगेगा, कोई दिक्कत नहीं है।", {"other": 0}, known=KNOWN),
    Case(OTHER.ask, "नहीं, इसके अलावा और कोई चार्ज नहीं लगेगा।", {"other": 0}, known=GAS_IS_EXTRA),
    Case(OTHER.ask, "उसका कोई चार्ज नहीं लगेगा।", {"other": 0}, known=GAS_IS_EXTRA),
    Case(PRICE, "800 रुपये लगेंगे और होम विज़िट का अलग से चार्ज होगा।", {"price": 800}, {"visit": None}),
    Case(OTHER.ask, "हाँ, विज़िटिंग चार्ज ₹200 अलग से लगेगा।", {"other": ANY}, {"visit": 200}, known=KNOWN),
    Case(OTHER.ask, "कोई पार्ट बदलना पड़ा तो उसका अलग लगेगा।", {"other": ANY}, {"part maybe": None}, known=KNOWN),
    Case(f"2600 रुपये, ठीक है जी। {WHEN}", "नहीं नहीं, 600 रुपये।", {"price": 600}, known={"price": 2600}),
    Case(f"2600 रुपये, ठीक है जी। {WHEN}", "2600 नहीं, 600। कल हो जाएगा।", {"price": 600, "when": "tomorrow"},
         known={"price": 2600}),
    Case(f"600 रुपये, ठीक है जी। {WHEN}", "हाँ जी, कल तक।", {"when": "tomorrow"}, known=KNOWN),
    Case(f"गैस के 2500, ठीक है जी। {OTHER.ask}", "नहीं, और कुछ नहीं लगेगा।", {"other": 0}, known=KNOWN | {"gas_refill": 2500}),
    Case(PRICE, "225 रुपये लगेंगे।", {"price": 225}),
    Case("ठीक है जी, धन्यवाद।", "हाँ जी, बताइए क्या एड्रेस है?", asks=True, known=KNOWN),
    Case("समझ गई जी।", "ठीक है, और कुछ?", known=KNOWN),
    Case(PRICE, "700 लगेंगे, विज़िट फ्री है।", {"price": 700}, {"visit": ANY}),
    Case(WHEN, "आज ही कर देंगे, पर पार्ट कॉपी वाला लगेगा, ओरिजिनल नहीं।", {"when": "today"}, {"part": None}, known=KNOWN),
    Case(GAS, "गैस का 1800, और सर्विस का 600 तो बता ही दिया।", {"gas_refill": 1800}, known=KNOWN),
]  # fmt: skip
PHONE = [
    Case(SCREEN, "बत्तीस सौ।", {"price": 3200}),
    Case(SCREEN, "3200 लगेंगे, फिटिंग साथ में।", {"price": 3200, "fitting": 0}),
    Case(SCREEN, "साढ़े तीन हज़ार, एक घंटे में दे देंगे।", {"price": 3500, "when": "hour"}),
    Case(SCREEN, "ओरिजिनल 4200 की है, कॉपी 1800 में हो जाएगी।", {"price": SOME},
         {"cop": ANY, "original": ANY, "quality": ANY}),
    Case(SCREEN, "फोन देखे बिना नहीं बता सकते।", {"price": "refused"}),
    Case(SCREEN, "3200 से कम नहीं होगा।", {"price": 3200}),
    Case(SCREEN, "कौन सा कलर है, ब्लैक?", asks=True),
    Case(SCREEN, "भैया अभी दुकान बंद है, कल फ़ोन करना।", {"price": ANY, "when": ANY}),
    Case(SCREEN, "हैलो? आवाज़ नहीं आ रही।"),
    Case(SCREEN, "आप कौन बोल रहे हो?"),
    Case(HOW_LONG, "दो घंटे बैठना पड़ेगा।", {"when": "hour"}, known={"price": 3200}),
    Case(HOW_LONG, "हाँ हो जाएगा, टेंशन मत लो।", {"when": ANY}, known={"price": 3200}),
    Case(FITTING, "फिटिंग के तीन सौ।", {"fitting": 300}, known={"price": 3200}),
    Case(SCREEN, "3200, और होम डिलीवरी अलग से लगेगी।", {"price": 3200}, {"delivery": None}),
    Case(SCREEN, "2900 और टफन ग्लास डेढ़ सौ का।", {"price": 2900}, {"glass": 150}),
    Case(HOW_LONG, "शाम तक, पर पिकअप चार्ज 100 अलग है।", {"when": "evening"}, {"pick": 100}, known={"price": 3200}),
    Case(OTHER.ask, "ग्लास लगवाना हो तो 150 और।", {"other": ANY}, {"glass": 150}, known={"price": 3200}),
    Case(OTHER.ask, "बस वारंटी नहीं मिलेगी।", {"other": ANY}, {"warranty": ANY}, known={"price": 3200}),
]  # fmt: skip
PRICE_TA, WHEN_TA = "Service எவ்வளவு ஆகும்?", "நாளைக்குள்ள முடியுமா?"
GAS_TA, GST_TA = (SPEECH["ta-IN"].charge.format(name) for name in ("Gas refill", "GST"))
OTHER_TA = SPEECH["ta-IN"].other
IN_TAMIL = [
    Case(PRICE_TA, "600 ரூபாய் ஆகும், gas தனி.", {"price": 600, "gas_refill": None}),
    Case(PRICE_TA, "எழுநூத்தி அம்பது ரூபாய் ஆகும்.", {"price": 750}),
    Case(PRICE_TA, "650, home delivery-க்கு 80 தனி.", {"price": 650}, {"delivery": 80}),
    Case(PRICE_TA, "Phone-ல rate சொல்ல மாட்டோம்ங்க.", {"price": "refused"}),
    Case(PRICE_TA, "என்ன company AC அது?", asks=True),
    Case(PRICE_TA, "சரிங்க, சொல்லுங்க."),
    Case(WHEN_TA, "ஆமாங்க, முடிஞ்சிடும்.", {"when": SOME}, known=KNOWN),
    Case(WHEN_TA, "இன்னைக்கு முடியாது, நாளைக்கு தான்.", {"when": "tomorrow"}, known=KNOWN),
    Case(WHEN_TA, "நாளைக்குள்ள முடியாது, மூணு நாள் ஆகும்.", {"when": "day"}, known=KNOWN),
    Case(WHEN_TA, "நாளைக்கு காலையில வந்துடுவோம். Pipe மாத்தணும்னா 400 தனி.", {"when": "tomorrow", "other": ANY},
         {"pipe maybe": 400}, known=KNOWN),
    Case(GAS_TA, "Gas-க்கு 2500 தனியா ஆகும்.", {"gas_refill": 2500}, known=KNOWN),
    Case(GAS_TA, "இதுலயே வந்துடும், தனியா ஒண்ணும் இல்ல.", {"gas_refill": 0}, known=KNOWN),
    Case(GAS_TA, "பாத்துட்டு தான் சொல்ல முடியும்.", {"gas_refill": "refused"}, known=KNOWN),
    Case(GST_TA, "18% GST தனியா வரும்.", {"gst": "18%"}, known=KNOWN),
    Case(OTHER_TA, "வேற ஒண்ணும் இல்லங்க, அவ்ளோ தான்.", {"other": 0}, known=KNOWN),
    Case(OTHER_TA, "Visiting charge 300 தனி.", {"other": ANY}, {"visit": 300}, known=KNOWN),
]  # fmt: skip
for case in IN_TAMIL:
    case.language = "ta-IN"
LOOKED_AT = {"price": 500}
FAN = [
    Case(OTHER.ask, "नहीं, जो इलेक्ट्रिशियन का विजिटिंग चार्ज है वो 500 है और उसके ऊपर अगर कंडेंसर का चार्ज होगा तो वो 240 होगा और "
         "कॉइल बदलना होगा तो वो 2400 होगा।", {"condenser": 240, "coil": 2400, "other": ANY}, known=LOOKED_AT),
    Case(LOOK_FIRST, "मैं अपना इलेक्ट्रीशियन भेजता हूँ, वो चेक करके बता देगा, और उसको आने का ₹500 लगेगा।", {"price": 500}),
    Case(LOOK_FIRST, "आने का 200 लगेगा, और बेयरिंग गई होगी तो 350।", {"price": 200}, {"bearing maybe": 350}),
    Case(LOOK_FIRST, "देखने के 100, बाकी जो पार्ट लगेगा उसका अलग।", {"price": 100, "condenser": ANY, "coil": ANY},
         {"part maybe": ANY}),
    Case(LOOK_FIRST, "चेक करने का कुछ नहीं लगेगा जी।", {"price": 0}),
    Case(LOOK_FIRST, "पंखे में क्या प्रॉब्लम है जी? कॉइल में है कि कंडेंसर में?"),
    Case(LOOK_FIRST, "पहले ये बताइए, घर कहाँ है आपका?", asks=True),
    Case(CONDENSER, "कंडेंसर ढाई सौ का आता है।", {"condenser": 250}, known=LOOKED_AT),
    Case(CONDENSER, "240, और कॉइल गई तो 2400।", {"condenser": 240, "coil": 2400}, known=LOOKED_AT),
    Case(COIL, "वो तो खोल कर ही बता पाएँगे।", {"coil": "refused"}, known=LOOKED_AT),
    Case(WHEN, "इलेक्ट्रिशियन तो अभी लंच खाने गए हैं, तो आएगा वो 3-4 घंटे में।", {"when": "hour"}, known=LOOKED_AT),
    Case(WHEN, "देखिए, पंखे का तो ₹500 लगेगा।", {"when": ANY}, known=LOOKED_AT),
]  # fmt: skip
for case in PHONE:
    case.job = "phone"
for case in FAN:
    case.job = "fan"
JOBS = {
    "ac": ("1.5 टन AC की सर्विस करवानी है।", ["1.5 ton split AC", "at home"], [
        Question("price", "Price", PRICE, "price"), Question("when", "When", WHEN, "when"), OTHER,
        Question("gas_refill", "Gas refill", GAS, "extra", "B", "गैस रिफिल"),
        Question("gst", "GST", GST, "extra", "B", "GST"),
    ]),
    "phone": ("Redmi Note 13 की स्क्रीन बदलवानी है।", ["Redmi Note 13", "screen is cracked"], [
        Question("price", "Price", SCREEN, "price"), Question("when", "How long", HOW_LONG, "when"), OTHER,
        Question("fitting", "Fitting", FITTING, "extra", "B", "फिटिंग"),
    ]),
    "fan": ("पंखा नहीं चल रहा, ठीक करवाना है।",
            ["my fan isn't working", "nobody has checked what's wrong yet, maybe the condenser or coil"], [
        Question("price", "To check it", LOOK_FIRST, "price"), Question("when", "When", WHEN, "when"), OTHER,
        Question("condenser", "Condenser", CONDENSER, "maybe", spoken="कंडेंसर"),
        Question("coil", "Coil", COIL, "maybe", spoken="कॉइल"),
    ]),
}  # fmt: skip


def board_for(case: Case) -> Board:
    board = Board(*JOBS[case.job], ["A", "B"])
    board.shops["A"].language = case.language
    for name, amount in case.known.items():
        said, value = (f"{amount} रुपये लगेंगे।", f"₹{amount}") if amount else ("उसका अलग से लगेगा।", "extra charge")
        board.hear("A", said)
        board.record("A", name, value, said, amount)
    return board


class Reading(Call):
    """A call with no line: only the part that reads a reply and writes to the board."""

    def __init__(self, board: Board):
        self.board, self.shop = board, "A"
        self.language, self._translations, self.english = board.shops["A"].language, {}, {}
        self._on_change = lambda: None


async def problems(case: Case) -> list[str]:
    board, wrong = board_for(case), []
    column, before = board.shops["A"], set(board.questions)
    call = Reading(board)
    asked, reply = await call._english(case.asked), await call._english(case.reply)
    board.hear("A", reply, case.reply if reply != case.reply else "")
    try:
        found = await call._ask_reader(reply, asked)
    except SarvamError:
        return ["no usable answer"]
    call._apply(found, asked)
    if found["shop_asks"] and not await call._known(found["shop_asks"]):
        call._try(board.ask_customer, found["shop_asks"], found["asks_quote"])
    counted = [a.amount for name, a in column.answers.items() if board.questions[name].kind == "extra" and a.amount]
    if len(counted) > len(set(counted)):
        wrong.append(f"counted a charge twice: {counted}")
    for name in before:
        want = case.settles.get(name, case.known.get(name, "nothing"))
        got = column.answers.get(name)
        if want is ANY:
            continue
        if want == "nothing" or got is None:
            right = want == "nothing" and got is None
        elif want == SOME:
            right = True
        elif want == "refused":
            right = got.refused
        elif want == "18%":
            right = got.percent == 18
        elif isinstance(want, str):
            right = want in got.value.lower()
        else:
            right = got.amount == want and not got.refused
        if not right:
            wrong.append(f"{name} should be {want}, got {got and (got.value, got.amount, got.refused)}")
    raised = {f"{q.label} ({q.kind})": column.answers.get(q.id) for q in board.questions.values() if q.id not in before}
    for word, amount in case.raises.items():
        label = next((label for label in raised if all(part in label.lower() for part in word.split())), None)
        if amount is ANY:
            raised.pop(label, None)
        elif label is None:
            other = column.answers.get("other")  # it still counts there, and every shop is asked about other charges
            if case.asked not in (OTHER.ask, OTHER_TA) or not amount or not other or other.amount != amount:
                wrong.append(f"missed the {word} charge")
        elif (answer := raised.pop(label)) is None or answer.amount != amount:
            wrong.append(f"{label} should be {amount}, got {answer and answer.amount}")
    wrong += [f"made up a question: {label}" for label in raised]
    if bool(column.asks) != case.asks:
        wrong.append(f"would ask the customer {column.asks!r}")
    if again := {q.id for q in board.pending("A") if q.id in column.unclear and case.settles.get(q.id) is not ANY}:
        wrong.append(f"would say it couldn't make out {sorted(again)}")
    return [f"{line}, from {reply!r}" for line in wrong] if reply != case.reply else wrong


async def main(cases: list[Case], rounds: int) -> None:
    load_dotenv()
    logger.remove()

    async def check(number: int, case: Case) -> list[str]:
        await asyncio.sleep(number * 1.1)  # keeps within 60 requests a minute
        return await problems(case)

    runs = [case for _ in range(rounds) for case in cases]
    results = await asyncio.gather(*(check(n, case) for n, case in enumerate(runs)))
    for n, case in enumerate(cases):
        if any(tries := results[n :: len(cases)]):
            print(f"WRONG {sum(map(bool, tries))} of {rounds}  {case.reply}")
            print("".join(f"       {line}\n" for line in sorted({w for t in tries for w in t})), end="")
    print(f"\n{sum(not wrong for wrong in results)} of {len(runs)} replies read correctly")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    rounds, *tamil = sys.argv[1:] or ["3"]
    asyncio.run(main(IN_TAMIL if tamil else CASES + PHONE + FAN, int(rounds)))
