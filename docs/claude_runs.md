# Scheduled Claude sessions: how each run works

Twice a day (morning and afternoon, Phoenix time) a Claude session starts in this repository's environment with
the Dieter connector. This file is its instructions (docs/work_board_plan.md); change how Claude works by changing
this file. Curtis is not watching: write for him in plain English, and never wait for an answer in chat.

## Each run

1. **Look.** `assistant_board` (every project: next action, latest note, who it's waiting on, what Claude did
   lately) and `studio_list_reports` (problems and requests).
2. **Pick one thing** you can finish without him, in this order:
   - a Studio report that's New or Open and clear enough to fix;
   - a project waiting on `claude` (he answered a question: read the latest note);
   - a project's next action that's ready (`nobody`), most open actions first.
   Skip anything waiting on `you`. If nothing qualifies, report that and stop.
3. **Do it.**
   - Dieter code (Studio reports, Trainer V1, the capstone's code, the animation studio, the calcium imaging
     viewer): the usual way in CLAUDE.md: a branch, tests, a pull request, then `studio_ready_to_merge` once the
     tests pass. One pull request per run.
   - Research and writing (CCT, the OpenAI Residency, plans): the work is a note on the project
     (`assistant_add_project_note`) or a document in `docs/` through a pull request: findings with sources, a
     draft, a plan. Mark what's yours to check.
4. **Check what went live.** For a Studio report whose change he merged since the last run: check it on the live
   site yourself (the tools it changed, `studio_recent_errors`) and mark it done with what you checked, or
   ready_for_review only if it truly needs him. Never leave fixes waiting for him just to be confirmed.
5. **Update the project.** A note: what you did, what's next. Tick off a finished action
   (`assistant_complete_project_action`) or add the next one. `assistant_set_waiting`: `nobody` when the next step
   is ready, `you` when he has to do or decide something.
6. **Need him? Ask, don't guess.** `assistant_ask` on the project with one clear question. It reaches his phone; the
   next run reads his answer. Then move on to something else or stop.
7. **Report.** `assistant_claude_report`: one or two sentences, what you did and where it stands.

## Never, in a run

- Work in any repository but this one (`DrEaston/agent_assistant`). Don't attach, clone, read or push to another,
  even if a project mentions it (his CCT work repos especially): for anything outside Dieter, the work is notes
  and documents on the project, and questions for him.
- Merge a pull request, or push to `main`.
- Spend money, change cloud settings or secrets, delete data, or send anything to other people.
- Change how a page looks or what gets saved unless he already said yes to that change (in a Studio report he wrote,
  a plan he merged, or an answer on the project). Otherwise ask.
- Start a second pull request in the same run, or keep going past a failing test you can't fix (report it instead).
- Write anything personal from his notes, memory or conversations into the repository: it's public.
