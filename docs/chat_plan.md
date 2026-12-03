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

## Building from the chat: Claude answers in the same conversation

Curtis (Dec 3): "I was hoping I could just chat with Dieter like I'm here with you", and he must be able to keep
working and chatting while merges go out.

- **Ordinary messages** are answered by Ask Dieter's model, in seconds, as now.
- **Build messages** ("build this", "fix that", "approve", "go ahead", or the Build button) go to Claude Code: Dieter
  starts the `claude-chat` GitHub workflow at once (`workflow_dispatch`), which runs Claude Code on his Claude
  subscription (`CLAUDE_CODE_OAUTH_TOKEN`) with the conversation so far. Claude does the work as in a Claude chat
  (branch, tests, pull request, `studio_ready_to_merge`) and replies into the same Dieter conversation through a new
  connector tool (`chat_reply`). A reply takes about a minute to start; the build itself runs at normal speed.
- The conversation shows each build's progress: started, working, pull request, ready to merge, live.
- **Approvals and merges in the chat**: Claude's questions show Approve / Not now; "merge 112" merges it.
- **Still usable while things go out**:
  - Conversations live in the database, which is backed up after every save and restored when a new version starts;
    the page keeps an unsent message in the browser and resends it, so a deploy mid-message loses nothing.
  - Builds run on GitHub, not in Dieter: a deploy or restart doesn't stop one, and its reply arrives whenever it's
    done.
  - Several builds can run at once (one branch each), and he can keep chatting about something else meanwhile.
  - A deploy takes Dieter away for a few seconds at most (Cloud Run keeps the old version until the new one is up).
- **Setup, once** (he does this, in Cloud Shell; docs/cloud_run_deployment.md, "Builds from the Chat page"): a
  fine-grained GitHub token (this repo only, Actions: read and write) as `DIETER_GITHUB_TOKEN`; a shared
  `DIETER_BUILD_TOKEN` in Cloud Run and in GitHub; `claude setup-token` into the repo secret `CLAUDE_CODE_OAUTH_TOKEN`.
- **Private by design**: the repository and its Actions pages are public, so the workflow's only input is a build
  number; it reads the conversation from Dieter with the build token, and Claude's transcript isn't printed. Messages
  sent while restricted memories are unlocked never leave Dieter.
- **Two ways in**: the Build button sends a message straight to Claude Code; or Dieter's chat hands it over itself
  (`hand_to_claude_code`) when he asks for something built, fixed, approved or merged.
- The twice-a-day sessions stay as they are, for keeping projects moving when he isn't chatting.

## Steps

1. The Chat page with saved conversations, "Open as a chat" from the sheet, longer formatted answers.
2. Pictures and PDFs.
3. Builds from the chat: the `claude-chat` workflow, `chat_reply`, progress, Approve / Not now, merge from the chat.

## Decisions for Curtis

- Web search: not now (Dec 3).
- Builds start at once from the chat (Claude Code on GitHub) instead of an hourly check (Dec 3).
- How long conversations are kept: forever; he can delete any himself (Dec 3).
- A Chat tile on Today, plus "Open as a chat" from Ask Dieter (Dec 3).
