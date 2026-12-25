# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Dial Three phones three shops at once in Hindi and compares their answers in a live table. README.md covers what it does and its current test status.

## Commands

```
uv venv --python 3.12 && uv pip install -r requirements.txt    # first time; then copy .env.example to .env

.venv/Scripts/python -m uvicorn app.server:app      # the real app, needs all keys in .env
.venv/Scripts/python -m tests.scripted              # the real pages and board with written-out calls, no keys
.venv/Scripts/python -m tests.stand_in              # the real app and calls, with Sarvam and LiveKit faked, no keys
.venv/Scripts/python -m pytest                      # offline, no keys, two to three minutes
.venv/Scripts/python -m pytest tests/test_call.py::test_an_invented_price_is_refused_and_asked_again
.venv/Scripts/python -m tests.reading 2             # 60 typical replies through the real reader, twice over
.venv/Scripts/python -m tests.practice 1            # one live session (two calls); no number runs all five
.venv/Scripts/python -m tests.record                # saves one live session for /#recording; the app must be running
uvx ruff check && uvx ruff format
```

`tests.reading`, `tests.practice` and `tests.record` use the real models and spend Sarvam credits, so don't run them unless asked. `tests.practice` prints four scores with their pass marks. On Windows, run Python with `-X utf8` when printing Hindi.

## How a request flows

`planner.plan` turns the typed text into questions, and `make_board` puts them on one `Board`. A `Session` in `server.py` owns that board and three `Seat`s, each with a private link. Nothing dials out: a `Call` starts when someone opens the link and answers, or when an AI `PracticeShop` takes the seat. All calls are Pipecat workers on one shared `WorkerRunner` in the web server's process, each in its own LiveKit room. State lives in memory only, so this can't run as several processes or on serverless hosting.

## Two models per reply

Sarvam's conversational model is less reliable at calling tools in Hindi, so it isn't given any.

- **Talker**: answers at once and never touches the board. `LivePrompt` rewrites its system message from the board before every reply. This is the only way a question raised in one call reaches the others.
- **Reader**: `Call._read` sends each shop reply to a second model that returns strict JSON, and `Call._apply` offers it to the board.

They run in parallel, so the talker is always one reply behind the board. Code that looks redundant in `Call` covers the gaps this leaves:

- `_carry_on` speaks up when our last line asked nothing but a question is now open. It says `prompts.next_question` itself, because a talker that thinks it is done only repeats "ठीक है जी।". It detects this by looking for `?`, so every question the AI asks must end with one.
- `_unread` holds replies the reader failed on and reads them with the next one.
- `Shop.unclear` makes the talker ask again when the board rejected an answer.
- `_watch` notices a quiet line, and `Ear.our_turn` says who owes the next words. If we do, a request has failed or is hanging: it is dropped, tried once more, then the call ends. If the shop does, it is asked to hold, asked if it's there, or thanked and left.

## What the real models get wrong

All of this was seen in live tests, and `_apply` and the prompts are written around it. After changing a prompt, run `tests.reading`: a change that fixes one reply often breaks another.

- Describe JSON fields in the prompt in exactly the schema's order. In any other order the model can fill its answer with blank lines until it runs out.
- `status` words describe the reply, and `not_mentioned` is one of them. If the word the model wants isn't on offer, it picks a wrong one.
- It writes `amount: 0` for "extra, but no figure", so only `no_extra_cost` means free.
- It files the same words twice, or under the wrong question. So one figure settles one question, open ones first, and words that raise a charge settle nothing else.
- It reads "nothing else" as making a known charge free, which once made the wrong shop cheapest. A charge is free only if our question or their words name it.
- `OTHER` is listed for the reader only when we've just asked it. Otherwise new charges get filed there and the other shops never hear of them.
- Saaras writes "सवा दो सौ" (225) as "सवा 200". `mend_numbers` repairs that before either model reads it.
- A misheard figure can't be caught in code, so the talker says each price back for the shop to correct.

## The board decides, not the models

`board.py` has no AI, audio or network, and should stay that way.

- `record` raises `Rejected` unless the quote matches something that shop said and the amount was spoken in that same turn. Never loosen this to make a test or demo pass.
- `pending` lists the price first, then whatever a shop brought up, then the rest, and the talker asks in that order. That is why a new charge is the next thing the other shops are asked.
- `Question.kind` sets the arithmetic: `price` is the base, `extra` adds rupees or a percentage of the whole bill, `info` never changes the total.
- An extra with no known cost keeps its question open and stops the shop being ranked cheapest. "Won't say" is a normal, final answer.
- `OTHER` ("any other charge?") is an `extra` too, so no shop is called cheapest before answering it.
- Code ends a call when `pending(shop)` is empty, or after `MAX_STALLED` replies in a row that settle nothing.
- `Call.clips` is indexed by the board's turn numbers, so both must grow together.

## Promises to keep

- Shopkeepers must never learn that other shops are being called. This covers prompts, `shop.html` and anything the `/api/shops/{link}` routes return.
- The caller says it is an AI and that the call is recorded in its first line, which is fixed text in `prompts.opening`. `speaks_first=True` ignores the shop until that line ends, because people say hello as they pick up. Don't set it for `PracticeShop`, which never speaks first and would hear nothing.
- It never bargains, books or agrees.
- AI shopkeepers are always labelled in the interface.
- Recordings and transcripts are never written to disk or logged by the server. Conversations are logged at INFO, and the server logs from WARNING up.

## Tests

`tests/stand_in.py` plays Sarvam and LiveKit, and everything on our side is real, so it finds turn-taking and timing bugs. Each line of speech is a steady sound level that stands for its words. `faults` makes a service fail or hang. It says nothing about real Hindi, hearing or speed. `test_whole_calls.py` uses it and takes most of the test time.

`tests/scripted.py` replaces `server.Call`, `server.PracticeShop` and `planner.plan`, and `ScriptedCall` overrides the parts of `Call` that need a connection. Keep it in step when renaming any of them. `test_server.py` and the no-keys demo both depend on it.

## Pages

Plain HTML with inline CSS and JavaScript, no build step. Every server event carries the whole state, and `put()` in `index.html` redraws only the parts whose data changed, so rows keep their animation and inputs keep their focus. Set text through `textContent`: shop speech and model output are untrusted.

A row is yellow while a charge one shop raised is still open in another call, and the red cord runs from that shop to each one still to be asked (`stillToAsk`). The headline follows the same rule. The example on the start page goes through the same `draw()` with made-up states and no `url`, which is why its answers have no play button.

The `web` folder must also work as plain files with no server: `/#recording` plays `web/recording/`, which mirrors the clip URLs of the real API. That folder is ignored by git. Only ever record AI shopkeepers, and never publish a recording made with `tests.stand_in`.

## Outside services

- Pipecat is pinned to 1.19.0 and its API changes quickly. Check names in `.venv/Lib/site-packages/pipecat`, not from memory.
- At the pay-as-you-go tier Sarvam lists 60 requests a minute for its two 105B models, and 50 for `gemma4`. The docs don't say whether the two share it, so `MAX_LIVE_CALLS` assumes they do.
- Hosts put the visitor's address in `X-Real-IP` (Railway) or `X-Forwarded-For`. If neither arrives, every visitor counts as one and shares a quarter of `REQUESTS_PER_DAY`.
- Cloudflare quick tunnels don't carry server-sent events. Open the customer page on localhost and set `PUBLIC_URL` to the tunnel for phones.
- Optional settings: `PUBLIC_URL`, `LOG_LEVEL`, `REQUESTS_PER_DAY`.
