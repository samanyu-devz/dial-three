"""The whole app with written-out calls: no keys, no audio, no AI. For checking the server and the screens.

    python -m tests.scripted        then open http://localhost:8000

Everything the shops say here is made up. The board, the rules and the pages are the real ones.
"""

import asyncio
import io
import math
import os
import struct
import time
import wave

from app.call import Call
from app.languages import HINDI, SPEECH
from app.prompts import charge_question, part_question
from app.sarvam import SarvamError

FAKE_KEYS = {
    "SARVAM_API_KEY": "test",
    "LIVEKIT_URL": "ws://localhost:7880",
    "LIVEKIT_API_KEY": "test",
    "LIVEKIT_API_SECRET": "s" * 32,
    "REQUESTS_PER_DAY": "1000",  # nothing here spends credits
    "REQUESTS_PER_VISITOR": "1000",
}

PLAN = {
    "request": "1.5 टन AC की सर्विस करवानी है।",
    "details": ["1.5 ton split AC at home, by tomorrow"],
    "price_ask": "सर्विस का कितना लगेगा",
    "parts": [],
    "when_ask": "कल तक हो जाएगा?",
    "questions": [],
    "typical_price": 600,
    "typical_extra": "Gas refill",
    "typical_extra_price": 2500,
    "look_first": False,
    "within": 1,
    "wording": {},
}
TAMIL = SPEECH["ta-IN"]
IN_TAMIL = {"request": "AC service பண்ணணும்.", "price": "Service எவ்வளவு ஆகும்?", "when": "நாளைக்குள்ள முடியுமா?", "also": ""}


def answer(question_id, value, amount, quote, status="other_answer"):
    status = "no_extra_cost" if amount == 0 else "costs_money" if amount else status
    return {"question_id": question_id, "quote": quote, "status": status, "value": value, "amount": amount}


def condition(label, spoken, value, amount, quote, kind=None):
    kind = kind or ("no_extra_cost" if amount == 0 else "costs_money")
    return {
        "quote": quote, "label": label, "spoken": spoken, "ask": "", "kind": kind, "value": value, "amount": amount
    }  # fmt: skip


def found(answers=(), new_conditions=(), shop_asks=None, asks_quote=""):
    """What the reader reports. Questions it leaves out were not mentioned."""
    return {
        "asks_quote": asks_quote,
        "shop_asks": shop_asks,
        "answers": list(answers),
        "new_conditions": list(new_conditions),
    }


