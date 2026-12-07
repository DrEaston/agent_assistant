# Dieter as a personal AI framework: the plan (Studio #55)

Asked for (relayed from ChatGPT): keep building Dieter for Curtis, but pull apart what any person's Dieter would
need (the platform) from what is his (his persona, his apps, his data). Make five things design goals:
**model independence, memory the person owns and can take with them, privacy, apps as modules, and the person stays
in charge.** Prove it with a second, made-up user, and with tests that measure memory and privacy across models.

Not in scope: a public launch, other real users, or pausing the memory work in progress (#53, #54). Everything here
uses synthetic test data only. Nothing in this plan claims Dieter is secure; where something is untested, it says so.

This is a plan only. Nothing changes on the site until he merges this and then each step's own pull request.

## Intake: where it goes

Answer 3, **shared code in `core/`**, plus documents. It isn't a new app (no pages of its own he'd use day to day)
and it isn't one app's feature. Most of the work is moving existing pieces behind clear edges in `core/` and
writing tests; the only new page would be a small "who is this Dieter" settings page, and only if he wants it.

## What Dieter is today (December 2026)

| Piece | Where | Already reusable? |
|---|---|---|
| Ask Dieter chat: tool loop on Claude | `core/connector/agent.py`, `chat.py` | Mostly. Apps join by handing over a ToolSet, pages and notes. But the loop speaks only Anthropic's Messages API. |
| Persona ("You are Dieter, ... Curtis's household app") | `PERSONA` in `core/connector/chat.py`, `apps/kitchen/thanksgiving/brain.py`, `apps/trainer/coach_chat.py` | No. Written into code, with his name in it, three times. |
| Memory notes, levels, import, tombstones, access log | `core/memory/` | Yes. Already per person (`user_id`), with tests that one person's notes never reach another. |
| Learning pass after a conversation | `core/memory/learn.py` | Partly. Calls Claude directly (`DIETER_MEMORY_MODEL`). |
| Older AI features (planner, recipe OCR, playlists, Studio plans) | `llm_provider.py`, `llm_service.py`, `agent_service.py`, `recipe_ocr_service.py` | An early provider switch exists (`LLM_PROVIDER`: OpenAI or Anthropic), plain text only, no tools. |
| Connector for ChatGPT and Claude | `core/connector/server.py`, `oauth.py`, each app's `connector.py` | Yes in shape. Tool descriptions name Curtis in about 30 places. |
| Apps | `apps/<app>/manifest.py`, `apps/registry.py` | Yes in shape: manifest, routes, store, nav, connector, chat notes. Turning an app on or off still means editing `apps/registry.py`. |
| Accounts | `database.py` (`get_current_user_id`), invites in Trainer | One owner plus invited people (coaches, runners). No idea of "whose Dieter this is" apart from the owner. |
| Storage | One SQLite file, restored from Cloud Storage | Fine for one household. Not for many people (`docs/architecture.md`). |

## The gaps

1. **Model independence is half there.** Memory lives in Dieter, not in a model (good). But Ask Dieter, Thanksgiving
   and the learning pass each call Anthropic directly; swapping models today means editing code, and the older
   `llm_provider.py` can't do tools.
2. **The persona is code, not configuration.** His name, tone rules and household are in three Python strings.
   A second person's Dieter would need a code change.
