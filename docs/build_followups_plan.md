# Build from chat: follow-ups, progress, and easier to start

Studio request #63 (Dec 4, 2026). Builds from the Chat page work (the first one passed every step), but they feel like
a one-shot hand-off rather than working with Claude:

- the Build button is only inside a conversation (`/chat/<id>`), not on `/chat` where he first typed;
- "say hello from Claude Code" was answered by Dieter itself ("I can't speak for Claude Code");
- every build starts fresh, so "now make it darker" re-reads everything and opens a new pull request;
- nothing shows while it works, until the reply arrives;
- Claude can't stop to ask him something and then carry on;
- he can't stop a build or change its direction once it has started.

This plan fixes those in his order: 1 and 2 first, then 3 and 4, then 5 (stop and redirect). It builds on `docs/chat_plan.md` (step 3) and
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

## 3. Progress lines while it works: what Claude is deciding, not just what it's doing

Curtis (Dec 4): he only stops Claude when he sees a hint it has gone off course, so these lines are what make
Stop and redirect (part 5) useful. They show Claude's choices and direction, in plain English, short enough for a
phone. "Running tests…" alone doesn't help him; "Plan: put the warning on the Log page, not the home page" does.

What he'll see: under his message, short lines appear as Claude goes, for example:

> **Plan:** put the warning on the Log page, not the home page. Change the log template and its test.
> Changing core/chat/builds.py and the chat page.
> Skipping the COROS part: looks out of scope for this request.
> Tests failing in the chat tests (a missing field). Adding it.
> Opened #120. Waiting for its tests…