# (what our caller asks, what the shop replies, what the reader makes of it)
SCRIPTS = [
    [
        ("सर्विस का कितना लगेगा?", "600 लगेगा, गैस का अलग से।",
         found([answer("price", "₹600", 600, "600 लगेगा")],
               [condition("Gas refill", "गैस रिफिल", "Extra", None, "गैस का अलग से")])),
        ("गैस रिफिल का कितना लगेगा?", "गैस का ढाई हज़ार।",
         found([answer("gas_refill", "₹2,500 extra", 2500, "गैस का ढाई हज़ार")])),
        ("कल तक हो जाएगा?", "कल सुबह आ जाएँगे। पाइप बदलना पड़ा तो 400 अलग।",
         found([answer("when", "Tomorrow morning", None, "कल सुबह")],
               [condition("Pipe", "पाइप", "₹400", 400, "पाइप बदलना पड़ा तो 400 अलग", "only_if_needed")])),
        (charge_question("GST"), "GST इसी में है।", found([answer("gst", "Included", 0, "GST इसी में है")])),
    ],
    [
        ("सर्विस का कितना लगेगा?", "AC किस कंपनी का है?",
         found(shop_asks="Which company made the AC?", asks_quote="AC किस कंपनी का है?")),
        ("जी, बता दिया। कितना लगेगा?", "साढ़े सात सौ रुपये।", found([answer("price", "₹750", 750, "साढ़े सात सौ रुपये")])),
        (charge_question("गैस रिफिल"), "नहीं, गैस उसी में शामिल है।",
         found([answer("gas_refill", "Included", 0, "गैस उसी में शामिल है")])),
        ("कल तक हो जाएगा?", "आज शाम को कर देंगे।", found([answer("when", "This evening", None, "आज शाम को")])),
        (charge_question("GST"), "नहीं, GST नहीं लगता।", found([answer("gst", "None", 0, "GST नहीं लगता")])),
        (part_question("पाइप"), "पाइप के साढ़े तीन सौ।", found([answer("pipe", "₹350", 350, "पाइप के साढ़े तीन सौ")])),
        ("और कोई चार्ज तो नहीं लगेगा?", "नहीं नहीं।", found([answer("other", "None", 0, "नहीं नहीं")])),
    ],
    [
        ("सर्विस का कितना लगेगा?", "540 प्लस 18% GST।",
         found([answer("price", "₹540", 540, "540 प्लस 18% GST")],
               [condition("GST", "GST", "18% extra", None, "18% GST")])),
        (charge_question("गैस रिफिल"), "वो तो देखकर ही बता पाएँगे।",
         found([answer("gas_refill", "Can't say without looking", None, "वो तो देखकर ही बता पाएँगे", "refused")])),
        ("कल तक हो जाएगा?", "दो दिन लगेंगे।", found([answer("when", "In two days", None, "दो दिन लगेंगे")])),
        (SPEECH[HINDI].sooner, "चलिए, कल शाम तक कर दूँगा।",
         found([answer("when", "Tomorrow evening", None, "कल शाम तक कर दूँगा")])),
        (part_question("पाइप"), "पाइप के 500।", found([answer("pipe", "₹500", 500, "पाइप के 500")])),
    ],
]  # fmt: skip
# What a shop called in Tamil says: the same as the second shop above. It is read in English, so the quotes are English.
SCRIPT_IN_TAMIL = [
    (IN_TAMIL["price"], "AC எந்த company?",
     found(shop_asks="Which company made the AC?", asks_quote="Which company is the AC?")),
    ("சொல்லிட்டேன்ங்க. எவ்வளவு ஆகும்?", "750 ரூபாய் ஆகும்.", found([answer("price", "₹750", 750, "750 rupees")])),
    (TAMIL.charge.format("Gas refill"), "இல்ல, gas அதுலயே வந்துடும்.",
     found([answer("gas_refill", "Included", 0, "gas is included in that")])),
    (IN_TAMIL["when"], "இன்னைக்கு சாயங்காலமே பண்ணிடலாம்.",
     found([answer("when", "This evening", None, "this evening")])),
    (TAMIL.charge.format("GST"), "இல்ல, GST கிடையாது.", found([answer("gst", "None", 0, "there is no GST")])),
    (TAMIL.part.format("Pipe"), "Pipe-க்கு 350 ரூபாய்.", found([answer("pipe", "₹350", 350, "350 rupees for the pipe")])),
    (TAMIL.other, "இல்லங்க, அவ்வளவுதான்.", found([answer("other", "None", 0, "No, that's all")])),
]  # fmt: skip
IN_ENGLISH = {  # every line above, and every part of one that is quoted
    "सर्विस का कितना लगेगा?": "How much will the service cost?",
    "600 लगेगा, गैस का अलग से।": "It will be 600, gas is extra.",
    "600 लगेगा": "It will be 600",
    "गैस का अलग से": "gas is extra",
    "गैस रिफिल का कितना लगेगा?": "How much will the gas refill cost?",
    "गैस का ढाई हज़ार।": "2,500 for the gas.",
    "कल तक हो जाएगा?": "Will it be done by tomorrow?",
    "कल सुबह आ जाएँगे। पाइप बदलना पड़ा तो 400 अलग।": "We'll come tomorrow morning. "
    "If the pipe has to be changed, it's 400 extra.",
    "कल सुबह": "tomorrow morning",
    "पाइप बदलना पड़ा तो 400 अलग": "If the pipe has to be changed, it's 400 extra",
    charge_question("GST"): "Is GST included in this, or is it extra?",
    "GST इसी में है।": "GST is included.",
    "और कोई चार्ज तो नहीं लगेगा?": "There won't be any other charge, will there?",
    "नहीं जी, बस इतना ही।": "No, that's all.",
    "AC किस कंपनी का है?": "Which company made the AC?",
    "जी, बता दिया। कितना लगेगा?": "Yes, I've told you. How much will it cost?",
    "साढ़े सात सौ रुपये।": "750 rupees.",
    charge_question("गैस रिफिल"): "Is the gas refill included in this, or is it extra?",
    "नहीं, गैस उसी में शामिल है।": "No, gas is included in that.",
    "गैस उसी में शामिल है": "gas is included in that",
    "आज शाम को कर देंगे।": "We'll do it this evening.",
    "आज शाम को": "this evening",
    "नहीं, GST नहीं लगता।": "No, there is no GST.",
    "GST नहीं लगता": "there is no GST",
    part_question("पाइप"): "If the pipe is needed, how much will it cost?",
    "पाइप के साढ़े तीन सौ।": "350 for the pipe.",
    "नहीं नहीं।": "No, no.",
    "540 प्लस 18% GST।": "540 plus 18% GST.",
    "वो तो देखकर ही बता पाएँगे।": "We can only tell you once we've seen it.",
    "दो दिन लगेंगे।": "It will take two days.",
    SPEECH[HINDI].sooner: "How soon can it be done, sooner than this?",
    "चलिए, कल शाम तक कर दूँगा।": "All right, I will do it by tomorrow evening.",
    "कल शाम तक कर दूँगा": "I will do it by tomorrow evening",
    "पाइप के 500।": "500 for the pipe.",
    "नहीं जी।": "No.",
    SPEECH[HINDI].closing: "Thank you very much, I will tell them. Goodbye!",
    TAMIL.opening: "Hello, I am a customer's AI assistant speaking, this call is being recorded.",
    f"{IN_TAMIL['request']} {IN_TAMIL['price']}": "The AC needs a service. How much will the service cost?",
    IN_TAMIL["price"]: "How much will the service cost?",
    "AC எந்த company?": "Which company is the AC?",
    "சொல்லிட்டேன்ங்க. எவ்வளவு ஆகும்?": "I have told you. How much will it cost?",
    "750 ரூபாய் ஆகும்.": "It will be 750 rupees.",
    TAMIL.charge.format("Gas refill"): "Will the gas refill be included in this, or will it be separate?",
    "இல்ல, gas அதுலயே வந்துடும்.": "No, gas is included in that.",
    IN_TAMIL["when"]: "Can it be done by tomorrow?",
    "இன்னைக்கு சாயங்காலமே பண்ணிடலாம்.": "We can do it this evening itself.",
    TAMIL.charge.format("GST"): "Will GST be included in this, or will it be separate?",
    "இல்ல, GST கிடையாது.": "No, there is no GST.",
    TAMIL.part.format("Pipe"): "If the pipe is needed, how much will it cost?",
    "Pipe-க்கு 350 ரூபாய்.": "350 rupees for the pipe.",
    TAMIL.other: "Is there any other charge apart from this?",
    "இல்லங்க, அவ்வளவுதான்.": "No, that's all.",
    TAMIL.closing: "Thank you very much, I will tell them. Goodbye!",
}


