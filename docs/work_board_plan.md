# Work board, and Claude that keeps moving

Curtis (Dec 3, 2026; Studio #56): an app that tracks everything he's working on, open on the kitchen screen as a
window of panels that prompt him to continue. And Claude should finish projects more on its own, with a better way
of prompting it so work keeps moving between his visits.

## Intake

**Part of Assistant** (`apps/assistant/`): his projects, their notes and next actions already live there (CCT, the
capstone, Trainer V1, the residency, the animation studio, the calcium imaging viewer). The board is a new way to
look at them, plus what's waiting on him (core/notify) and what Claude is doing. (A separate app would copy the
projects or reach into Assistant's folder, which apps don't do.)

## The board (`/apps/assistant/board`)

- **A panel per active project**: its name, where it stands (the latest note), the next action, and who it's
  waiting on: **you** (a decision, a merge, something only he can do), **Claude** (in the queue, or being worked
  on now), or **nobody** (ready to pick up). Panels waiting on him come first and stand out.
- **Tap a panel to continue**: a question opens Ask Dieter with it already asked; a merge opens the pull request;
  anything else opens the project.
- **A strip for For you** (recovery check-ins, reports to check), and **"Claude is on ..."** with the last time a
  Claude session reported in.
- **Kitchen mode**: big type, dark, refreshes itself every few minutes, no dock; works with the kitchen PC helper
  (docs/kitchen_pc_plan.md): sleeps with the screen, wakes on the webcam.

## Claude that keeps moving

**Scheduled Claude sessions** (Claude's scheduled tasks, in this repository's environment), each run:

1. Reads the board: Studio reports open, and each active project's next action and latest note.
2. Picks the first thing it can do without him, in his order: fixes before features, waiting-on-Claude before new.
3. Works it the usual way (CLAUDE.md): a branch, tests, a pull request, `studio_ready_to_merge`.
4. Reports on the project as a note: what it did, what's next, what it's waiting on.
5. **When it needs him**, it doesn't guess: it posts the question to For you (a new `assistant_ask` tool), with a
   push, and marks the project waiting on him. His answer (in Ask Dieter, from the card) goes back on the
   project, and the next run picks it up.

**Limits, every run**: merges only once the tests pass (Dec 4), never spends money or deletes data, never changes how a page looks without his
OK on that change, never touches secrets or cloud settings, and stops after one pull request. Anything like that
becomes a question on the board.

## What it's made of

- `apps/assistant/board.py` and `templates/assistant_board.html`: the page, built from Assistant's projects,
  `core/notify`, and two additive columns on projects (`waiting_on`, `waiting_note`).
- Connector tools: `assistant_ask` (a question for him, on a project, with a push), `assistant_set_waiting`
  (who a project waits on), and `assistant_board` (the board as data, for the scheduled sessions).
- The scheduled task: its prompt lives in `docs/claude_runs.md`, so changing how Claude works is a change to that
  file.

## Decisions (Curtis, Dec 3)

- A Board page in Assistant.
- Scheduled Claude sessions twice a day (morning and afternoon).
- All his projects, not only Dieter: for research and writing (CCT, the residency) the work is notes and documents
  on the project, not code; the same limits apply.

## Steps

1. The board page and kitchen mode, from the projects and For you.
2. Waiting-on, `assistant_ask` and the answer flowing back to the project.
3. The scheduled Claude sessions, twice a day, and their prompt.
