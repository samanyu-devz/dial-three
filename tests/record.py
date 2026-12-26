"""Saves one session with AI shopkeepers, so the page can still show a real run when live calls aren't possible.

    python -m tests.record "1.5 ton split AC service at home, today or tomorrow"

The app must be running on localhost:8000 with real keys, because this makes three calls and spends credits.
It writes web/recording/, which the page plays at /#recording. The web folder also
works by itself on any static host. Never record people this way: unlike everything else, this copy isn't deleted.
"""

import json
import shutil
import sys
import time
from datetime import date
from pathlib import Path

import httpx

SITE = "http://localhost:8000"
FOLDER = Path(__file__).parent.parent / "web" / "recording"


def follow(http: httpx.Client, url: str) -> list[tuple[int, dict]]:
    """Every state the page was sent, with its time in milliseconds, until the calls are over."""
    states, began = [], time.time()
    with http.stream("GET", f"{url}/events") as events:
        for line in events.iter_lines():
            if not line.startswith("data: "):
                continue
            state = json.loads(line.removeprefix("data: "))
            over = not any(shop["live"] for shop in state["shops"])
            if over and states and state == states[-1][1]:  # the server repeats itself when nothing changes
                break
            states.append((round(1000 * (time.time() - began)), state))
    return states


def main(text: str) -> None:
    with httpx.Client(base_url=SITE, timeout=60) as http:
        made = http.post("/api/requests", json={
            "text": text, "shops": ["Shop 1", "Shop 2", "Shop 3"], "languages": ["hi-IN", "ta-IN", "hi-IN"]
        })  # fmt: skip
        request = made.raise_for_status().json()["id"]
        print(f"Watch it at {SITE}/#{request}", flush=True)
        url = f"/api/requests/{request}"
        for n in range(3):
            http.post(f"{url}/shops/{n}/practice").raise_for_status()
        states = follow(http, url)
        last = states[-1][1]
        if any(shop["state"] != "done" for shop in last["shops"]):
            sys.exit("A call failed, so nothing was saved. Try again.")
        if any(shop["asks"] for _, state in states for shop in state["shops"]):
            sys.exit("A shopkeeper waited for an answer from the customer, so nothing was saved. Try again.")

        shutil.rmtree(FOLDER, ignore_errors=True)
        for n in range(3):
            cells = [cell for _, state in states for cell in state["shops"][n]["cells"].values()]
            for turn in {cell["turn"] for cell in cells if "turn" in cell}:
                file = FOLDER / f"shops/{n}/clips/{turn}.wav"
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(http.get(f"{url}/shops/{n}/clips/{turn}.wav").raise_for_status().content)
    recording = {"made": date.today().isoformat(), "states": states}
    (FOLDER / "events.json").write_text(json.dumps(recording, ensure_ascii=False), encoding="utf8")

    print(f"Saved {states[-1][0] / 1000:.0f} seconds to {FOLDER}. Listen to it before you publish it.")
    for shop in last["shops"]:
        print(f"  {shop['name']}: {shop['total']}, {'complete' if shop['complete'] else 'not complete'}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "1.5 ton split AC service at home, today or tomorrow")
