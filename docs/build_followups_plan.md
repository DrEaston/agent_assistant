# Build from chat: follow-ups, progress, and easier to start

Studio request #63 (Dec 4, 2026). Builds from the Chat page work (the first one passed every step), but they feel like
a one-shot hand-off rather than working with Claude:

- the Build button is only inside a conversation (`/chat/<id>`), not on `/chat` where he first typed;
- "say hello from Claude Code" was answered by Dieter itself ("I can't speak for Claude Code");
- every build starts fresh, so "now make it darker" re-reads everything and opens a new pull request;
- nothing shows while it works, until the reply arrives;
- Claude can't stop to ask him something and then carry on.

This plan fixes those in his order: 1 and 2 first, then 3 and 4. It builds on `docs/chat_plan.md` (step 3) and
the code in `core/chat/builds.py`, `core/chat/routes.py`, `.github/workflows/claude-chat.yml` and
`.github/scripts/dieter_chat.py`. Request #61 (an answer on a project restarts work) reuses part 2.

**Intake:** part of something that already exists (Chat's builds, `core/chat/`). No new app, no new tile.

## What stays the same (privacy)

- The workflow's only input is still a build number. Everything else (the conversation, what was done before, his
  answers) is fetched from Dieter with `DIETER_BUILD_TOKEN`, and nothing personal goes in commits, branch names or
  pull requests.
- Claude's transcript is still not printed in the public Actions log. New progress lines go to Dieter, not to the log.
- Messages sent while restricted memories are unlocked still never leave Dieter: they're left out of what a run
  reads, and a follow-up or an answer sent while unlocked isn't handed over (he's told to lock and send it again).

## 1. Easier to start

What he'll see:

- **A message box on `/chat`** with Send and Build, like the one inside a conversation. Typing there starts a new
  conversation with that message (it opens as `/chat/<id>`, already answering). Build from there goes straight to
  Claude Code, as it does inside a conversation.
- **Anything addressed to Claude goes to Claude.** "Say hello from Claude Code", "Claude, what do you think of…",
  "ask Claude to…" are handed over instead of answered by Dieter.

How:

- `chat_home.html` gets the same compose form; a new `POST /chat/api/start` creates the conversation, saves the
  message, and then runs the same send path as `chat_send` (so the Build button, the resend-after-a-lost-connection
  id and the unlocked-memories rule all work the same). The page then moves to `/chat/<id>` and keeps polling there.
- **A plain check before the model**: a message that starts with or speaks to "Claude Code", "Claude," or
  "@claude" is handed over directly, like the Build button, without asking Dieter's model first. It's a short,
  tested list of patterns in `core/chat/routes.py`, so it can't be talked out of it.
- **The model's note widens**: `BUILD_NOTE` says to hand over anything addressed to Claude or Claude Code, any
  follow-up on something Claude is building in this conversation ("make it darker", "also do the list page"), and
  answers to Claude's questions; and never to answer on Claude's behalf.
- Claude Code's own prompt says a hello or a question with nothing to build is just answered (no branch).

Tests: `/chat` shows the box; starting from it makes one conversation; "say hello from Claude Code" starts a build
without calling the model; an ordinary question doesn't.

## 2. Follow-ups continue the same work

What he'll see: in a conversation where Claude opened pull request #120, "now make it darker" updates #120 (a new
commit on the same branch) instead of opening another. Claude's reply says what it changed this time. The preview
link refreshes as usual. Once #120 is merged or closed, the next request starts a new one.

### Two ways to give Claude "what was already done"

**A. Resume Claude Code's own session.** Claude Code can carry on a saved session (`--resume`), so it would remember
every file it read and every step. But a GitHub runner is thrown away after each run, so the session file would have
to be saved somewhere between runs. It holds the whole conversation and everything Claude read, so it can't go in a
GitHub artifact (anyone can download those on a public repository); it would have to go to Dieter, encrypted, and
come back next time. It also grows with every follow-up (slower and costlier to resume), breaks if the action's
version changes, and #61's project answers wouldn't have a session to resume at all.

**B. Read the work itself (recommended).** Everything Claude needs is already written down: the branch and its
commits, the pull request (its description, its test results, any review comments), the conversation, and a short
"where I left off" note Claude writes at the end of each run. A follow-up run checks out the branch, reads those, and
carries on. Nothing private is stored outside Dieter, it works the same for a chat follow-up and for #61, and it
survives a crashed run (the branch is still there). The cost is a minute or two of re-reading the files it changed;
that's the "re-reads everything" he noticed, cut down to the part that matters.

Plan: **B**, keeping A as a later option if follow-ups still feel slow.

### How (B)

