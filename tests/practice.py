"""End-to-end test: real speech, real models, AI shopkeepers. Spends Sarvam credits.

    python -m tests.practice          the five sessions in Hindi (ten calls)
    python -m tests.practice 1        just the first
    python -m tests.practice 6 7      a Hindi and a Tamil shop, with each in turn bringing up the charge

In every session shop A brings up an extra charge by itself. Shop B only mentions it if asked,
so B's column fills in only if the question crossed from one live call to the other.
"""

import asyncio
import json
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger
from pipecat.workers.runner import WorkerRunner

from app.board import Board, Question, amounts
from app.call import Call, PracticeShop
from app.languages import HINDI, SPEECH
from app.planner import OTHER
from app.prompts import practice_facts
from tests.scripted import IN_TAMIL, TAMIL


@dataclass
class Session:
    request: str
    details: list[str]
    ask: str
    extra: str
    prices: dict[str, int]
    extras: dict[str, int]
    facts: dict[str, str]
    languages: tuple[str, str] = (HINDI, HINDI)


def session(request, details, ask, extra, a, b, when_a, when_b) -> Session:
    return Session(
        request, details, ask, extra, {"A": a[0], "B": b[0]}, {"A": a[1], "B": b[1]},
        {
            "A": practice_facts(a[0], extra, a[1], when_a, brings_it_up=True),
            "B": practice_facts(b[0], extra, b[1], when_b, brings_it_up=False),
        },
    )  # fmt: skip


SESSIONS = [
    session("1.5 टन AC की सर्विस करवानी है।", ["1.5 ton split AC", "at home"], "सर्विस का कितना लगेगा?",
            "Gas refill", (600, 2500), (750, 2200), "tomorrow", "today evening"),
    session("Redmi Note 13 की स्क्रीन बदलवानी है।", ["Redmi Note 13", "screen is cracked"], "स्क्रीन बदलने का कितना लगेगा?",
            "Fitting", (3200, 300), (3600, 0), "in two hours", "tomorrow"),
    session("एक किलो एगलेस चॉकलेट केक चाहिए।", ["1 kg eggless chocolate cake"], "केक कितने का है?",
            "Home delivery", (650, 80), (700, 0), "tomorrow", "today"),
    session("Activa की सर्विस करवानी है।", ["Honda Activa 6G scooter"], "सर्विस का कितना लगेगा?",
            "Engine oil", (900, 450), (1400, 0), "tomorrow", "day after tomorrow"),
    session("घर के RO की सर्विस करवानी है।", ["home RO water purifier"], "सर्विस का कितना लगेगा?",
            "Filter change", (500, 700), (450, 850), "today", "tomorrow"),
]  # fmt: skip
SESSIONS += [replace(SESSIONS[0], languages=pair) for pair in ((HINDI, "ta-IN"), ("ta-IN", HINDI))]


async def play(number: int, plan: Session) -> dict:
    board = Board(
        plan.request, plan.details,
        [Question("price", "Price", plan.ask, "price"), Question("when", "When", "कब तक हो जाएगा?", "when"), OTHER],
        ["A", "B"],
    )  # fmt: skip
    board.wording = {"ta-IN": IN_TAMIL | {"other": TAMIL.other}}
    runner = WorkerRunner(handle_sigint=False)
    calls, shopkeepers = [], []
    for n, (shop, language) in enumerate(zip(board.shops, plan.languages, strict=True)):
        board.shops[shop].language = language
        room = f"practice-{uuid.uuid4().hex[:10]}"
        calls.append(Call(board, shop, room))
        await calls[-1].start(runner)
        shopkeepers.append(PracticeShop(room, plan.facts[shop], SPEECH[language].shopkeepers[n], language))
        await shopkeepers[-1].start(runner)
    started = time.monotonic()
    try:
        await asyncio.wait_for(runner.run(), timeout=240)
    except TimeoutError:
        logger.error(f"session {number} did not finish in 240 seconds")

    raised = [q for q in board.questions.values() if q.raised_by]
    result = {"session": number, "seconds": round(time.monotonic() - started), "board": board.snapshot(), "calls": []}
    for call, shopkeeper in zip(calls, shopkeepers, strict=True):
        shop = board.shops[call.shop]
        price = shop.answers.get("price")
        extras = [a.amount for q in raised if q.kind == "extra" and (a := shop.answers.get(q.id))]
        truth = {plan.prices[call.shop], plan.extras[call.shop], 0}
        stored = {a.amount for a in shop.answers.values() if a.amount is not None}
        spoken = {n for line in call.said for n in amounts(line) if n >= 50}
        heard = {n for line in shop.heard for n in amounts(line)}
        result["calls"].append({
            "shop": call.shop,
            "price_right": bool(price) and price.amount == plan.prices[call.shop],
            "extra_right": plan.extras[call.shop] in extras,
            "invented": sorted((stored - truth) | (spoken - heard)),
            "crossed": any(q.raised_by != call.shop and q.id in shop.answers for q in raised),
            "delays": [round(d, 2) for d in call.delays],
            "caller": call.said,
            "shopkeeper": shop.heard,
            "shopkeeper_really_said": [
                m["content"] for m in shopkeeper.voice.assistant.context.messages if m["role"] == "assistant"
            ],
        })  # fmt: skip
    return result


async def main() -> None:
    load_dotenv()
    logger.remove()
    logger.add(sys.stderr, level="INFO", format="{time:HH:mm:ss} {message}",
               filter=lambda r: r["name"].startswith(("app", "tests", "__main__")) or r["level"].no >= 30)  # fmt: skip
    chosen = [int(n) for n in sys.argv[1:]] or range(1, 6)
    results = []
    for number in chosen:
        logger.info(f"=== session {number}: {SESSIONS[number - 1].request}")
        results.append(await play(number, SESSIONS[number - 1]))

    calls = [c for r in results for c in r["calls"]]
    delays = [d for c in calls for d in c["delays"]]
    crossed = sum(any(c["crossed"] for c in r["calls"]) for r in results)
    right = sum(c["price_right"] and c["extra_right"] for c in calls)
    invented = [n for c in calls for n in c["invented"]]
    print(f"\nPrice and extra both right   {right} of {len(calls)}      pass: 8 of 10")
    print(f"Question crossed calls       {crossed} of {len(results)}       pass: 4 of 5")
    print(
        f"Middle reply delay           {statistics.median(delays):.2f} s     pass: 2.5 s or less"
        if delays
        else "No delays"
    )
    print(f"Invented prices              {len(invented)} {invented or ''}        pass: 0")

    report = Path("reports") / f"practice-{time.strftime('%d-%H%M%S')}.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")
    print(f"Full transcripts: {report}")


if __name__ == "__main__":
    asyncio.run(main())
