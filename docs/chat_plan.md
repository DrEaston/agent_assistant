# Chat in Dieter: conversations like the ones in the Claude app

Curtis (Dec 3, 2026): move chat into Dieter, so conversations like the ones he has with Claude in the Claude app
happen in Dieter, with Dieter's memory and tools, whichever model is answering.

## What's there, and what's missing

Ask Dieter (`core/connector/chat.py`) already runs on Claude (`DIETER_CLAUDE_MODEL`), uses every app's tools, reads
and learns his memory (`core/memory/`), and can chat. Compared with a conversation in the Claude app it's missing:

1. **Room.** A pop-up sheet that keeps the last 8 messages; nothing to come back to tomorrow.
2. **Long answers.** Replies are kept to a few sentences (it may be read aloud); no formatting.
3. **The web and files.** No web search, no pictures or PDFs.
4. **Building.** In the Claude app, Claude edits Dieter's code, runs the tests and opens pull requests in the same
   conversation. Ask Dieter can only file a Studio request that the twice-a-day sessions pick up
   (docs/claude_runs.md).

## Intake

**Shared, in `core/chat/`** (with the one page it needs), not an app: it's Ask Dieter with room, reachable from
every app, and it reads every app's tools through the same chat setup. A tile on Today and a link from the Ask
Dieter sheet ("Open as a chat") lead to it.

## The Chat page (`/chat`)

- **Conversations he can come back to**: a list (newest first, titled from what they're about), open one and carry
  on, or start a new one. Ask Dieter's sheet gets "Open as a chat", which moves the conversation there.
- **Room to think**: in the Chat page Dieter answers at whatever length the question needs, with simple formatting
  (paragraphs, lists, bold, links), still leading with the answer. The sheet stays short.
- **Long conversations**: the model gets the latest ~30 messages plus a short summary of the earlier ones, kept up
  to date as the conversation grows.
- **Same memory and limits as Ask Dieter**: his notes go in, the learning pass reads finished conversations,
  restricted notes need Unlock. While unlocked, the messages are kept encrypted (`DIETER_MEMORY_KEY`), like the
  pending exchanges the learning pass reads.
- Additive tables: `dieter_chats` (one per conversation: user, title, created, updated, summary) and
  `dieter_chat_messages` (chat, role, text or encrypted text, at). His only, like everything else.

## The web, pictures and files

- **Web search** through Anthropic's web search tool, with sources shown under the answer. Costs money per search
  (on top of the model), so it needs his OK, and a monthly cap he sets.
- **Pictures and PDFs**: attach one to a message (Claude reads both). Kept with the conversation; a picture he wants
  kept goes to Media the usual way.

## Building from the chat

- **Now possible**: "build this" files a Studio request from the conversation (`studio_request_change`), and the
  conversation shows its progress: the next scheduled session picks it up, its pull request, ready to merge, live.
- **Faster**: a "Start now" that wakes a Claude session right away instead of waiting for the next scheduled run.
  That needs Dieter to start Claude sessions itself; whether a scheduled task can be started from Dieter's server
  (and safely: only for him, only this task) has to be checked first. Until then, the twice-a-day sessions.

## Steps

1. The Chat page with saved conversations, "Open as a chat" from the sheet, longer formatted answers.
2. Pictures and PDFs.
3. Web search, once he's OK'd the cost and set a cap.
4. Build hand-off with progress in the conversation; then "Start now", if it checks out.

## Decisions for Curtis

- Web search: yes or no, and a monthly cap (e.g. $10).
- How long conversations are kept: forever, or a year.
- A Chat tile on Today, or only the link from Ask Dieter.
