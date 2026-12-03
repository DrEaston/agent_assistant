# Dieter's memory: one Dieter that remembers, whichever model is talking

Goal: talking to Dieter should feel continuous, like talking to someone who knows you, not like a new chat every
time. Curtis's own read (Dec 2): ChatGPT feels like a friend mostly because of its memory.

What's there now: Ask Dieter is already Claude (`core/connector/chat.py`, `DIETER_CLAUDE_MODEL`, default
claude-opus-5-5) with Dieter's persona and every app's tools. But it only sees the last 8 messages of the chat
that's open. Every exchange is saved in `dieter_conversations` (`core/conversations.py`), and nothing ever reads it
back into a chat.

Why the memory lives in Dieter and not in a model: the model is replaceable (Claude now, something else later), and
continuity shouldn't depend on it. If the memory is Dieter's, then the Claude app, ChatGPT and Ask Dieter can all
read the same memory through the connector, and swapping models keeps who Dieter is and what it knows.

## Intake: where it goes

**Shared storage in `core/memory/`**, with one small page. Every chat (Trainer, Kitchen, Thanksgiving, the connector)
should remember the same things, and an app folder can't import another app's folder.

## Decisions (Curtis, Dec 2)

1. **Saved automatically**, like ChatGPT, not proposals like the Logbook. A **Memory** page (`/memory`) shows every
   note; he can edit or delete any of them, and a deleted note never comes back from the same conversation.
2. **Chattier when he's just talking.** Task replies stay 1-3 short sentences. When he's chatting rather than
   asking for something, Dieter can say a few more sentences and ask a follow-up.

## What a memory note is

Short lines, one fact each, in his words where possible:

- **About him**: "Prefers to run his 300s faster than the model's target." "Doesn't like cilantro."
- **Ongoing**: "Building the capstone stride detector." "Painting the hallway."
- **Shared moments**: "Thanksgiving: the turkey ran late." These are the lines that make it feel like the same
  Dieter.

(Examples only. The notes themselves live in his database, never in this repo.)

