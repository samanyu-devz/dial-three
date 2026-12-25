# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Dial Three phones three shops at once in Hindi and compares their answers in a live table. README.md covers what it does and its current test status.

## Commands

```
uv venv --python 3.12 && uv pip install -r requirements.txt    # first time; then copy .env.example to .env

.venv/Scripts/python -m uvicorn app.server:app      # the real app, needs all keys in .env
.venv/Scripts/python -m tests.scripted              # the real pages and board with written-out calls, no keys
.venv/Scripts/python -m pytest                      # offline, no keys
.venv/Scripts/python -m pytest tests/test_call.py::test_an_invented_price_is_refused_and_asked_again
.venv/Scripts/python -m tests.practice 1            # one live session (two calls); no number runs all five
uvx ruff check && uvx ruff format
```

`tests.practice` makes real calls and spends Sarvam credits, so don't run it unless asked. It prints four scores with their pass marks. On Windows, run Python with `-X utf8` when printing Hindi.

## How a request flows

`planner.plan` turns the typed text into questions, and `make_board` puts them on one `Board`. A `Session` in `server.py` owns that board and three `Seat`s, each with a private link. Nothing dials out: a `Call` starts when someone opens the link and answers, or when an AI `PracticeShop` takes the seat. All calls are Pipecat workers on one shared `WorkerRunner` in the web server's process, each in its own LiveKit room. State lives in memory only, so this can't run as several processes or on serverless hosting.

## Two models per reply

Sarvam's conversational model is less reliable at calling tools in Hindi, so it isn't given any.

- **Talker**: answers at once and never touches the board. `LivePrompt` rewrites its system message from the board before every reply. This is the only way a question raised in one call reaches the others.
- **Reader**: `Call._read` sends each shop reply to a second model that returns strict JSON, and `Call._apply` offers it to the board.

They run in parallel, so the talker is always one reply behind the board. Code that looks redundant in `Call` covers the gaps this leaves:

- `_carry_on` speaks up when our last line asked nothing but a question is now open. It detects this by looking for `?`, so every question the AI asks must end with one.
- `_unread` holds replies the reader failed on and reads them with the next one.
- `Shop.unclear` makes the talker ask again when the board rejected an answer.

## The board decides, not the models

`board.py` has no AI, audio or network, and should stay that way.

- `record` raises `Rejected` unless the quote matches something that shop said and the amount was spoken in that same turn. Never loosen this to make a test or demo pass.
- `Question.kind` sets the arithmetic: `price` is the base, `extra` adds rupees or a percentage of the whole bill, `info` never changes the total.
- An extra with no known cost keeps its question open and stops the shop being ranked cheapest. "Won't say" is a normal, final answer.
- Code ends a call when `pending(shop)` is empty. A question nobody can settle keeps the shop on the line until `MAX_CALL_SECS`.
- `Call.clips` is indexed by the board's turn numbers, so both must grow together.

## Promises to keep

- Shopkeepers must never learn that other shops are being called. This covers prompts, `shop.html` and anything the `/api/shops/{link}` routes return.
- The caller says it is an AI and that the call is recorded in its first line, which is fixed text in `prompts.opening`. It never bargains, books or agrees.
- AI shopkeepers are always labelled in the interface.
- Recordings and transcripts are never written to disk or logged by the server. Conversations are logged at INFO, and the server logs from WARNING up.

## Tests

`tests/scripted.py` replaces `server.Call`, `server.PracticeShop` and `planner.plan`, and `ScriptedCall` overrides the parts of `Call` that need a connection. Keep it in step when renaming any of them. `test_server.py` and the no-keys demo both depend on it.

## Pages

Plain HTML with inline CSS and JavaScript, no build step. Every server event carries the whole state, and `put()` in `index.html` redraws only the parts whose data changed, so rows keep their animation and inputs keep their focus. Set text through `textContent`: shop speech and model output are untrusted.

## Outside services

- Pipecat is pinned to 1.19.0 and its API changes quickly. Check names in `.venv/Lib/site-packages/pipecat`, not from memory.
- Sarvam allows 60 requests a minute on its 105B models at the pay-as-you-go tier. `MAX_LIVE_CALLS` comes from that.
- Cloudflare quick tunnels don't carry server-sent events. Open the customer page on localhost and set `PUBLIC_URL` to the tunnel for phones.
- Optional settings: `PUBLIC_URL`, `LOG_LEVEL`, `REQUESTS_PER_DAY`.
