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
from app.prompts import CLOSING, charge_question, part_question

FAKE_KEYS = {
    "SARVAM_API_KEY": "test",
    "LIVEKIT_URL": "ws://localhost:7880",
    "LIVEKIT_API_KEY": "test",
    "LIVEKIT_API_SECRET": "s" * 32,
    "REQUESTS_PER_DAY": "1000",  # nothing here spends credits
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
}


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
        ("और कोई चार्ज तो नहीं लगेगा?", "नहीं जी, बस इतना ही।", found([answer("other", "None", 0, "नहीं जी, बस इतना ही")])),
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
        (part_question("पाइप"), "पाइप के 500।", found([answer("pipe", "₹500", 500, "पाइप के 500")])),
        ("और कोई चार्ज तो नहीं लगेगा?", "नहीं जी।", found([answer("other", "None", 0, "नहीं जी")])),
    ],
]  # fmt: skip


def beep() -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as clip:
        clip.setparams((1, 2, 16000, 0, "NONE", ""))
        clip.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(i / 6))) for i in range(12000)))
    return file.getvalue()


class ScriptedCall(Call):
    pause = 2.2  # seconds between lines

    async def start(self, runner) -> None:
        self._job(self._play(SCRIPTS[list(self.board.shops).index(self.shop)]))

    async def _play(self, script) -> None:
        await asyncio.sleep(self.pause / 2)
        self.started = time.time()
        for question, reply, findings in script:
            await self._pause(lambda: self.board.shops[self.shop].asks is None)
            known = {a["question_id"] for a in findings["answers"]}
            await self._pause(lambda: known <= self.board.questions.keys())
            if self._closing:
                return
            self.talk.append({"who": "caller", "text": question})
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
            self.talk.append({"who": "caller", "text": CLOSING})
            self._over()

    async def hang_up(self) -> None:
        self._over()


class NoPracticeShop:
    def __init__(self, *_):
        pass

    async def start(self, runner) -> None:
        pass


async def fixed_plan(text: str) -> dict:
    await asyncio.sleep(ScriptedCall.pause / 2)
    return PLAN


def install(set_attribute=setattr) -> None:
    """Swap the live calls for the written ones."""
    from app import planner, server

    set_attribute(server, "Call", ScriptedCall)
    set_attribute(server, "PracticeShop", NoPracticeShop)
    set_attribute(planner, "plan", fixed_plan)


if __name__ == "__main__":
    import uvicorn

    os.environ |= FAKE_KEYS
    install()
    uvicorn.run("app.server:app", port=8000)
