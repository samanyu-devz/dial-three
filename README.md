# Dial Three

One question. Three shops. One clear answer.

Many local shops in India don't publish prices, so finding one means phoning several and asking the same thing each time. Dial Three makes those calls for you: three at once, in Hindi, with every answer in one table.

The part that needs three calls at once: when one shop mentions a charge you didn't know about ("गैस का अलग से लगेगा"), it becomes a new row, and the shops still on the line are asked about it too. You compare full prices, not opening prices.

> Status, 25 December 2026: built and tested with written-out calls. Not yet tested with live speech.

## What you see

1. Type or say what you need. It becomes a few questions in Hindi.
2. Each shop answers through a link opened on a phone. AI shopkeepers can answer too, and are always labelled.
3. Answers appear as they are spoken. Tap one to hear the shop say it.
4. If a shop asks something you didn't mention, the question comes to your screen and your answer goes back into the call.
5. A shop is called cheapest only once its full price is known.

## Rules the caller follows

It says it is an AI and that the call is recorded in its first line. It never bargains, books or agrees to anything, and never mentions other shops.

Some rules don't depend on the AI behaving. An answer is stored only if the shop's own words contain it, and a price only if that figure was spoken. Otherwise the shop is asked to say it again.

## How it works

```
            phone or AI shopkeeper
                    |  LiveKit
   Saaras v4  ->  sarvam-105b-conversations  ->  Bulbul v4 Flash      one per shop
       |                    ^
       v                    |  rewritten before every reply
  sarvam-105b reader ->  shared board  ->  live table
```

Two models work on every reply. The talker answers straight away and never touches the table. The reader works out what the reply settled, and the board checks it against the transcript. The talker's instructions are rewritten from the board before each reply, which is how a question from one call reaches the others.

| File | Job |
|---|---|
| `app/board.py` | Questions, answers, evidence, totals. No AI, audio or network |
| `app/call.py` | One phone call: hearing, talking, reading replies, hanging up |
| `app/prompts.py` | Everything the AI is told, and its fixed lines |
| `app/planner.py` | Turns a request into questions |
| `app/server.py` | Web server and live updates |
| `web/` | The customer's page and the shopkeeper's call page |

## Run it

You need Python 3.12, a [Sarvam key](https://indus.sarvam.ai/key-management) and a free [LiveKit Cloud](https://cloud.livekit.io) project.

```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # .venv/bin/pip on Mac and Linux
cp .env.example .env                               # then fill it in
.venv/Scripts/python -m uvicorn app.server:app
```

Open http://localhost:8000. Phones need an https address: start a tunnel to port 8000, put its address in `PUBLIC_URL`, and restart. Keep using localhost on the computer, because Cloudflare's quick tunnels don't carry live updates.

To look around without any keys, `python -m tests.scripted` runs the real pages and table with written-out calls.

## Test it

```
python -m pytest            # no keys needed
python -m tests.practice    # ten real calls with AI shopkeepers. Uses Sarvam credits
```

The second one scores right prices, questions that crossed between calls, reply delay and invented prices.

## Privacy

Recordings and transcripts are held in memory only and dropped an hour after the request. Conversations aren't logged unless `LOG_LEVEL` is lowered for testing. `tests.practice` saves its AI-only conversations in `reports/`, which is not committed.

## Limits

Hindi and Hinglish only. Calls go through a browser link, not a phone number. The demo allows six live calls at once and 60 requests a day (`REQUESTS_PER_DAY`).

Built for the Sarvam Year-End Hackathon 2026.
