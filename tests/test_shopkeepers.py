"""The AI shopkeepers' own process: that jobs reach it, and that it comes back if it dies."""

import asyncio
import sys

from app.shopkeepers import Shopkeepers

# Stands in for the real process: writes each job it reads to a file, and stops when told to.
NOTE_DOWN = """
import sys
for line in sys.stdin:
    with open(sys.argv[1], "a", encoding="utf8") as file:
        file.write(line)
    if "DIE" in line:
        sys.exit(1)
"""


def test_a_job_reaches_the_shopkeepers_even_after_their_process_died(tmp_path):
    notes = tmp_path / "jobs"

    async def noted(words: str) -> None:
        async with asyncio.timeout(20):
            while not notes.exists() or words not in notes.read_text(encoding="utf8"):
                await asyncio.sleep(0.02)

    async def run():
        shopkeepers = Shopkeepers([sys.executable, "-c", NOTE_DOWN, str(notes)])
        await shopkeepers.open()
        await shopkeepers.answer("room-1", "DIE", "voice", "hi-IN")
        await noted("room-1")
        await shopkeepers._process.wait()
        await shopkeepers.answer("room-2", "Price: 600 rupees", "voice", "ta-IN")
        await noted("room-2")
        process = shopkeepers._process
        await shopkeepers.close()
        assert process.returncode == 0, "it leaves by itself once we close the line"

    asyncio.run(run())
