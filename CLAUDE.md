# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Dial Three phones three shops at once, each in Hindi or Tamil, and compares their answers in a live table. README.md covers what it does and its current test status.

## Commands

```
uv venv --python 3.12 && uv pip install -r requirements.txt    # first time; then copy .env.example to .env

.venv/Scripts/python -m uvicorn app.server:app      # the real app, needs all keys in .env
.venv/Scripts/python -m tests.scripted              # the real pages and board with written-out calls, no keys
.venv/Scripts/python -m tests.stand_in              # the real app and calls, with Sarvam and LiveKit faked, no keys
.venv/Scripts/python -m pytest                      # offline, no keys, about four minutes
.venv/Scripts/python -m pytest tests/test_call.py::test_an_invented_price_is_refused_and_asked_again
.venv/Scripts/python -m tests.reading 2             # 72 typical replies through the real reader, twice over
.venv/Scripts/python -m tests.reading 1 tamil       # 16 Tamil ones instead, translated first
.venv/Scripts/python -m tests.practice 1            # one live session (two calls); no number runs the five in Hindi, 6 and 7 are Hindi with Tamil
.venv/Scripts/python -m tests.record                # saves one live session for /#recording; the app must be running
uvx ruff check && uvx ruff format
```

`tests.reading`, `tests.practice` and `tests.record` use the real models and spend Sarvam credits, so don't run them unless asked. `tests.practice` prints four scores with their pass marks. On Windows, run Python with `-X utf8` when printing Hindi.

## How a request flows

`planner.plan` turns the typed text into questions (Prism decides what kind of request it is, then `sarvam-105b` writes), and `make_board` puts them on one `Board`. A `Session` in `server.py` owns that board and three `Seat`s, each with a private link. Nothing dials out: a `Call` starts when someone opens the link and answers, or when an AI `PracticeShop` takes the seat. All calls run in the web server's process (their AI shopkeepers in a second one, `shopkeepers.py`), each in its own LiveKit room and on its own Pipecat `WorkerRunner`. A runner never forgets a finished worker, and each holds about 22 MB of models, so with a shared one a 1 GB host was full after about eight requests. `_run` in `server.py` lets go of a call's `voice` when it ends, so nothing may use `call.voice` after that. A process gets one processor core, and most of the load is sound being handed from step to step. Three calls with AI shopkeepers are six voices, and on 29 December they kept the live server's core at 100%: the shopkeepers heard everything 20 seconds late and never spoke, with no error in the log. So they have their own process, `Ear` joins LiveKit's 10 ms pieces into 40 ms ones, turn tracking is off, and uvicorn picks up `uvloop` on Linux. That wasn't enough, as some still never spoke with the core only half busy. Pipecat runs Silero on another thread, and handing over each piece took longer than the sound itself, so the words waited behind it. `Pauses` runs it on the main thread, and AI shopkeepers don't use it at all: Saaras tells them when we have stopped. If live calls go silent, set `LOG_LEVEL=DEBUG` for one request and compare when "VADUserStoppedSpeakingFrame received" comes with when the caller's line ended. State lives in memory only, so there can't be several copies of the web server, and serverless hosting won't do.

## Two models per reply

Sarvam's conversational model is less reliable at calling tools in Hindi, so it isn't given any.

- **Talker**: answers at once and never touches the board. `LivePrompt` rewrites its system message from the board before every reply. This is the only way a question raised in one call reaches the others. It is shown its next question and one to fall back on, because with the whole list it skips ahead. Once nothing is left, `prompts.caller` returns nothing and `LivePrompt` says `prompts.OK` itself: the model would make up another question, or agree to the repair.
- **Reader**: `Call._read` sends each shop reply to a second model that returns strict JSON, and `Call._apply` offers it to the board.

They run in parallel, so the board is always one reply behind the talker. Code that looks redundant covers the gaps this leaves:

- `prompts.just_told` crosses off what their last words seem to answer, or the talker asks for it again. A wrong guess is back on its list one reply later.
- `_carry_on` speaks up when our last line asked nothing but a question is now open. It says `prompts.next_question` itself, because a talker that thinks it is done only repeats "ठीक है जी।". It detects this by looking for `?`, so every question the AI asks must end with one.
- `_look_again` reads a reply a second time when it sounds like an extra charge (`names_an_extra`) and the reader found none. One missed charge once made the wrong shop best.
- `OTHER` is asked once at most. `_apply` settles it when a shop names a charge in reply to it, or brings one up unasked, and `nothing_else` when they say so unasked. The first people to try it were asked again right after naming the fitting charge.
- `unpriced_extra` spots "गैस का अलग से" with no figure in their last words, so the talker asks how much at once instead of repeating the question they have just answered.
- `Shop.pushed`: a shop that is slower than `Board.too_slow` allows is asked once for an earlier day, and `pending` keeps "when" open until then. The day moves only on a clear yes: "मुश्किल है" and "कोशिश करूँगा" leave it (`_no_new_day`), and `Answer.was` keeps the first one for the screen.
- `_unread` holds replies the reader failed on and reads them with the next one.
- `Shop.unclear` makes the talker ask again when the board rejected an answer.
- `_watch` notices a quiet line, and `Ear.our_turn` says who owes the next words. If we do, a request has failed or is hanging: it is dropped, tried once more, then the call ends. If the shop does, it is asked to hold, asked if it's there, or thanked and left.