- **A piece of work** is one branch and one pull request. New table `dieter_build_work` (additive): id, user,
  where it came from (`origin`: `chat` or `project`, and its id), `branch`, `pull_request`, `state` (`open`,
  `merged`, `closed`), `notes` (Claude's "where I left off", kept short), created/updated. Builds get a new column
  `work_id`. Nothing existing changes.
- **Which work a message continues**: when a build starts, Dieter looks for open work from the same conversation.
  One open piece: continue it. None: new work. More than one: the newest, unless his message names a pull request
  number ("on 120, make it darker"); Claude's reply says which one it continued. "Start fresh" or "new pull
  request" in the message, or a **New** choice beside Build, starts new work.
- **The run reads** (`for_run`) adds `work`: branch, pull request, notes, and the earlier requests in that work.
  The workflow checks out the branch when there is one (`git checkout <branch>`; a step before Claude, no
  personal data). The prompt says: continue this pull request; read `git log main..HEAD`, the PR description and
  your notes first; push to this branch; update the PR description if what it does changed.
- **The run writes** two more fields in `.dieter-reply.json`: `branch` and `notes` (what's done, what's left, any
  decision he made; no personal details, it's stored in Dieter only).
- **Merged or closed**: when a reply arrives, and when a build starts, Dieter asks GitHub whether the work's pull
  request is still open (one call, with the token it already has) and marks it merged or closed, so the next
  message starts new work.
- **For #61**: `Builds.continue_work(work_id, text, origin)` is the one entry point. The chat calls it with the
  conversation; #61 calls it when he answers a question on a project, with `origin="project"` and the project's
  id. `for_run` reads the conversation for chat work and the project (its notes and his answer) for project work.
  The workflow and the reply step don't care which; the reply goes back to wherever the work came from.

Tests: a second build in the same conversation reuses the work and its branch; a merged pull request starts new
work; "start fresh" starts new work; `for_run` includes the notes and never an unlocked message; project-origin work
reads the project, not a conversation.

## 3. Progress lines while it works

What he'll see: under his message, short grey lines appear as Claude goes, a few per build, for example:

> Reading the Kitchen list page… · Making the change on chat-131-darker-list… · Running the tests (412 passed) ·
> Opened #120, waiting for its tests…

They're kept in the conversation (folded into one "What Claude did" line once the reply arrives, tap to open).

How:

- `dieter_chat.py progress "<line>"`: posts a line to Dieter (`POST /chat/api/builds/<id>` with `progress`).
  Dieter keeps the last 20 lines per build (a new `progress` column, JSON text), at most one every 10 seconds.
- The workflow posts its own lines at fixed points (read the conversation, Claude started, waiting for tests,
  tests passed or failed); Claude's prompt asks it to post one at each real step (a sentence, no file contents,
  nothing personal). Claude already has Bash, so no new permission.
- `/chat/api/<id>/since` returns the running builds' latest lines; the page already polls it while a build runs
  (every few seconds), so the lines appear without a reload.
- Lines are not printed to the Actions log (the script prints only "progress sent").

Tests: progress lines are saved, capped and rate-limited; `since` returns them; a reply folds them in.

## 4. Claude asks a question mid-build and carries on

What he'll see: Claude posts a question in the conversation ("The darker list: just the background, or the
headings too?") with the question's choices as buttons when there are some. He answers (a button or typing), and
Claude carries on with the same work and the same pull request.

How, in two layers:

- **Quick answers, same run.** `dieter_chat.py ask "<question>" ["choice", ...]` posts the question and waits up to
  10 minutes for his answer, checking Dieter every 15 seconds, then prints the answer for Claude. While a build is
  waiting, his next message in that conversation is the answer (it isn't handed to Dieter's model or started as a
  new build). The page shows the question with "Claude is waiting for your answer".
- **Later answers, a new run.** No answer in 10 minutes: Claude writes its notes ("asked X, stopped before Y") and
  finishes the run with the question as its reply (state `asked`). When he answers, hours later, that's a follow-up
  to the same work (part 2), so a new run picks up the branch and the notes, plus his answer, and carries on.
  This is the same path #61 uses for an answer on a project.
- An answer sent while restricted memories are unlocked isn't passed on (as now). Claude never asks for passwords,
  keys or approvals to spend money; the prompt says so.

Tests: an answer to a waiting build is given to that build, not to the model; a waiting build that times out ends
in `asked`; answering an `asked` build continues the same work.

## Rough timing per build

From his tap to Claude's reply, on GitHub's free runners:

| Part | Today | After this plan |
| --- | --- | --- |
| GitHub starts the run | 10–30 s | same |
| Checkout, Python, install | about 1 min | same |
| Claude works (small change) | 3–8 min | first build same; follow-up about 2–5 min (it reads its notes and the branch, not everything) |
| Waiting for the tests on the pull request | 3–5 min | same (progress line shows it) |
| A question he answers | not possible | his answering time, up to 10 min in the same run; after that a new run, +2 min to start |

So a small first build takes about 8–15 minutes to a tested pull request, a small follow-up about 6–12. He sees the
first progress line within about a minute and a half, instead of nothing until the end.

Building it (Claude's time): parts 1 and 2 about one session, one pull request each; parts 3 and 4 one more session.
No cost beyond his Claude subscription; GitHub Actions minutes are free on a public repository.

## Steps

1. Easier start: the box on `/chat`, the "addressed to Claude" check, the wider note. One pull request.
2. Follow-ups: `dieter_build_work`, `work_id`, checkout of the branch, notes, merged/closed check,
   `continue_work` for #61. One pull request.
3. Progress lines. 4. Questions mid-build. One pull request for both.

## Decisions for Curtis

1. **Resume Claude's session, or read the branch and notes?** Recommended: read the branch, the pull request and
   Claude's notes (B). Nothing private stored outside Dieter, and #61 can use it.
2. **Messages addressed to Claude skip Dieter's model** (a plain check for "Claude Code", "Claude," and "@claude").
   Recommended: yes. The catch: "what did Claude say about X" would go to Claude Code too; Claude then just answers.
3. **Several open pull requests in one conversation:** continue the newest unless he names a number. OK?
4. **How long Claude waits for an answer in the same run:** recommended 10 minutes, then it stops and picks up when
   he answers.
5. **Progress lines kept after the reply** (folded into one line), or removed? Recommended: kept, folded.