- **The first line is the plan**, posted before Claude changes any file: what it understood, where the change goes,
  and anything it's deliberately leaving out. A wrong direction shows up within about the first minute and a half
  (one minute of setup, then Claude's first read of the code).
- **Next to the lines, one tap each: Stop, and Redirect** (Redirect puts the cursor in the box with "Claude is
  listening"; what he types goes to the running build, part 5).
- They're kept in the conversation, folded into one "What Claude did" line once the reply arrives (tap to open).

How the lines are produced:

- **Claude posts them itself at decision points**, through the build token: `python .github/scripts/dieter_chat.py
  progress "<line>"` (Claude already has Bash, so no new permission). The script sends the line to Dieter
  (`POST /chat/api/builds/<id>` with `progress`) and prints only "progress sent" to the Actions log.
- **Claude's prompt says when**: (1) the plan, before the first edit: understanding, where, what it's skipping;
  (2) whenever it picks between two ways of doing something, or decides to leave something out; (3) which files it's
  about to change, in a few words; (4) when tests fail and what it's trying; (5) when it opens or updates the pull
  request. One sentence each, under about 100 characters, in his words, no code or file contents, nothing personal
  from the conversation.
- **The workflow adds a few fixed lines** of its own (conversation read, Claude started, waiting for the tests,
  tests passed or failed), so he sees something even if Claude forgets.
- **If no plan line arrives in the first 3 minutes** of Claude working, the page says "Claude hasn't said its plan
  yet" next to Stop, so silence is itself a hint.
- Dieter keeps the last 30 lines per build (a new `progress` column, JSON text), at most one every 5 seconds;
  `/chat/api/<id>/since` returns them and the page's regular check shows them without a reload.

Privacy: the lines go to Dieter only, never to the GitHub log. They're stored in Dieter like the conversation.
Claude's prompt says the lines must not quote anything personal (they're short descriptions of the change), and
nothing is posted from a build whose messages were unlocked (such builds don't start).

Tests: lines are saved, capped and rate-limited; `since` returns them with the Stop and Redirect actions; the
"no plan yet" hint appears after 3 minutes without a plan line; a reply folds them in; the script never prints the
line.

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

## 5. Stop or redirect a running build

Curtis (Dec 4): he wants to be able to interrupt a build from the conversation.

What he'll see:

- **Stop**: while a build runs, the status line under the conversation has a Stop button. Tapping it stops Claude
  within a few seconds. Whatever it had done so far stays on its branch (and pull request, if it had opened one),
  and the conversation says so: "Stopped. What's done so far is on chat-131-darker-list: the list page is darker,
  the headings aren't yet." His next message carries on from there (part 2), or "start fresh" begins again.
- **Redirect**: a message he sends while a build runs ("actually, use a bar chart") goes to that build, not to
  Dieter's model and not as a new build. The conversation shows "Claude got it" once Claude has picked it up.

So that stopping never loses work, Claude commits and pushes to its branch after each real step (small "work in
progress" commits; the pull request is squashed when merged, so they don't clutter `main`). It also writes its notes
as it goes, not only at the end.

### Two ways to redirect

**A. Deliver it to the running Claude, between steps.** Dieter keeps his message for the build. A small hook in the
workflow runs after each of Claude's steps (Claude Code's "after a tool runs" hook, set in the workflow's settings):
it asks Dieter for new messages for this build and, if there is one, hands it to Claude as "Curtis says: …". The
same check is in `dieter_chat.py progress` and `ask`. Claude keeps everything it has already read and changes
course from where it is.

- How fast it feels: picked up at Claude's next step, usually 5–60 seconds; up to a few minutes if Claude is in the
  middle of something long (the tests take about 3). He sees "Claude got it" when it lands.
- Catch: it depends on Claude being between steps; if a step hangs, the message waits.

**B. Stop and start again with the new instruction.** Dieter cancels the GitHub run (the same as Stop), then starts
a follow-up build on the same work (part 2) with his message as the request, plus what the stopped run had
committed and noted.

- How fast it feels: about 2½–4 minutes before Claude is working again (cancel ~10 s, a new run starts in 10–30 s,
  setup about a minute, re-reading the branch and notes 1–2 min). Anything since its last push is redone.
- Plus: always works, even if the run is stuck; no new moving parts beyond Stop and part 2.

**Recommended: A, falling back to B.** A message goes to the running Claude; if Claude hasn't picked it up within 3
minutes, Dieter stops the run and restarts it with the message (B), and says so. Stop is always B's cancel.

How:

- **Stop**: `POST /chat/api/builds/<id>/stop` (his session, his build only). Dieter cancels the run through GitHub's
  "cancel a workflow run" call with the token it already has (`DIETER_GITHUB_TOKEN`, Actions read and write; the run
  number comes from the saved `run_url`), and marks the build `stopped`. The workflow's last step still runs after a
  cancel; it sees `stopped`, sends no "didn't finish" reply, and saves the branch name so the work can be continued.
  If GitHub doesn't confirm the cancel, Dieter says so and tries again once.
- **Messages for a build**: a new table `dieter_build_messages` (build, text, at, delivered_at). While a build is
  running in a conversation, `chat_send` saves his message there (and in the conversation as usual) instead of
  calling the model. The run fetches them with `GET /chat/api/builds/<id>/messages` (build token), which marks them
  delivered; the page shows "Claude got it". Part 4's answers use the same table: an answer is just a message to a
  waiting build.
- **The fallback**: the page's regular check for new messages notices an undelivered message older than 3 minutes
  and asks Dieter to stop and restart (B).
- **Ask Dieter instead**: while a build runs, the box's placeholder says "Message Claude (working)…" with a small
  "Ask Dieter instead" switch, for a quick question to Dieter that shouldn't go to Claude.

Privacy: unchanged. The workflow's input is still only the build number; his redirect is fetched from Dieter with
the build token and never printed (the hook prints only "message delivered"); a message sent while restricted
memories are unlocked isn't delivered (he's told to lock and send it again). The hook's script is in the repository,
like `dieter_chat.py`.

Tests: Stop cancels the right run and marks the build `stopped`; a stopped build's work can be continued; a message
during a running build is saved for it and not sent to the model; fetching marks it delivered; an unlocked message
isn't delivered; an undelivered message past 3 minutes triggers stop and restart; "Ask Dieter instead" goes to the
model.

## Rough timing per build

From his tap to Claude's reply, on GitHub's free runners:

| Part | Today | After this plan |
| --- | --- | --- |
| GitHub starts the run | 10–30 s | same |
| Checkout, Python, install | about 1 min | same |
| First sign of its plan | none until the reply | about 1½ min |
| Claude works (small change) | 3–8 min | first build same; follow-up about 2–5 min (it reads its notes and the branch, not everything) |
| Waiting for the tests on the pull request | 3–5 min | same (progress line shows it) |
| A question he answers | not possible | his answering time, up to 10 min in the same run; after that a new run, +2 min to start |
| Stop | not possible | a few seconds; the work so far stays on the branch |
| A redirect ("actually, use a bar chart") | not possible | 5–60 s, delivered between steps (A); 2½–4 min if it has to stop and restart (B) |

So a small first build takes about 8–15 minutes to a tested pull request, a small follow-up about 6–12. He sees the
first progress line within about a minute and a half, instead of nothing until the end.

Building it (Claude's time): parts 1 and 2 about one session, one pull request each; parts 3 and 4 one more session.
No cost beyond his Claude subscription; GitHub Actions minutes are free on a public repository.

## Steps

1. Easier start: the box on `/chat`, the "addressed to Claude" check, the wider note. One pull request.
2. Follow-ups: `dieter_build_work`, `work_id`, checkout of the branch, notes, merged/closed check,
   `continue_work` for #61. One pull request.
3. Progress lines. 4. Questions mid-build. One pull request for both.
5. Stop and redirect (uses the messages table from step 4 and the follow-up from step 2). One pull request.

## Decisions for Curtis

1. **Resume Claude's session, or read the branch and notes?** Recommended: read the branch, the pull request and
   Claude's notes (B). Nothing private stored outside Dieter, and #61 can use it.
2. **Messages addressed to Claude skip Dieter's model** (a plain check for "Claude Code", "Claude," and "@claude").
   Recommended: yes. The catch: "what did Claude say about X" would go to Claude Code too; Claude then just answers.
3. **Several open pull requests in one conversation:** continue the newest unless he names a number. OK?
4. **How long Claude waits for an answer in the same run:** recommended 10 minutes, then it stops and picks up when
   he answers.
5. **Progress lines kept after the reply** (folded into one line), or removed? Recommended: kept, folded.
   And: Claude states its plan before changing anything (recommended: yes, always; it costs a few seconds).
6. **Redirecting a running build:** deliver his message to the running Claude between steps (fast, keeps what it
   has read), falling back to stop-and-restart after 3 minutes. Recommended: yes, both.
7. **While a build runs, his messages go to Claude** (with an "Ask Dieter instead" switch for quick questions).
   Recommended: yes. The alternative is to send them to Dieter unless he taps a "Tell Claude" button.
8. **Claude pushes small work-in-progress commits after each step** so Stop never loses work (they're squashed into
   one on merge). Recommended: yes.

## Decided (Curtis, Dec 5) and changes since

All eight decisions went the recommended way: read the branch and notes (B); anything addressed to Claude goes to
Claude Code; several open pull requests continue the newest unless he names one; wait 10 minutes for an answer;
progress lines kept folded and the plan always stated first; redirect between steps with stop-and-restart after 3
minutes; while a build runs his messages go to Claude (with "Ask Dieter instead"); work-in-progress commits.

Since this plan was written, the `automerge` workflow (Dec 5) merges any open pull request as soon as its tests
pass. That changes two things:

- **A build's pull request is a draft until the build is finished.** Claude opens it with `gh pr create --draft`
  and runs `gh pr ready` only in its last step, once the request is done. Otherwise a work-in-progress commit (part
  5), a build waiting for his answer (part 4) or a stopped build would be merged half-done the moment its tests
  pass. A stopped or `asked` build leaves its pull request as a draft; the follow-up that finishes it marks it ready.
- **Most pull requests are merged within minutes**, so a follow-up ("now make it darker") usually comes after the
  merge. Part 2 then starts new work, but it still reads the notes and branch summary of the conversation's last
  piece of work (merged or not), so Claude knows what "it" is.