## Prism decides, 105B writes, code checks

`sarvam.decide` asks Sarvam Prism to pick from described options. It takes about 0.1 seconds, can't make anything up, and has its own limit of 120 requests a minute. It decides whether a request is for a shop, whether someone must look at the problem first, how soon it's needed (all in `plan`), and whether we already know what a shop asks (`Call._known`). Don't move these back into a 105B prompt: it turned real requests away, called nearly everything urgent, and got "do we know this?" wrong half the time.

`plan` keeps only what the customer said. Shops are told their own sentence, not facts a model picked out of it, and a part is asked about only if they named it.

## Languages

Each shop has its own (`Shop.language`). `languages.py` holds what the caller says word for word, and the voices.

- English is the bridge. The board's rules, `just_told` and the reader know Hindi and English, so in any other call `Call._english` first has `sarvam.translate` (105B) put our last line and their reply into English. Mayura lost an "if" and made "300 extra" into "300 is waived". Hindi calls are read in Hindi: their English (`Call._subtitles`, one request per line, none for the fixed lines in `ENGLISH`) is only for the customer's screen. Adding a language must not change a word of what they are told.
- The board keeps both: `heard` is the English and `own_words` the original. A figure has to be in both, unless part of it is written in words (`TAMIL_FIGURE`: "ரெண்டாயிரத்து 500").
- If a translation fails, or the talker would wait longer than `TRANSLATE_SECS`, the rules get the line as it was spoken. A figure still counts then, but a yes doesn't.
- `plan` writes the questions in Hindi and then puts them into the other languages in use. A charge that comes up during the calls only has a Hindi and an English name, so `ask_of` puts the English one into the language's fixed sentence.
- Smart Turn wasn't trained on Tamil. With `knows_pauses=False` a turn ends after about a second of silence, so a long pause can split one reply into two.
- Saaras runs in `codemix` for Tamil: it has one letter for k and g, so "gas" and "case" would look the same in Tamil script.
- Tamil has been tried in two real calls, both between AIs. Nobody who speaks it has checked its lines, and "What the real models get wrong" below is all from Hindi.

## Taking turns

- Silero hears speech, Smart Turn judges whether the sentence sounds finished, and Saaras's 600 ms of silence confirms it. An unfinished sentence gets 2 seconds.
- `CutIn`: a "हाँ जी" over our line doesn't stop us, any other word does.
- `heard_of` cuts our line in the talker's memory to what they had heard, ending in "…", or it never asks the rest again.
- Only the first line of the opening can't be interrupted.

## What the real models get wrong

All of this was seen in live tests, and `_apply` and the prompts are written around it. After changing `READER`, run `tests.reading`: a change that fixes one reply often breaks another.

- The talker takes a question worded like its last one as already answered. That is why a second part is asked about as "और कॉइल का कितना लगेगा?".
- Saaras can split one sentence into two replies, and the tail ("आएगा।") then looks like a new answer. It must never undo a figure or a day.
- Stock phrases in the talker's prompt leak into other answers. With "अभी नहीं जी" given for one case, it told a shop that the cake needed no name. Describe what to say instead of quoting it, and try any change on a dozen awkward moments, several times each.
- The reader takes a shop's question for an answer or a refusal. Words that are part of `asks_quote` settle nothing.
- It files a conditional charge as an ordinary one, or cuts the "अगर" out of its quote, so `board.depends` decides from their own words.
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
- `Question.kind` sets the arithmetic: `price` is the base, `extra` adds rupees or a percentage of the whole bill, and `maybe`, `when` and `info` never change the total.
- A new price equal to the full bill so far is the total said back, so `record` keeps the old one, or its extras are added twice.
- `maybe` is charged only if something turns out to be needed. That depends on the job and not on the shop, so once one shop says "अगर" the question is a `maybe` for all of them. `in_case` says who would be best if it is needed.
- `best` puts being in time first (`within`, days from today, None for no rush), then the lowest total. `days` reads dates and days from the shop's words, and a plain "हाँ" takes the day we asked about.
- An extra with no known cost keeps its question open and stops the shop being picked. "Won't say" is a normal, final answer.
- `OTHER` ("any other charge?") is an `extra` too, so no shop is picked before answering it. An amount of 0 there means that all they charge has a row of its own.
- Repairs and services also get a fixed question about the guarantee (`plan["guarantee"]`), unless the customer asked about it. Its "30 दिन" must never be read as when the work is done.
- Code ends a call when `pending(shop)` is empty, or after `MAX_STALLED` replies in a row that settle nothing.
- `Call.clips` is indexed by the board's turn numbers, so both must grow together.

