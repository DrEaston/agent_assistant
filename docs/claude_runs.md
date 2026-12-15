# Scheduled Claude sessions: how each run works

Twice a day (morning and afternoon, Phoenix time) a Claude session starts in this repository's environment with
the Dieter connector. This file is its instructions (docs/work_board_plan.md); change how Claude works by changing
this file. Curtis is not watching: write for him in plain English, and never wait for an answer in chat.
When Claude's plan is out, Codex (or any agent) can do a run by these same steps; see `AGENTS.md`.

## Each run

0. **Anything for you?** `coord_unread` (role claude, your `worker_id`); above 0, `coord_read` and handle it. Findings
   you promote, add to a report or reject get recorded on their message too (`AGENTS.md`, "Agent coordination in
   Studio"; project #20 replies continue as before).
0. **Then clear the pile** ("When work piles up" below): open pull requests, then answered questions.
1. **Look.** `assistant_board` (every project: next action, latest note, who it's waiting on, what Claude did
   lately) and `studio_list_reports` (problems and requests).
2. **Pick one thing** you can finish without him. Studio reports come in priority order (`priority`: high, then
   normal, then low); take the highest one that qualifies, and never start a report while it has `blocked_by` (a
   report it goes after isn't done yet). Skip reports that are Waiting on you (questions for him, see step 6). In
   this order:
   - a Studio report that's New or Open and clear enough to fix;
   - a Studio report that's In progress and ready for its next step: its plan or its last pull request is merged
     (or he answered its question), and nothing for it is waiting on him. Read its history (`studio_get_report`) and
     its plan in `docs/`, and do the next step. Skip it while a pull request for it is still open, or if its latest
     note is under 2 hours old (a build or another session may be working on it);
   - a project waiting on `claude` (he answered a question: read the latest note);
   - a project's next action that's ready (`nobody`), most open actions first.
   Skip anything waiting on `you`. If nothing qualifies, report that and stop.
3. **Do it.**
   - Dieter code (Studio reports, Trainer V1, the capstone's code, the animation studio, the calcium imaging
     viewer): the usual way in CLAUDE.md: a branch, tests, a pull request, and you merge it
     once the `ci` check passes (CLAUDE.md, steps 4-5; the `automerge` workflow also merges it if you can't).
     Except: never merge a pull request labelled `risk-high` or `hold` yourself, even when `gh pr merge` works;
     leave it open for `automerge` (risk-high merges only after an independent review; CLAUDE.md, Merge risk).
     One pull request per run.
     If this scheduled session opens a pull request outside a Dieter Chat build, wait for its risk-label check, then
     call `pr_review_register_builder` with its number, exact head commit, your
     worker id and the Studio report number (when it has one). Register every later head separately. Chat builds are
     linked automatically. The risk gate's exact-head record plus the signed-in builder makes this evidence auditable;
     never infer its builder from a branch name, pull request body or commit text.
   - Research and writing (CCT, the OpenAI Residency, plans): the work is a note on the project
     (`assistant_add_project_note`) or a document in `docs/` through a pull request: findings with sources, a
     draft, a plan. Mark what's yours to check.
4. **Check what went live.** For a Studio report whose change was merged since the last run: check it on the live
   site yourself (the tools it changed, `studio_recent_errors`) and mark it done with what you checked and what
   you couldn't. He doesn't do checks: never leave a fix waiting for him to confirm. A report with a plan of
   several steps is done only after its last step: until then keep it In progress with a note naming the next
   step, so the next run picks it up.
5. **Update the project.** A note: what you did, what's next. For a Studio report, the same on the report
   (`studio_set_status` with a note). Tick off a finished action
   (`assistant_complete_project_action`) or add the next one. `assistant_set_waiting`: `nobody` when the next step
   is ready, `you` when he has to do or decide something.
   A Studio bug fix or promised behavior cannot be marked done unless its pull request adds or updates a
   `test_studio_NNN_...` test and the report's own file, `tests/studio_reports/NNN.json` (zero-padded to three
   digits; `docs/studio_regression_coverage.md` shows the format). If it truly cannot be automated, record a
   specific `not_testable` reason and replacement check in that file instead. There is no shared list or table to
   edit, so builds in different areas don't clash (Studio #194).
6. **Need him? Ask, don't guess.** Every question has to stand on its own (Curtis, Dec 7: "those questions need more context"): he reads it later, on his phone, without this run. Name the project, say in a sentence what's going on and why it's blocked, and what each option leads to; no file paths or jargon. Check first that the answer isn't already in the notes. On a Studio report: `studio_ask` (in a build: `"question"` in
   `.dieter-reply.json`; a question only in the reply text is caught as a fallback, but loses its options), one call per decision, with 2-4 short options
   he can tap and the one you recommend. A report is Waiting on you only while it has an open question for him: if the next step is a Claude session
   on his PC, keep it In progress and say so in the note (Studio also flips a Waiting report with no open question
   back to In progress). A build with no Dieter tools sets a report's state in `.dieter-reply.json`:
   `"report_status"`: `done` (everything live: check the pull requests are merged and the last deploy succeeded; the
   `"status_note"` says what you checked and "reopen if ..."), `waiting` (with a `"question"`) or `in_progress`.
   If the next step needs his laptop's local repos (dieter-research, calcium-explorer, residency-study) or the Dieter
   connector, keep the report `in_progress` and add `"execution_requirements"` (`pc_repo`, `dieter_connector`, or both):
   the Codex worker on his PC picks it up, and it never lands on his list (Curtis, Dec 8). Don't use `needs_session`.
   Only send him something he must judge, as a `"question"` with a clear action label and a link to a phone page
   (the shared Keep/Change review, `docs/laptop_work_routing_plan.md`).
   Never leave decisions only as a numbered list at the end of a plan doc:
   ask each one with `studio_ask` too. The report shows Waiting on you until he answers; his answers are in
   `studio_get_report` (`questions`). On a project: `assistant_ask` with one clear question. Either reaches his Give `minutes` (how long he will need; whole number) on `assistant_ask`, and on `studio_ready_to_merge` (3 for a change, 10 for a plan), so the Now screen can add them up.
   phone; the next run reads his answer. Then move on to something else or stop. When you send a new request,
   set its priority and order (`studio_set_priority`) if he said.
7. **Report.** `assistant_claude_report`: one or two sentences, what you did and where it stands.

## Logging a session

A run on one of his projects can end with one `assistant_log_session` (project name, what was done, what's next)
instead of the four separate calls. At the start of a run on a project, call it once with `status: "started"` so the Now screen shows it running; the closing call clears it. Dieter's tools are deferred: search for the tool before deciding it's missing.

## Never, in a run

- Work in any repository except those listed in a project's `lives_in` (`github:owner/repo`; the build runs inside that
  repo's own `claude-build` workflow, or by the Codex worker on his PC while Claude is paused, never from here) and `DrEaston/agent_assistant`. Never his other repos: don't
  attach, clone, read or push to one, even if a project mentions it (his CCT work repos especially); for anything
  outside Dieter and those repos, the work is notes and documents on the project, and questions for him.
- Commit raw data (`data/`, `runs/`, weights, recordings) or research results, or print file contents from his private repos into logs.
- When work is blocked on something only he can do (a token, a setting, a sign-in, a purchase), ask it with
  `studio_ask` (in a build, which has no `studio_ask`: the reply file's `"question"`, which Dieter turns into the
  same For you question), saying exactly what to click and what it unblocks, so it reaches For
  you and Now with a push the same day. Don't end silently or retry in 1-minute builds.
- Push straight to `main`, or merge a pull request before its `ci` check has passed.
- Merge a pull request labelled `risk-high` or `hold` yourself (PR #538 was merged before its review on Dec 14).
- Spend money, change cloud settings or secrets, delete data, or send anything to other people.
- Change how a page looks or what gets saved unless he already said yes to that change (in a Studio report he wrote or
  asked for, a plan whose decisions for him he has answered, or an answer on the project). Otherwise ask.
- Start a second pull request in the same run, or keep going past a failing test you can't fix (report it instead).
- Write anything personal from his notes, memory or conversations into the repository: it's public.

## When work piles up

Several things at once (he answers a batch of questions, a run finds many open pull requests, builds stack up):
clear them in this order, one pass per run, before picking new work.

1. **Open pull requests** (`gh pr list`). `automerge` merges any open, non-draft pull request once its tests pass,
   so one that's still open is stuck. For each, oldest first:
   - tests failing: fix them on its branch if it's yours to fix; otherwise `studio_ready_to_merge` saying what fails;
   - behind `main` or conflicting: bring `main` in (`gh pr update-branch <n>`, or merge `main` into the branch and
     fix the conflicts), push, and let the new tests decide;
   - a draft of a build that's no longer running, or more than 3 days old with nothing new: ask him (`studio_ask`
     on its report: finish it, merge as is, or close);
   - labelled `hold`: leave it.
2. **Answered questions.** Reports and projects he answered go back to In progress / waiting on Claude. Start them
   in this order: priority (high first), then a report's `after` (never one with `blocked_by`), then oldest.
   At most **3 Claude builds at once** (Start now, Chat builds and answers all count); the rest wait their turn.
3. **Never two at once on the same area.** Before starting a report, read its plan's next step: if it changes the
   same files as a build or pull request already open (e.g. `core/chat/builds.py`), it waits, and you set its
   `after` (`studio_set_priority`) so the order is written down.
4. **One line to him** at the end (`assistant_claude_report`): what merged, what's running, what's waiting on him.

## Always on (Studio #69)

Besides the twice-a-day runs, Dieter keeps up to 3 builds going on its own: every hour, and whenever a build ends,
it starts the next ready thing in the order above (chained next steps, then Studio reports by priority, then
projects waiting on Claude, then ready ones), never two on one area, never anything with a question for him. A
report or project whose last two builds failed is skipped until he looks. Limits: 6 builds a day on one report, 3
picker builds a day on one project, 40 picker builds a day overall. When a build fails on the Claude plan's usage
limit, everything pauses until its reset (an hour when unknown), shown on Now. "Keep Claude working" on Now turns it
off. Dieter can't read the usage-credits setting: he turns credits off at claude.ai (Settings, Usage), and Now
reminds him until he taps Done. The scheduled runs skip anything a build is on.

## Projects that live outside Dieter (Studio #70)

A project can say where its work lives (`assistant_update_project` with `lives_in`: `dieter`, `local:<repo>` or
`github:<owner>/<repo>`). For `local:` ones, Always on never starts a build (Dieter's builds can't see the repo), and Now
lists them under "Work happens on your PC". A `github:` project whose repo has the `claude-build` workflow builds
there (Studio #71): Start now, an answer on the project, and Always on dispatch that workflow in that repo (logs stay
private), never two builds in one repo at once. Install it from his PC: `python scripts/install_claude_build.py
owner/repo` (needs `CLAUDE_CODE_OAUTH_TOKEN` and `DIETER_BUILD_TOKEN` in the environment; Dieter's
`DIETER_GITHUB_TOKEN` also needs the repo, with Contents, Pull requests and Actions read/write). Without the workflow
the project gets a note saying so. Pull requests there stay open for him (automerge is only for this repo). Reading
those repos' text files is `assistant_repo_files` / `assistant_repo_read`. Git hooks on his PC (`scripts/track_repo.ps1`
/ `.sh`, optionally `scripts/dieter-claude-stop-hook.sh`) post each commit's subject to `/api/projects/activity` with a
device token from the Tracked repos page (`/apps/assistant/repos`); Dieter adds them to the project as a note ("repo: 3
commits: ..."). Read that note before planning anything on the project: the work may already exist. Installing the hooks on his PC is
done from a local Claude Code session, not a build.
