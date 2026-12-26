# Dial Three

One question. Three shops. One clear answer.

Many local shops in India don't publish prices, so finding one means phoning several and asking the same thing each time. Dial Three makes those calls for you: three at once, in Hindi and Tamil (More languages coming soon..), with every answer in one table.

The part that needs three calls at once: when one shop mentions a charge you didn't know about ("गैस का अलग से लगेगा"), it becomes a new row, and the shops still on the line are asked about it too, each in its own language. You compare full prices, not opening prices.

> Status, 26 December 2026: in ten test calls with AI shopkeepers, every price and extra charge came out right and no figure was invented. Replies take about 1.4 seconds. In the first call with a person, all their Hindi was understood. It also showed that the cheapest shop isn't always the best one, and that some charges depend on what turns out to be broken, so both are handled now. All of that was in Hindi. Tamil was first tried with real speech the same day, between AIs: in two Tamil calls and three Hindi ones, every price and charge in the table matched the transcript, and Tamil replies took about 1.6 seconds. No one who speaks Tamil has checked its lines yet.

## What you see

1. Type or say what you need, and pick Hindi or Tamil for each shop. It becomes a few questions in those languages.
2. Each shop answers through a link opened on a phone. AI shopkeepers can answer too, and are always labelled.
3. Answers appear as they are spoken, with English under anything said in Tamil. Tap one to hear the shop say it.
4. If a shop asks something you didn't mention, the question comes to your screen and your answer goes back into the call.
5. The pick is the lowest full bill among the shops that can do it in time. The app works out how soon you need it: a broken fan can't wait, a routine service can. If it guesses wrong, change it under "When".
6. A charge that applies only if something turns out to be needed ("अगर कॉइल बदलनी पड़ी तो 2400") stays out of the bill and gets its own row. If it would change the pick, the page says so.

## Rules the caller follows

It says it is an AI and that the call is recorded in its first line, and talking over that line doesn't cut it off. After that a shop can interrupt it, and a "हाँ जी" while it speaks doesn't count as one. It never bargains, books or agrees to anything. It never mentions other shops, and if asked about them it says it can't talk about that. It says each price back, so a shop can correct one it misheard.

Some rules don't depend on the AI behaving. An answer is stored only if the shop's own words contain it, and a price only if that figure was spoken. Otherwise the shop is asked to say it again. And a charge a shop called extra doesn't become free because it then says "nothing else": it is asked how much.

## What it uses from Sarvam

| Product | What it does here |
|---|---|
| Saaras v4 | Hears every call as it happens, and spoken requests |
| Sarvam 105B | Writes the questions, holds the conversation, and reads each reply |
| Sarvam Prism | Decides: is this a request for a shop, must someone look at the problem first, how soon is it needed, and do we already know what a shop is asking |
| Bulbul v4 Flash | Speaks |
| Token Factory (Gemma 4) | Plays the AI shopkeepers |

## How it works

```
            phone or AI shopkeeper
                    |  LiveKit
   Saaras v4  ->  sarvam-105b-conversations  ->  Bulbul v4 Flash      one per shop
       |                    ^
       v                    |  rewritten before every reply
  sarvam-105b reader ->  shared board  ->  live table
```

Prism decides, Sarvam 105B writes and talks, and ordinary code checks both.

Two models work on every reply. The talker answers straight away and never touches the table. The reader works out what the reply settled, and the board checks it against the transcript. The talker's instructions are rewritten from the board before each reply, which is how a question from one call reaches the others.

The reader and the board's rules know Hindi and English, so Sarvam 105B puts what a Tamil shop says into English for them. You see that English under every line, and under the Hindi ones too. A price in digits is compared with the Tamil too, so a slip in the translation can't end up in your bill. Another language takes an entry in `app/languages.py`, a few words the rules look for, and someone who speaks it to check them.

If a request to Sarvam fails or never comes back, the call notices the silence and tries once more. If that fails too, it hangs up rather than leave someone listening to nothing.

| File | Job |
|---|---|
| `app/board.py` | Questions, answers, evidence, totals. No AI, audio or network |
| `app/call.py` | One phone call: hearing, talking, reading replies, hanging up |
| `app/prompts.py` | Everything the AI is told, and its fixed lines |
| `app/languages.py` | What the caller says word for word in each language, and the voices |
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

### Put it online

```
docker build -t dial-three .
docker run -p 8000:8000 --env-file .env dial-three
```

Any host that keeps one container running will do. It has to be a single process, because live calls are held in its memory. In a test on a laptop, six calls at once used about 1.3 processor cores and 320 MB.

`python -m tests.record` saves one session with AI shopkeepers into `web/recording/`. The page plays it at `/#recording`, and the `web` folder works by itself on any plain file host, so there is something to see even when live calls aren't running.

## Test it

```
python -m pytest            # about four minutes, no keys needed
python -m tests.reading     # 72 typical shop replies, read by the real model. Uses a few Sarvam credits
python -m tests.practice    # ten real calls with AI shopkeepers. Uses more
```

The first one includes whole calls through the real audio pipelines, with Sarvam and LiveKit played by `tests/stand_in.py`: a hello over the first line, an interruption, a silent shop, a question for the customer, and each service failing. The second checks what each reply puts in the table. The third scores right prices, questions that crossed between calls, reply delay and invented prices. For Tamil, run `tests.reading 1 tamil` and `tests.practice 6 7`, which pairs a Hindi shop with a Tamil one.

## Privacy

Recordings and transcripts are held in memory only and dropped an hour after the request. Conversations aren't logged unless `LOG_LEVEL` is lowered for testing. Visitors' network addresses are kept in memory for a day, to share out the demo's daily limit.

`tests.practice` and `tests.record` save conversations between AIs only. Neither folder is committed.

## Limits

Hindi and Tamil, both with English mixed in. Calls go through a browser link, not a phone number. The demo allows six live calls at once and 30 requests a day (`REQUESTS_PER_DAY`), at most a quarter of them from one visitor.

Built for the Sarvam Year-End Hackathon 2026.