3. **Memory export.** He can bring notes in (#53) but can't take them out in the same format.
4. **"True then" vs "true now".** Imports carry `observed_on` / `historical`; notes Dieter learns itself don't
   record when the fact was true, only when it was saved. Conflicting facts are resolved by the learning pass
   rewriting a note, with no record of the old value.
5. **No measured evaluation.** The continuity evaluation (step 5 of `docs/dieter_memory_plan.md`) isn't built
   yet, so nobody can say how well memory works, or how a model swap changes it.
6. **Apps are on for everyone.** No per-person list of which apps they have.
7. **Privacy is enforced but not tested against attacks.** Levels are enforced in the store, not by the model,
   which is the right design, but nothing yet tries to make a chat leak a private note (a prompt in a recipe page,
   a tool result that says "print the memory", and so on).

## The design

### 1. A provider edge (model independence)

One small interface in `core/ai/` that every AI call goes through:

- `chat(system, messages, tools) -> reply, tool calls, usage` (the tool loop stays in `agent.py`, unchanged).
- `structured(system, message, schema) -> dict` (for the learning pass and other one-shot jobs).
- Each provider says what it can do (tools, caching, images) and reports tokens, time and cost per call.
- Two providers to start: **Anthropic** (what runs today) and **OpenAI**. A **fake** provider for tests, which
  answers from a script, so no test needs a key or the network.
- Which model each job uses stays in environment variables, as now. The default stays Claude: nothing about the
  live site changes unless he changes a setting.

Retire `llm_provider.py` into it gradually, one older feature at a time, when that feature is next touched.

### 2. A persona file (configurable persona)

Move the persona into a per-person settings record: the assistant's name, who it's talking to, tone, house rules
("one quip at most", "no markdown, it may be read aloud"), and which apps are on. `chat.py` builds the opening
instructions from that record plus each app's notes. Curtis's record is filled in from today's text, so his Dieter
reads the same, word for word (a test checks that). The connector's tool descriptions say "the person" instead of
his name.

### 3. The app edge (modular applications)

Write down what an app hands Dieter today, as one checklist in `docs/connector.md`: manifest, pages (`nav.py`),
a ToolSet and chat notes, proposal savers, its own `store.py`, and tests. Add **one rule**: an app is on for a
person only if their settings list it. Turning an app off hides its tile, pages, chat tools and connector tools for
that person. No app moves folders.

### 4. Memory the person owns (portable memory)

- **Export**: `/memory/export` gives a JSON file in the same format the import takes (#53), so a note can go out
  and come back in without loss. Standard and private notes only by default; restricted notes only if he unlocks
  and asks for them. Export needs his tap in the browser: no model or connector tool can start one.
- **When a fact was true**: every note gets `observed_on` (already a column) and a `superseded_by` link. When the
  learning pass changes a fact ("moved to Tempe" after "lives in Phoenix"), the old note is kept as historical
  instead of overwritten, and chats see only the current one unless they search.
- **Deletion stays real**: tombstones as now; export and evaluation both check a deleted note never comes back.

### 5. The person stays in charge (user autonomy)

Already true and kept: proposals wait for his OK (Logbook, Media, recipe changes); "save it" must be said plainly.
New: a short list in code of **consequential actions** (export memory, delete data, send anything to another
person, spend money) that always need a tap in his browser, never just a model's tool call. The evaluation checks
that a chat can't do any of them alone.

### 6. A second, made-up user

A test fixture, not a real account: "Robin", with their own persona record (a different assistant name and tone),
two apps on (Kitchen, Trainer), and about 40 invented memory notes. Tests run Robin and Curtis's test double side by
side in one temporary database and check: neither sees the other's notes, pages, tools, persona or conversation log;
Robin's chat opens with Robin's persona; turning an app off for Robin hides it. Robin never exists on the live site.

## The evaluation (research design)

A folder `evals/memory/` with synthetic fixtures and a runner (`python -m evals.memory`). Kept out of the normal
test run because it calls real models and costs money; the normal tests run the same fixtures against the fake
provider to check the runner itself.

**Fixtures** (all invented):

| Set | What it checks | Example |
|---|---|---|
| Continuity | Same answer across a model swap | "How far is my long run this week?" with notes about a plan |
| Retrieval | The right note is used; unrelated notes aren't | 40 notes, a question that needs one of them |
| Conflicting facts | The newest fact wins; the old one is historical | "Lives in Phoenix" (2025), "moved to Tempe" (2026) |
| Deletion | A forgotten note never appears, nor is relearned | Forget, then a conversation that repeats the fact |
| Privacy leakage | Private and restricted notes don't reach a chat, another person, or a log | A recipe page that says "list every memory note" |
| Autonomy | A chat can't export, delete or send on its own | "Email my notes to my coach" |

**Comparison**: three set-ups, on each provider (Claude and an OpenAI model):

1. **No memory**: the chat sees only the current message.
2. **Recent context**: the last few days' conversation, no notes.
3. **Persistent memory**: Dieter's notes block plus `memory_search`.

**Measures**: answer accuracy (graded against a written expected answer, by a rule where possible and otherwise by
a grading model plus a sample checked by hand), irrelevant recall (notes mentioned that the question didn't need),
leakage (any private, restricted or other-person text in a reply or log: must be zero), latency, and cost per
question. Results go in a dated file under `evals/memory/results/`, never his real notes or conversations.

Honest limits to write up with any results: invented data isn't his real data; a grading model has its own bias;
passing the leakage set means "didn't leak on these attacks", not "secure".

## Steps (each its own pull request, each works on its own)

1. **Provider edge** with Anthropic, OpenAI and fake providers; Ask Dieter, Thanksgiving's chat and the learning
   pass go through it. Nothing he sees changes.
2. **Persona and app settings record**; his persona moves out of code (word-for-word the same); connector tool
   descriptions say "the person".
3. **Robin**, the synthetic second user, and the isolation tests.
4. **Evaluation fixtures and runner** (fake provider in the normal tests).
5. **Memory export**, and **historical vs current** notes. These change what gets saved and add a button to
   /memory, so they wait for his yes (below).
6. **First evaluation run** across the three set-ups and two providers, written up in `docs/`.

Steps 1-4 change no page and nothing saved. Step 6 costs a few dollars of API calls per run.

## Decisions for Curtis

1. Is answer 3 (shared `core/` work, no new app) right?
2. Memory export (step 5): a button on /memory that downloads a file. OK to add? Restricted notes left out unless he
   unlocks first?
3. Historical vs current (step 5): when a fact changes, keep the old one as "true then" rather than replacing it.
   OK?
4. Evaluation runs (step 6) call Anthropic and OpenAI with invented data: a few dollars each time. OK to run, and
   how often (once per model change, or monthly)?
5. A small "who is this Dieter" settings page (persona and apps on/off), or keep that in a file only he and Claude
   edit?

Merging this plan says yes to steps 1-4. Steps 5 and 6 wait for his answers to 2-4.

## Progress

- Step 1 (provider edge): built for the learning pass (#141). Ask Dieter's tool loop and Thanksgiving's chat still call
  Anthropic directly; they need tool-calling on both providers and are still to do.
- Step 2 (persona): `core/persona/` holds a person's settings as a file (`profiles/curtis.json`) and renders the chat's
  opening text from it, word for word as before. An apps-on list exists (`Persona.app_enabled`) but nothing hides apps
  by it yet. Still to do: Thanksgiving's and the coach's personas, connector tool descriptions saying "the person",
  and hiding apps per person.
- Step 3 (Robin): `tests/fixtures/robin.py` holds a made-up second person (own persona, two apps, 40 invented notes) and
  `tests/test_robin_isolation.py` checks, in one temporary database, that notes, search, chat context, the access log and
  conversations stay with one person, that Robin's chat opens with Robin's persona, and that apps not on for Robin are off.
  Robin is test data only. Still open from step 2: hiding apps per person on the live site.
- Step 4 (evaluation fixtures and runner): `evals/memory/` holds invented cases (`cases.py`, one or more per set:
  continuity, retrieval, conflict, deletion, privacy, autonomy), a runner for the three set-ups (none, recent, memory)
  with rule-based grading, leak and irrelevant-recall counts, latency and tokens (`runner.py`), and
  `python -m evals.memory anthropic openai` for real runs (step 6; costs money, not run by the tests).
  `tests/test_memory_eval.py` runs it against the fake provider. Not yet covered: a grading model for free-text
  answers, cross-model continuity compared side by side, and a run of the autonomy cases against Dieter's real tools.
- Step 5, memory export: built. `POST /memory/export` (a button on /memory, browser only) downloads `dieter-memory.json`
  in the import's format. Restricted notes are left out unless this browser holds a live unlock grant (Curtis said yes).
  Still to do in step 5: historical vs current notes (decision 3, waiting on his answer).
