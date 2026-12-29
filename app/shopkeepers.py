"""The AI shopkeepers, in a process of their own.

Python runs one process on one processor core. Three calls and their three AI shopkeepers were too much for the live
server's: the shopkeepers fell 20 seconds behind and never got a word in. Here they have a second core.

The web server writes one job per line to this process's input. When that closes, this process ends.
"""

import asyncio
import gc
import json
import os
import sys

from dotenv import load_dotenv
from loguru import logger


class Shopkeepers:
    """The web server's side: starts the process, and starts it again if it has died."""

    def __init__(self, command: list[str] | None = None):
        self._command = command or [sys.executable, "-m", "app.shopkeepers"]
        self._process: asyncio.subprocess.Process | None = None

    async def open(self) -> None:
        """Ahead of the first call, because loading everything takes some seconds."""
        self._process = await asyncio.create_subprocess_exec(*self._command, stdin=asyncio.subprocess.PIPE)

    async def answer(self, room: str, facts: str, voice: str, language: str) -> None:
        """Have an AI shopkeeper pick up in this room."""
        if self._process is None or self._process.returncode is not None:
            await self.open()
        job = {"room": room, "facts": facts, "voice": voice, "language": language}
        self._process.stdin.write(json.dumps(job).encode() + b"\n")
        await self._process.stdin.drain()

    async def close(self) -> None:
        if self._process is None or self._process.returncode is not None:
            return
        self._process.stdin.close()
        try:
            await asyncio.wait_for(self._process.wait(), 3)
        except TimeoutError:
            self._process.kill()
            await self._process.wait()


async def _play(job: dict) -> None:
    from pipecat.workers.runner import WorkerRunner

    from app.call import PracticeShop

    runner = WorkerRunner(handle_sigint=False)
    await PracticeShop(**job).start(runner)
    await runner.run()
    del runner  # it never forgets a finished call, models and all
    gc.collect()


async def main() -> None:
    import app.call  # noqa: F401  so that the first shopkeeper doesn't have to wait for it

    playing: set[asyncio.Task] = set()

    def done(job: asyncio.Task) -> None:
        playing.discard(job)
        if not job.cancelled() and job.exception():
            logger.opt(exception=job.exception()).error("an AI shopkeeper failed")

    while line := await asyncio.to_thread(sys.stdin.buffer.readline):
        job = asyncio.create_task(_play(json.loads(line)))
        playing.add(job)
        job.add_done_callback(done)


if __name__ == "__main__":
    from uvicorn.loops.auto import auto_loop_factory

    load_dotenv()
    logger.remove()  # as in server.py
    logger.add(sys.stderr, level=os.getenv("LOG_LEVEL", "WARNING"), diagnose=False)
    try:
        asyncio.run(main(), loop_factory=auto_loop_factory())
    except KeyboardInterrupt:
        pass
