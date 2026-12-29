# Dial Three

One question. Three shops. One clear answer.

**Try it live: https://dial-three-production.up.railway.app** (AI shopkeepers can answer the calls, so you can try it alone)

**Watch the demo: https://youtu.be/dDCeh1i-Sl0**

Many local shops in India don't publish prices, so finding one means phoning several and asking the same thing each time. Dial Three makes those calls for you: three at once, in Hindi and Tamil (More languages coming soon..), with every answer in one table.

The part that needs three calls at once: when one shop mentions a charge you didn't know about ("गैस का अलग से लगेगा"), it becomes a new row, and the shops still on the line are asked about it too, each in its own language. You compare full prices, not opening prices.

> Status, 29 December 2026: it works in Hindi and Tamil. In the scored test calls between AIs on 26 December, every price and extra charge in the table matched what was said, and no figure was invented. Replies took about 1.4 seconds in Hindi and 1.6 in Tamil. On 27 December someone who had never seen it used it, with AI shopkeepers. They got to a full price with a little help, then asked how each total adds up, so every bill now shows that. Asking about other charges only once, asking for an earlier day and asking about the guarantee are new on 29 December. They pass the automatic tests, but haven't been scored in real calls yet. No one who speaks Tamil has checked its lines yet.

## What you see

1. Type or say what you need, and pick Hindi or Tamil for each shop. It becomes a few questions in those languages.
2. Each shop answers through a link opened on a phone. AI shopkeepers can answer too, and are always labelled.
3. Answers appear as they are spoken, with English under anything said in Hindi or Tamil. Tap one to hear the shop say it.
4. If a shop asks something you didn't mention, the question comes to your screen and your answer goes back into the call.
5. Under each full bill you see how it adds up, such as ₹600 + ₹50 cake box. The pick is the lowest full bill among the shops that can do it in time. The app works out how soon you need it: a broken fan can't wait, a routine service can. If it guesses wrong, change it under "When".
6. A charge that applies only if something turns out to be needed ("अगर कॉइल बदलनी पड़ी तो 2400") stays out of the bill and gets its own row. If it would change the pick, the page says so.
7. If a shop is slow, the caller asks once whether it can be sooner. The table shows the new day and the one they gave first. Repairs and services are asked about their guarantee as well.
8. When the calls are over, the best shop's answers are written out as one bill that you can copy.

## Rules the caller follows

It says it is an AI and that the call is recorded in its first line, and talking over that line doesn't cut it off. After that a shop can interrupt it, and a "हाँ जी" while it speaks doesn't count as one. It never bargains over the price, books or agrees to anything. It asks about other charges once, and not at all if the shop has already named its own. It never mentions other shops, and if asked about them it says it can't talk about that. It says each price back, so a shop can correct one it misheard.

Some rules don't depend on the AI behaving. An answer is stored only if the shop's own words contain it, and a price only if that figure was spoken. Otherwise the shop is asked to say it again. And a charge a shop called extra doesn't become free because it then says "nothing else": it is asked how much.

## What it uses from Sarvam

| Product | What it does here |
|---|---|
| Saaras v4 | Hears every call as it happens, and spoken requests |
| Sarvam 105B | Writes the questions, holds the conversation, reads each reply, and translates |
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

Any host that keeps one container running will do. Run only one copy, because live calls are held in its memory. The app starts a second process by itself for the AI shopkeepers, so give it two processor cores and 1 GB of memory. On the live server, one request with three AI shopkeepers peaked at about 700 MB and 1.3 cores.

On [Railway](https://railway.com), deploy from this repository, add the four values from `.env.example`, generate a domain, and set the draining time to 15 seconds so that calls are hung up properly. Updating the live app ends any calls in progress.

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

Hindi and Tamil, both with English mixed in. Calls go through a browser link, not a phone number. The demo allows three live calls at once and 30 requests a day (`REQUESTS_PER_DAY`), at most 5 of them from one visitor (`REQUESTS_PER_VISITOR`).

Built for the Sarvam Year-End Hackathon 2026.
