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
from app.prompts import CLOSING

FAKE_KEYS = {
    "SARVAM_API_KEY": "test",
    "LIVEKIT_URL": "ws://localhost:7880",
    "LIVEKIT_API_KEY": "test",
    "LIVEKIT_API_SECRET": "s" * 32,
    "REQUESTS_PER_DAY": "1000",  # nothing here spends credits
}

PLAN = {
    "problem": None,
    "request": "1.5 टन AC की सर्विस करवानी है।",
    "details": ["1.5 ton split AC", "at home"],
    "price_ask": "सर्विस का कितना लगेगा",
    "questions": [{"label": "When", "ask": "कब तक हो जाएगा?"}],
    "typical_price": 600,
    "typical_extra": "Gas refill",
    "typical_extra_price": 2500,
}


def answer(question_id, value, amount, quote, refused=False):
    return {"question_id": question_id, "value": value, "amount": amount, "quote": quote, "refused": refused}


def condition(label, ask, value, amount, quote):
    return {"label": label, "ask": ask, "costs_money": True, "value": value, "amount": amount, "quote": quote}


def found(answers=(), new_conditions=(), shop_asks=None):
    return {"answers": list(answers), "new_conditions": list(new_conditions), "shop_asks": shop_asks}


# (what our caller asks, what the shop replies, what the reader makes of it)
SCRIPTS = [
    [
        ("सर्विस का कितना लगेगा?", "600 लगेगा, गैस का अलग से।",
         found([answer("price", "₹600", 600, "600 लगेगा")],
               [condition("Gas refill", "गैस भरने का अलग से लगेगा क्या?", "Extra", None, "गैस का अलग से")])),
        ("गैस का कितना लगेगा?", "गैस का ढाई हज़ार।", found([answer("gas_refill", "₹2,500 extra", 2500, "गैस का ढाई हज़ार")])),
        ("कब तक हो जाएगा?", "कल सुबह आ जाएँगे।", found([answer("q1", "Tomorrow morning", None, "कल सुबह")])),
        ("GST अलग से है क्या?", "GST इसी में है।", found([answer("gst", "Included", 0, "GST इसी में है")])),
        ("और कोई चार्ज तो नहीं लगेगा?", "नहीं जी, बस इतना ही।", found([answer("other", "None", 0, "नहीं जी, बस इतना ही")])),
    ],
    [
        ("सर्विस का कितना लगेगा?", "AC किस कंपनी का है?", found(shop_asks="Which company made the AC?")),
        ("जी, बता दिया। कितना लगेगा?", "साढ़े सात सौ रुपये।", found([answer("price", "₹750", 750, "साढ़े सात सौ रुपये")])),
        ("गैस भरने का अलग से लगेगा क्या?", "नहीं, गैस उसी में शामिल है।",
         found([answer("gas_refill", "Included", 0, "गैस उसी में शामिल है")])),
        ("कब तक हो जाएगा?", "आज शाम को कर देंगे।", found([answer("q1", "This evening", None, "आज शाम को")])),
        ("GST अलग से है क्या?", "नहीं, GST नहीं लगता।", found([answer("gst", "None", 0, "GST नहीं लगता")])),
        ("और कोई चार्ज तो नहीं लगेगा?", "नहीं नहीं।", found([answer("other", "None", 0, "नहीं नहीं")])),
    ],
    [
        ("सर्विस का कितना लगेगा?", "540 प्लस 18% GST।",
         found([answer("price", "₹540", 540, "540 प्लस 18% GST")],
               [condition("GST", "GST अलग से है क्या?", "18% extra", None, "18% GST")])),
        ("गैस भरने का अलग से लगेगा क्या?", "वो तो देखकर ही बता पाएँगे।",
         found([answer("gas_refill", "Can't say without looking", None, "वो तो देखकर ही बता पाएँगे", True)])),
        ("कब तक हो जाएगा?", "दो दिन लगेंगे।", found([answer("q1", "In two days", None, "दो दिन लगेंगे")])),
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
            known = [a["question_id"] for a in findings["answers"]]
            await self._pause(lambda: all(q in self.board.questions for q in known))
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
