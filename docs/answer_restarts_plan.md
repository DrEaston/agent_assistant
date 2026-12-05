# Answers that restart work: Claude picks a project up the minute he answers

Curtis (Studio #61, Dec 4, 2026): keep all his projects moving at the same time, like parallel work trees, and ask
for his time during the day. Today, when a scheduled Claude run asks him something on a project (`assistant_ask`)
and he answers, nothing happens until the next twice-a-day run, so a project can sit for hours over a ten-second
answer. Related: #55 (Dieter as a personal AI framework), #56 (the work board, docs/work_board_plan.md), #63 (build
follow-ups and an easier start).

## Intake

**Part of what's there**, no new app: the questions and answers are Assistant's (`apps/assistant/board.py`), and the
builds are the Chat page's `claude-chat` builds (`core/chat/builds.py`, `.github/workflows/claude-chat.yml`), which
work since Dec 4. This plan joins the two: an answer on a project starts a build for that project.

## What he'll see

- He taps a question on For you or the Board ("CCT: which dataset first?") and answers it in Ask Dieter, as now.
  Dieter says "Saved. Claude's starting on it now."
- Within a minute or two the project's panel on the Board says **Claude's working on it now**, with a link to follow
  it (the build's conversation in Chat).
- Later, on that project, without waiting for the scheduled run: a note on what Claude did, and one of
  - a pull request in For you, ready to merge (a Dieter change), or
  - a new question for him, with a push (it needed him again), or
  - "ready to pick up" with the next action (it finished a step and there's more).
- Answering on three projects starts three builds, running side by side. Answering twice on the same project while
  Claude is still on it doesn't start a second one: the second answer waits and goes to Claude when the first
  build finishes.
- Each project gets one conversation in Chat ("Project: CCT"), where every build on it replies. He can read it, or
  type there to steer Claude, like any build conversation.

## How it works

1. **The answer.** `assistant_answer` (Ask Dieter, or a Claude chat through the connector) saves his answer on the
   project as now, then asks Dieter to start a project build.
2. **Checks before starting** (any "no" means no build, and the project waits on Claude as today, so the scheduled
   run still picks it up):
   - Restricted memories are unlocked in that chat (`memory_store.UNLOCKED`): nothing from an unlocked chat leaves
     Dieter, the same rule as Chat builds.
   - Builds aren't set up (`DIETER_GITHUB_TOKEN`, `DIETER_BUILD_TOKEN`).
   - A build for this project is already starting or working: the answer is queued on it instead (step 5 below).
   - More than the limit of builds are running at once across all projects (see decisions): queued, oldest first.
3. **The build.** A row in `dieter_chat_builds` like any Chat build, with a new `project_id` column (additive), in
   the project's own conversation. GitHub gets only the build number, as now: the repository and its Actions pages
   are public, so no project name, question or answer goes in the workflow's inputs, branch names or logs.
4. **The run.** The workflow reads the build from Dieter with the build token. For a project build, Dieter sends
   the project (description, open actions, latest notes, Claude's question and his answer) instead of a chat
   request. The prompt tells Claude to work that one project the way docs/claude_runs.md says (steps 3 to 6, and
   all of "Never, in a run"): one pull request at most, never push to main, ask instead of guessing. Its pull
   request merges itself once its tests pass (the `automerge` workflow), and is a draft until the build is finished
   (docs/build_followups_plan.md, "Decided").
5. **The answer back.** Claude writes its reply file as now, plus what to do to the project: a note, a next action
   to add or tick off, who it's waiting on, or a new question. Dieter applies them itself (a note, `ask` with a
   push, `set_waiting`, a Claude report on the board), so the workflow needs no extra access to his data. A pull
   request whose tests pass is merged by `automerge`; only one whose tests fail and that Claude can't fix goes to
   For you (`studio_ready_to_merge`, saying what fails).
6. **Queued answers.** When a project's build replies and an answer arrived while it was running, Dieter starts
   one follow-up build with the queued answers. This should be the same "continue a build" step #63 is planning
   for Chat builds (a follow-up that picks up the earlier build's branch and conversation); this plan uses it
   rather than making a second one.
7. **No double work.** While a project build is running, the Board shows it and the scheduled runs skip that
   project (a line in docs/claude_runs.md). A build that never reports back (two hours, as for Chat builds) is
   dropped and the project goes back to waiting on Claude.

## Steps

1. **Project builds in Dieter**: `project_id` on builds, one conversation per project, the start checks
   (unlocked, set up, already running, limit), and `assistant_answer` starting one. Tests with a fake dispatch: an
   answer starts a build; a second answer while it runs queues; an unlocked answer starts nothing.
2. **The run**: what Dieter sends a project build, the workflow prompt's project part, and the reply's project
   actions (note, next action, waiting on, question) applied in Dieter. Tests for each action.
3. **The Board**: "Claude's working on it now" on the panel with a link to the conversation; the scheduled runs skip
   a project with a build running (docs/claude_runs.md).
4. **Queued answers** go out as a follow-up when the build finishes, on #63's continue step (after #63's plan is
   merged, so the two agree).

5. **Chaining: finished steps start the next one** (Curtis, Dec 5: "add chaining to 61"). Today a build does one
   step of a plan and stops; the next step waits for a scheduled run or for him to press Start now, so a backlog
   takes days. Instead, when a build's pull request for a Studio report merges (Dieter sees it when the reply
   arrives or on its merged/closed check), and the report isn't done:
   - Dieter queues that report's next step as a new build (the same `studio_start_now` path), in the shared queue:
     at most 3 builds at once, priority then `after` then oldest, never one with `blocked_by`, never two on the
     same area;
   - it doesn't chain when the build's reply says it asked him something, needs him, or the plan's next step
     depends on a decision he hasn't answered (the report shows Waiting on you; his answer restarts it, step 1);
   - it doesn't chain after a build that failed, was stopped, or whose tests failed, and never more than 6 chained
     builds per report per day (a guard against loops; a report that hits it shows on Now as "paused: daily limit");
   - the build's prompt says: do the next step of the plan, and if no steps are left, check it live and mark the
     report done (docs/claude_runs.md step 4).
   Projects (not Studio reports) chain the same way once a project build ends with "ready to pick up" and a next
   action that needs no answer from him.
   Tests: a merged step queues the next; a question, a failure or the daily limit stops the chain; the queue's
   limit of 3 and `blocked_by` still hold.

## Later (sketched only, not in this plan's build)

- **A "Now" screen**: what's running, what's waiting on him and roughly how many minutes of his time each needs
  (Claude says, when it asks), ordered by what unblocks the most. Built from the Board and For you; it may simply
  become the Board's top section.
- **Asks for his time**: a few pushes a day from that list, like "3 things need you, about 10 min", at times he
  picks, never more than he sets.

Each gets its own short plan when it's next.

## Decisions for Curtis

- **Start at once on every answer**, or only when he taps "Start Claude" after answering? Recommended: at once,
  which is what #61 asks for.
- **How many builds at once**, across all projects: recommended **3**, the rest queued. They run on his Claude
  subscription, and several long builds at once could hit its usage limits; GitHub doesn't charge for this public
  repository's runs.
- **One conversation per project in Chat** (recommended: one place to read and steer each project's work), or
  builds with no conversation, only notes on the project?
- **Answers given while unlocked**: recommended no build, and the project waits on Claude for the scheduled run, as
  today. (Or: wait for him to tap Start after he locks again; that would come with #63's easier start.)
- **Research projects** (CCT, the residency): the same builds, whose work is notes and documents in `docs/`
  through a pull request, never another repository (docs/claude_runs.md). Recommended: yes, all active projects.

## Decided (Curtis, Dec 5)

All five went the recommended way: start at once on every answer; **3 builds at once**, the rest queued; one
conversation per project in Chat; an answer given while unlocked starts no build (the scheduled run picks it up);
research projects get builds too (notes and documents in Dieter only).

Added after the audit (Dec 5):

- **Studio questions restart work too, not only project questions.** On Dec 5 he answered 21 Studio questions
  (#61-#64) and the reports went back to In progress, then waited for the next scheduled run. Once the last open
  question on a report is answered, Dieter starts that report the way Start now does (`studio_start_now`), with the
  same checks (unlocked, set up, already running, the limit of 3, and the report's `blocked_by`). Step 1 builds
  this alongside project answers.
- **The limit of 3 counts every Claude build**: Chat builds, Start now, project and report answers. One queue,
  ordered by priority, then `after`, then oldest (docs/claude_runs.md, "When work piles up").
- **Two builds never change the same area at once.** A report whose plan touches the same files as a running build
  waits in the queue (for example #61 and #63 both change `core/chat/builds.py`, which is why #61 goes after #63).