Stored per note: id, user_id, kind (`about` | `ongoing` | `moment`), text, the conversation ids it came from,
created, updated, last used, and `deleted` (kept, so a forgotten note isn't learned again). Additive tables only.

**Each person's memory is their own.** Notes are saved under the account of whoever was talking, and a chat reads
only the signed-in person's notes. Friends, coaches and invited runners get their own notes if they use Ask Dieter.
The Memory page shows only your own notes, even to a coach who can see your Trainer pages. The connector reads and
writes only the owner's memory, like its Trainer tools. Tests check that one person's notes never reach another's
chat, page or connector.

What never goes in: passwords, keys, account or card numbers. A sensitive fact (health, money) is only kept if he
said it plainly, never guessed from something else.

## How notes get written

1. **"Remember that ..."**: a `memory_remember` tool in every chat saves it at once. "Forget that ..." deletes it.
2. **A pass after each conversation goes quiet** (30 minutes without a message; `core/memory/learn.py`): one Claude
   call (`DIETER_MEMORY_MODEL`, default claude-sonnet-5-5) reads that conversation and the current notes, and adds,
   updates or retires notes. It writes only what he said or confirmed, not Dieter's own suggestions, and updates a
   note instead of adding a near-copy. It runs in the background when he next uses Ask Dieter or opens /memory. A
   note he deleted is never learned again. Chats he had with restricted memories unlocked aren't in the chat log:
   each exchange is kept encrypted until the pass reads it, then deleted, and what's learned from it is restricted.
   Only those passes see his restricted notes.
3. **Thanksgiving** runs as its own service: its chat logs its conversations to the main site (signed call,
   `core/internal.py`) so the pass sees them too.

## How notes get used

- **Every chat starts with a short "What Dieter knows" block** in its context: the most useful notes (about him
  and ongoing first, then recent moments), capped at about 1,500 tokens. It goes after the cached instructions,
  so the cache still works.
- **"Lately"**: a two- or three-sentence summary of the last few days' conversations, so "how did that go?" works
  in a new chat the next morning.
- **`memory_search`** for anything older: "what did I say about the Ragnar van?"
- **Persona rule**: use a note only when it changes the answer. No "I remember you said ..." on every reply, and
  don't bring up a sensitive note unless he does.
- **The connector serves the same memory** (`memory_read`, `memory_remember`), so ChatGPT and Claude chats see
  what Ask Dieter learned, and the other way round.

## Importing a ChatGPT memory export (Studio #53)

He can bring in a curated export ChatGPT makes: `/memory/import` takes a JSON file (a list of notes, or
`{"notes": [...]}`), each with a stable `id`, `text`, `kind`, and optionally `date` (2025-06-01 or 2025-06),
`current: false` (true then, maybe not now), `uncertain: true` and `source`.

- A preview first: what's new, what's already here, what he deleted before (skipped), what has a problem. Nothing
  is saved until he presses Import.
- Provenance stays apart from Dieter's own conversation ids: `external_id`, `import_source`, `observed_on`,
  `historical`. Chats see "as of Jun 2025, true then, may have changed".
- Uncertain notes wait in "Check these" on /memory and no chat uses them until he keeps them.
- Importing again adds nothing twice; a note he deleted never comes back.
- The file itself is never stored or logged, and no export goes in this repo (tests use made-up notes).

## Who sees what: standard, private and restricted notes (Studio #54)

Every note is the owner's alone, and it has a level, enforced in `core/memory/store.py` (not by what a model asks):

- **Standard**: in every Ask Dieter chat; ChatGPT and Claude can read them through the connector.
- **Private**: never put into a chat by itself. A chat or assistant finds one only with `memory_search`, when the
  conversation calls for it.
- **Restricted**: encrypted with `DIETER_MEMORY_KEY` (Secret Manager; `docs/cloud_run_deployment.md`). No chat or
  assistant sees them, not even by searching, unless he taps **Unlock** in Ask Dieter. That gives his browser a
  30-minute grant that only Ask Dieter honours; never the connector. A model can't unlock them, and text in a page,
  file or tool result can't either: the grant comes from his signed-in browser, outside anything a model sees.
  While they're unlocked, nothing he says is kept in Ask Dieter's log (`dieter_conversations`) or in Studio reports.
- Imports make a note restricted when the export says it's sensitive, or when its words look sensitive (health,
  money, family, beliefs and the like), unless the export gives a level. Without the key, restricted notes are
  skipped, never stored in plain text.
- Every read of a private or restricted note by a chat or assistant goes in an access log (when, which note, by
  what), never its text. He sees it at the bottom of /memory.
- A deleted note leaves a tombstone: no text, just a keyed fingerprint of its words, so it isn't learned or imported
  again.
- `data_tables` / `data_query` can't read the memory tables at all; only the memory tools reach notes.
- The Memory page says plainly that a note a chat uses goes to that chat's AI model (Anthropic for Ask Dieter, OpenAI
  for ChatGPT).

What this doesn't do yet: standard and private notes are plain text in the database and its backups (Google encrypts
Cloud Storage at rest, but Dieter doesn't add its own layer); and a restricted note he unlocks is sent to Anthropic
to answer that chat.

## Keeping it the same Dieter: a small evaluation

A file of about 30 typical exchanges (a run question, a recipe change, just chatting, "what do you know about
me?") with what a good reply does. Before changing `DIETER_CLAUDE_MODEL` or the persona, run it and compare. This
also makes it a research artifact: memory and persona continuity across model swaps, on real conversations.

## Steps

1. Memory store (`core/memory/store.py`), the `/memory` page, and `memory_remember` / `memory_search` /
   "forget that" in every chat and in the connector. Notes go into each chat's context. The persona gets the
   chattier-when-chatting rule.
2. The after-conversation pass that writes notes from what he said.
3. "Lately": the recent-days summary.
4. Thanksgiving's chat logs to the main site and reads the same notes.
5. The continuity evaluation.

Each step is its own pull request and works on its own. After step 1 he can already say "remember that ..." and
see it on every page.

## Cost

The pass is one call per conversation (a few cents with Opus; it could use a smaller model). The notes block adds
about 1,500 tokens to each question.
