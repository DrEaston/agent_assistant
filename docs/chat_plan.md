# Chat in Dieter: conversations like the ones in the Claude app

Curtis (Dec 3, 2026): move chat into Dieter, so conversations like the ones he has with Claude in the Claude app
happen in Dieter, with Dieter's memory and tools, whichever model is answering. ChatGPT stays his main chat for now
(it searches the web on his subscription) and hands builds to Claude, but Dieter needs a good chat of its own, a way
to make Claude pick up work right away instead of at the twice-a-day runs, and a way to give Claude approvals.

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

- **Web search: not now.** ChatGPT does it on his subscription. (Anthropic's web search tool would be about a cent
  per search plus reading the results; it needs his OK and a monthly cap if he wants it later.)
- **Pictures and PDFs**: attach one to a message (Claude reads both). Kept with the conversation; a picture he wants
  kept goes to Media the usual way.

## Building from the chat, and making Claude start now

- **Build this**: files a Studio request from the conversation (`studio_request_change`, as ChatGPT already can), and
  the conversation shows its progress: picked up, its pull request, ready to merge, live.
- **Start now**: Dieter can't start a Claude session itself (only a Claude session can wake the scheduled task).
  So the scheduled task checks every hour instead of twice a day: Dieter keeps a "start now" queue (a button on the
  board, on a Studio report, and in the chat), and each hourly run looks at it first. Something queued, a question
  he's answered, or one of the two usual runs (morning, afternoon): it works. Nothing: it stops at once, so an idle
  hour costs very little. The longest he waits is under an hour.
- **Right away**: in any Claude chat he can say "start the Dieter session" and Claude starts it immediately
  (`fire_trigger`).

## Approvals

- When a session needs his OK (spending money, changing how a page looks, deleting data, anything ChatGPT relayed
  that needs it), its question in For you and on the board gets **Approve** and **Not now** buttons, and a box for
  "yes, but ...". His answer goes on the project and into the start-now queue, so the next hourly run carries on.
- The same works by just answering in Ask Dieter or the Chat page.

## Steps

1. The Chat page with saved conversations, "Open as a chat" from the sheet, longer formatted answers.
2. Pictures and PDFs.
3. The start-now queue, the hourly check, and Approve / Not now on questions.
4. Build hand-off with progress in the conversation.

## Decisions for Curtis

- Web search: not now (Dec 3).
- OK to check hourly (a quick look that stops at once when nothing's waiting) instead of twice a day.
- How long conversations are kept: forever; he can delete any himself (Dec 3).
- A Chat tile on Today, plus "Open as a chat" from Ask Dieter (Dec 3).
