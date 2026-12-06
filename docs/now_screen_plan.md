# The Now screen: what's running, what needs him, how long

Studio request #64 (Dec 5, 2026). One screen that organizes all his parallel work in Dieter, so the agent keeps
every project moving and asks for his time during the day:

- **what's running right now**: builds and Claude sessions, each with its latest progress line;
- **what's waiting on him**: questions, plans and pull requests to merge, each with roughly how many minutes it
  needs, ordered so the item that unblocks the most comes first;
- **one tap per item**: Answer, Merge, Start now, Stop;
- later, **a few pushes a day** built from the same list ("3 things need you, about 10 min").

It builds on the work board (#56, `docs/work_board_plan.md`), For you (`docs/notifications_plan.md`), the Start now
button on Studio reports (#121), answers that restart work (#61, `docs/answer_restarts_plan.md`) and build
follow-ups, progress lines and Stop (#63, `docs/build_followups_plan.md`). It shows their output, so most of it is
built after #61 and #63; the first step works with what's live today.

**Intake:** part of something that exists: Assistant's Board (`apps/assistant/`). No new app, no new tile, no new
tables (two additive columns, below). The Now list is the Board's view of three things that already exist: Chat's
builds (`core/chat/builds.py`), For you (`core/notify`) and the Board's projects (`apps/assistant/board.py`).

## What he'll see

On his phone, `/apps/assistant/now` (and the same list as the top of the Board, see decisions):

> **Needs you · 4 things, about 10 min**
> 1. **Trainer V1** asks: warning line on the Log page when Strava stops? · *1 min* · unblocks 3 steps
>    [Yes] [No] [Answer…]
> 2. **Ready to merge:** plan for the Now screen (#123) · *5 min, a plan to read* · unblocks 4 steps
>    [Open pull request] [Merge]
> 3. **Recovery check-in:** how are you recovering from yesterday's workout? · *1 min* [Answer…]
> 4. **Ready to merge:** a darker list page (#124) · *3 min* [Open pull request]
>
> **Running · 2**
> - **Studio #63** (Build from chat) · working 6 min · *"Plan: progress lines first, then questions."* [Stop]
> - **Project: Capstone** · starting · [Stop]
>
> **Ready to start · 3**
> - **Studio #64** Now screen · New [Start now]
> - **Animation studio**: build the frame library · [Start now]

- **Answer in place.** A question opens a small answer box (with the question's choices as buttons when Claude gave
  some). Sending saves the answer on the project, exactly as Ask Dieter does now, and with #61 starts Claude on it at
  once; the item moves from *Needs you* to *Running*.
- **Merge** opens the pull request on GitHub (where his merge button is). Dieter doesn't merge for him: that stays
  his tap on GitHub, or a "merge it" in a Claude chat.
- **Start now** does what the Studio report's button does (#121): one build for that report or project, in its own
  conversation. It's only shown when builds are set up and nothing for that item is already running.
- **Stop** stops the build (#63 part 5); until that is built, the row links to the build's conversation instead.
- The page checks for changes every 30 seconds while it's open (no reload), like the Chat page.
- Nothing waiting: "Nothing needs you right now" and what's running.

## Where each part comes from

| Section | Comes from | Today | After #61 / #63 |
| --- | --- | --- | --- |
| Running | `dieter_chat_builds` with status starting or working, newest first: chat builds, Studio Start now builds, project builds | status and how long ("working 6 min") | plus the latest progress line (#63 part 3) and Stop (#63 part 5) |
| Needs you | For you (`core/notify`: questions on projects, ready to merge, recovery check-ins, Logbook and Media approvals, to-dos due) and Board projects waiting on him | yes | answering restarts work (#61) |
| Ready to start | Studio reports New or Open, and projects waiting on nobody with an open next action | yes | Start now on projects needs #61's project builds |

Scheduled Claude sessions don't have a live status (they run as Claude scheduled tasks, not as Dieter builds), so
*Running* shows "Claude's scheduled session reported 2 h ago" from the Board's run reports rather than a live row.

## Minutes: how long each needs

Claude says, when it asks. Two optional, additive fields:

- `assistant_ask` gets `minutes` (a whole number), saved in a new `minutes` column on `assistant_board` (default
  empty).
- `studio_ready_to_merge` gets `minutes` and `kind` (`change` or `plan`), saved in a new `minutes` column on
  `dieter_notifications` (default empty).

When Claude doesn't say, Dieter uses a default for the kind of item:

| Item | Default |
| --- | --- |
| A question with buttons, a recovery check-in, a Logbook or Media approval | 1 min |
| A question without buttons | 2 min |
| A code change to merge (open the preview, try it, merge) | 3 min |
| A plan to merge (read it, answer its decisions) | 10 min |
| A to-do | not estimated (it's his own work, not a hand-off) |

The header adds them up ("4 things, about 10 min"). They're estimates and say so ("about").

## Order: what unblocks the most

A plain, explainable rule rather than a model's judgement, so the order never surprises him:

1. **Unblocks**: how much work is held up behind the item:
   - a question on a project: that project's open next actions (each one is work Claude can't start);
   - a pull request: 1, plus the steps of its plan that wait on it when Claude says so (`studio_ready_to_merge`
     gets an optional `unblocks`, e.g. "4 steps");
   - a Studio report waiting on him: 1;
   - recovery check-ins, approvals and to-dos: 0 (nothing of Claude's waits on them).
2. Ties: **fewest minutes first**, so quick taps clear first.
3. Then **oldest first**.

Each item shows its "unblocks N" so he can see why it's where it is.

## How it's made

- `apps/assistant/now.py`: `now_list(user_id)` builds the three sections from `core.chat.builds` (running),
  `core.notify` (For you) and the Board's projects; ordering and minutes defaults live here and are unit-tested.
  It doesn't import Studio's folder (`apps/issues/`; app folders don't import each other). For you only has a
  count of Studio reports ("3 reports waiting"), so `core/notify` gets a second small registry next to
  `add_source`: `add_startable(app, fn)`, where an app lists the things Claude could start on (id, title, status,
  the address its Start now posts to). Studio registers its New and Open reports; Start now posts to Studio's
  existing `/apps/issues/<id>/start`. Assistant's own projects are read directly.
- `apps/assistant/templates/assistant_now.html`: shared classes and macros only (`core/ui`), so it follows light
  and dark like every new page. Anything missing (a "minutes" chip, a compact action row) goes into `core/ui`.
- `GET /apps/assistant/now` (the page), `GET /apps/assistant/now/api` (the list as data, for the page's 30-second
  check and for Claude), `POST /apps/assistant/now/answer` (the same path as `assistant_answer`).
- The connector's `assistant_board` gains the Now list, so Claude chats and scheduled sessions see the same order
  he does.

Privacy: nothing new leaves Dieter. The page is his alone (signed in); the workflow inputs stay a build number; no
project names or questions go to GitHub.

## Later: asks for his time

A few pushes a day from the same list, like "3 things need you, about 10 min", tapping through to the Now screen.
They use the hourly clock that already runs (`core/notify` ticks): at each of his chosen times, if anything needs
him, one push with the count and the minutes. Skipped when nothing is waiting, when the list hasn't changed since
the last one, and in quiet hours (9 pm to 7 am). This step waits for his answer on how many and when.

## Steps

1. **The Now page with what's live today**: running builds (status and time), Needs you from For you and the Board
   in the unblocks order with default minutes, Ready to start with Start now for Studio reports, Answer in place,
   Merge links. One pull request. It only reads existing data and uses existing actions.
2. **Minutes and unblocks from Claude**: the optional `minutes`, `kind` and `unblocks` on `assistant_ask` and
   `studio_ready_to_merge` (two additive columns), and `docs/claude_runs.md` asks Claude to fill them in. One pull
   request.
3. **After #61 and #63**: Start now on projects, progress lines on running rows, Stop. One pull request, once those
   are built.
4. **Asks for his time**: the pushes, at the times he picks.

## Decisions for Curtis

1. **Its own page, the top of the Board, or both?** Recommended: both: `/apps/assistant/now` for the phone, and the
   same list as the Board's top section (the kitchen screen gets it too).
2. **Build step 1 now**, before #61 and #63 (it works with what's live, and the later parts slot in), or wait for
   both as the request says? Recommended: step 1 now.
3. **Order by "unblocks the most", then quickest** (the rule above). OK, or quickest first?
4. **Minutes**: Claude estimates when it asks, with the defaults above when it doesn't. OK?
5. **Asks for his time** (step 4): how many pushes a day, and at what times? Suggested: up to 3, at 9:00, 12:30 and
   17:30 Phoenix time, only when something needs him and the list changed since the last one.

## Decided (Curtis, Dec 5)

- **Where:** both, its own page and the top of the Board.
- **When:** build step 1 now with what's live; it no longer waits for #61 and #63 (their parts show up as they land).
- **Order: priority, then quickest** (not "unblocks the most"; reports now have a priority, so it leads).
- **Minutes:** Claude estimates when it asks; defaults otherwise.
- **Pushes:** up to 3 a day, at 9:00, 12:30 and 17:30 Phoenix time, only when something needs him and the list
  changed since the last push.
- Since `automerge` (Dec 5), "pull requests to merge" are rare: the Needs you list shows only ones whose tests failed
  or that are on hold (label `hold`), and Running shows open draft pull requests of running builds.

## Built so far

- Step 1 (Now page), step 2 (minutes from Claude), and the top of the Board (Dec 5): the Board shows a "Now"
  block (the first 3 things that need him and the first 3 running builds, with the total minutes) linking to the
  Now page. The kitchen screen keeps its plain For you list.
- Waiting on #63 steps 3-5 (progress lines, Stop) and #61: progress lines, Stop and Start now on projects.
- The daily pushes (step 4, Dec 5): `apps/assistant/now.py` `push_digest`, run by the hourly clock; each slot goes at
  the first tick at or after its time (12:30 goes at 1 pm), once a day, only when something needs him and the list
  changed since the last push. Remembered in `dieter_push_digests` (additive).
- Open pull requests (Dec 5): every open pull request in the repository, read from GitHub with `DIETER_GITHUB_TOKEN`
  (cached a minute, `core/chat/builds.py` `open_pull_requests`), listed on Now and as the first 3 in the Board's Now
  block. If the token can't read pull requests (it needs "Pull requests: read"), the section is left out.
- Claude sessions (Dec 6): `assistant_log_session` with `status: "started"` shows "Claude session: <project>" under
  Running on Now (table `assistant_claude_sessions`, additive); the finishing call clears it, and a session that never
  finishes drops off after 3 hours.