async def translated(lines: list[str], language: str) -> list[str]:
    english = [IN_ENGLISH.get(line) or IN_ENGLISH.get(f"{line}।", "").rstrip(".") for line in lines]
    if not all(english):
        raise SarvamError(f"{lines[english.index('')]!r} is not written out in English")
    return english


def beep() -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as clip:
        clip.setparams((1, 2, 16000, 0, "NONE", ""))
        clip.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(i / 6))) for i in range(12000)))
    return file.getvalue()


class ScriptedCall(Call):
    pause = 2.2  # seconds between lines

    async def start(self, runner) -> None:
        scripts = SCRIPTS if self.language == HINDI else [SCRIPT_IN_TAMIL] * 3
        self._job(self._play(scripts[list(self.board.shops).index(self.shop)]))

    async def _play(self, script) -> None:
        await asyncio.sleep(self.pause / 2)
        self.started = time.time()
        for question, reply, findings in script:
            await self._pause(lambda: self.board.shops[self.shop].asks is None)
            known = {a["question_id"] for a in findings["answers"]}
            await self._pause(lambda: known <= self.board.questions.keys())
            if self._closing:
                return
            self._we_said(question)
            self._on_change()
            await asyncio.sleep(self.pause)
            self._findings = findings
            await self._read(reply, beep())

    async def _pause(self, ready) -> None:
        await asyncio.sleep(self.pause)
        while not ready() and not self._closing:
            await asyncio.sleep(0.05)

    async def _ask_reader(self, reply, asked) -> dict:
        return self._findings

    async def _known(self, question) -> bool:
        return False

    async def _nudge(self, note) -> None:
        pass

    async def _close(self) -> None:
        if not self._closing:
            self._we_said(self.speech.closing)
            self._over()

    async def hang_up(self) -> None:
        self._over()


class NoShopkeepers:
    async def open(self) -> None:
        pass

    async def answer(self, room: str, facts: str, voice: str, language: str) -> None:
        pass

    async def close(self) -> None:
        pass


async def fixed_plan(text: str, languages: list[str]) -> dict:
    await asyncio.sleep(ScriptedCall.pause / 2)
    return PLAN | {"wording": {language: IN_TAMIL for language in languages if language != HINDI}}


def install(set_attribute=setattr) -> None:
    """Swap the live calls for the written ones."""
    from app import call, planner, server

    set_attribute(call, "translate", translated)
    set_attribute(server, "Call", ScriptedCall)
    set_attribute(server, "shopkeepers", NoShopkeepers())
    set_attribute(planner, "plan", fixed_plan)


if __name__ == "__main__":
    import uvicorn

    os.environ |= FAKE_KEYS
    install()
    uvicorn.run("app.server:app", port=8000)