## Promises to keep

- Shopkeepers must never learn from us that other shops are being called. This covers prompts, `shop.html` and anything the `/api/shops/{link}` routes return. If they ask, the caller says it can't talk about that. It must not deny it.
- The caller says it is an AI and that the call is recorded in its first line, which is fixed text in `prompts.opening`. What the customer needs follows as a second line. `speaks_first=True` ignores the shop until that line ends, because people say hello as they pick up. Don't set it for `PracticeShop`, which never speaks first and would hear nothing.
- It never bargains over the price, books or agrees. Asking once for an earlier day is all the pushing it does.
- AI shopkeepers are always labelled in the interface.
- Recordings and transcripts are never written to disk or logged by the server. Conversations are logged at INFO, and the server logs from WARNING up.

## Tests

`tests/stand_in.py` plays Sarvam and LiveKit, and everything on our side is real, so it finds turn-taking and timing bugs. Each line of speech is a steady sound level that stands for its words, and a line that ends in "..." sounds unfinished. `MEANING` says what each shopkeeper's line settles, a Tamil one under its English in `IN_ENGLISH`. `faults` makes a service fail or hang. It says nothing about real Hindi, hearing or speed. `test_whole_calls.py` uses it and takes most of the test time.

`tests/scripted.py` replaces `server.Call`, `server.shopkeepers` and `planner.plan`, and `ScriptedCall` overrides the parts of `Call` that need a connection. Keep it in step when renaming any of them. `test_server.py` and the no-keys demo both depend on it. Any shop called in Tamil plays `SCRIPT_IN_TAMIL`.

## Pages

Plain HTML with inline CSS and JavaScript, no build step. Every server event carries the whole state, and `put()` in `index.html` redraws only the parts whose data changed, so rows keep their animation and inputs keep their focus. Set text through `textContent`: shop speech and model output are untrusted.

A row is yellow while a charge one shop raised is still open in another call, and the red cord runs from that shop to each one still to be asked (`stillToAsk`). The headline follows the same rule. A shop without a price always says why (`noPrice`), or people take it for a fault. Once all calls are over, `slip` writes the best shop's answers out as a bill, always marked if the shopkeeper was an AI. The example on the start page goes through the same `draw()` with made-up states and no `url`, which is why its answers have no play button.

The `web` folder must also work as plain files with no server: `/#recording` plays `web/recording/`, which mirrors the clip URLs of the real API. That folder is ignored by git, and has to be recorded again whenever the state sent to the page changes shape. Only ever record AI shopkeepers, and never publish a recording made with `tests.stand_in`.

## Outside services

- Pipecat is pinned to 1.19.0 and its API changes quickly. Check names in `.venv/Lib/site-packages/pipecat`, not from memory.
- At the pay-as-you-go tier Sarvam lists 60 requests a minute for its two 105B models, and 50 for `gemma4`. The docs don't say whether the two share it, so `MAX_LIVE_CALLS` assumes they do. A Hindi call made about 12 requests a minute before each line got its English at once (about 17 now, not measured) and a Tamil one about 17, so it allows one session of three calls at a time. Leave a minute between two big live test runs, or refused requests look like wrong answers.
- Hosts put the visitor's address in `X-Real-IP` (Railway) or `X-Forwarded-For`. If neither arrives, every visitor counts as one and shares `REQUESTS_PER_VISITOR`. The counts are in memory, so a restart clears them.
- Cloudflare quick tunnels don't carry server-sent events. Open the customer page on localhost and set `PUBLIC_URL` to the tunnel for phones.
- Uvicorn waits for open requests before it shuts down, and the customer page's event stream never ends. Without `--timeout-graceful-shutdown` no call is hung up. Railway also kills the old copy at once unless `drainingSeconds` is set. It ignores `railway.json` for new projects, so that (15), the Singapore region, the `/` health check and the watch paths (only the app's own files redeploy it) are set on the service itself: see `railway environment config`.
- Optional settings: `PUBLIC_URL`, `LOG_LEVEL`, `REQUESTS_PER_DAY`, `REQUESTS_PER_VISITOR`.
