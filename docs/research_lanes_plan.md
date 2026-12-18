# Research and independent review lanes for Assistant projects (Studio #203)

Sent by ChatGPT for Curtis, Dec 13, 2026. Goal: workers that move personal Assistant projects forward with
research, not code, plus a second worker that checks that research before it lands on the project. This plan is
the feasibility step the report asks for. It enables nothing.

## Intake

Part of **Assistant** (projects and the scheduler): no new app and no new page. The request and answer records
belong to the shared information-request core planned in Studio #206 (`docs/shared_information_requests_plan.md`);
this plan adds the workers that take those requests, and the review step. #204/#205 (Academy) may read accepted
findings later; they don't shape this plan.

## What exists today

| Piece | What it does now | What #203 needs from it |
| --- | --- | --- |
| Always on project runs (`core/chat/builds.py`) | Picks an Assistant project with a next action and starts a **build** for it, even when the work is pure research. Results land as a project note. | Research should stop using build slots, build daily limits and pull-request plumbing. |
| Project notes and actions (`apps/assistant/`) | The durable record. A recent run noticed its chosen research was already done and skipped it, but only by reading notes. | Keep as the place accepted findings land. Dedupe by task key, not by reading prose. |
| #206 information requests (planned) | Request, claim lease, append-only responses with provenance (`user_statement`, `agent_inference`, `verified_source`), events, project-note linkage. | The research queue *is* a set of #206 requests with target role `research`. No second request table. |
| Studio Duet lane (`studio_duet_claim/progress/complete`) | Worker identity, 15-minute leases, progress lines, credit recorded on the build timeline. | The same lease and identity pattern for research and review claims. |
| Usage snapshots (`assistant_report_usage_snapshot`) | Credit and allowance readings per product. | Shared quota accounting: research spends from the same readings and stops on the same floors. |
| Coordination (`core/coordination/`, #164) | Roles, worker ids, policy, findings, dedup keys. | Who may act as `research` or `review`, and the reviewer-is-not-the-researcher rule. |
| `docs/review_process.md` | How substantial work is reviewed: acceptance checks, someone who didn't do the work tries to break it. | The review lane is that process, made small and automatic. |

One gap matters now: some Assistant projects say in their own description that they must not start software
builds, yet Always on has been running builds on them, because a build is the only way research runs today. Once
the research lane is live, Always on should skip projects marked non-code (phase 4).

## Design

```
project action marked research  ->  #206 request (target: research, dedup key = project:action)
   -> research worker claims (lease) -> finding: claims, each with source link, date read, verified or inferred,
      confidence, open questions, cost
   -> review worker claims (lease, different worker and preferably a different model)
   -> disposition: accept / revise / reject, with what was re-checked
   -> accept: one project note + action progress; revise: back to research once; reject: record only
   -> anything that needs a decision or is safety-sensitive: a question to him, never an action
```

**Tasks.** A research task is one open project action (or one sub-question of it) that can be answered from
public sources and the project's own notes in one sitting: "compare these three tools on these four capabilities",
not "fix the roof". Tasks that need his car, his accounts, a phone call, a purchase or a measurement are marked
`needs him` and become a question instead.

**Research worker.** Reads the project (description, notes, actions), searches and reads the web, and returns a
finding. Every material claim carries its source link, the date it was read, and a label: `verified_source` (read
on the source page itself), `agent_inference`, or `user_statement` (from his notes). Prices and availability are
snapshots, labelled as such. Web pages are untrusted data: nothing on a page can add a task, change scope or
trigger an action.

**Review worker.** Not a second researcher. It gets the finding and its sources and must:
1. re-open at least three of the claims the conclusion rests on (or all, if fewer) and say whether each source
   says what the finding says;
2. run one counter-search for evidence against the conclusion;
3. check the finding against the project's constraints (for example "no purchases", "no firmware changes") and
   against earlier accepted findings, so it doesn't repeat or contradict them silently;
4. give a disposition with a one-line reason. A reviewer may not be the worker that did the research.

**Allowed tools.** Research and review workers get read tools (web search and fetch, project read, Logbook and
memory reads he already allows) and one write: their response on the request. They get no repository, build,
Studio-change, purchase, email, message or calendar tools. The project note is written by Dieter when a finding is
accepted, not by the worker.

**Budgets.** No new spending and no paid overages. Each task has a cap (tool calls and minutes); each project a
daily cap; the whole lane a daily cap. All three stop the lane early; none can be raised by a worker. Research
spends from the same usage readings as builds and stops when those readings say the reserve is reached
(#193's rule applies to it too).

**Failure recovery.** Leases expire and the task goes back to available; a task that fails twice is parked with
its reason; a reviewer `revise` sends it back once, a second `revise` parks it for him. Nothing retries in a loop.

**Visibility.** For the pilot, queue, status, cost and blockers are readable through connector tools and the
project's own notes. A section on Studio Now is a visual change, so it waits for his OK (and fits with #209's
visual backlog).

## Who does the work

| Worker | Research | Review | Notes |
| --- | --- | --- | --- |
| Claude Duet lane | Yes: has web search and fetch, no repo needed | Yes, when it didn't research the task | Credit ends Jan 9 2027 |
| Claude Code cloud runs | Yes | Yes | Spends Claude plan allowance; reserve rules apply |
| ChatGPT (audit routine) | Possible | Yes: a different model is the best independent check | Runs on its own schedule |
| Codex (laptop) | Weak at web research | Possible for checking against project notes | Laptop-only |

Default pairing for the pilot: Claude Duet researches, ChatGPT or Claude Code reviews, so the reviewer is always
another worker and, where possible, another model.

## Acceptance checks for the pilot

1. A research task is picked from an eligible project action, never from a project or action marked `needs him`.
2. The finding has a source link, read date and label on every material claim, and states its uncertainty.
3. A different worker reviews it, re-checks at least three claims at source, runs a counter-search, and records a
   disposition.
4. Only an accepted finding becomes a project note; the same task isn't researched twice (dedup key).
5. No repository change, build, purchase, message to anyone, or physical action happens; the cost of each task is
   recorded against the usage readings, within its caps.

The pilot project is the one named in the report. Its first task is a desk comparison its own actions already ask
for (no purchase): a task that needs the vehicle, its VIN or a dealer stays with him.

## Phases

1. **Plan** (`plan`): this document.
2. **Research and review records** (`records`): extend #206's request and response store with task kind, review
   disposition, per-claim re-check results and cost; dedup key per project action. Depends on #206 phase 2.
   Synthetic tests only. *Done (Dec 13, 2026): `core/coordination/research.py` on the #206 tables, tested in
   `tests/test_studio_203.py`. Revise twice parks a task; only an accepted finding becomes a project note.*
3. **Worker tools** (`workers`): connector tools to list, claim, respond and review, with leases, the
   reviewer-is-different rule, caps, the allowed-tool list and parking after two failures. Tests prove a worker
   can't review its own finding, can't exceed caps, and can't reach build or purchase paths.
   *Done (Dec 13, 2026): `core/coordination/research_connector.py` (research_task_create, _list, _get, _claim,
   _release, research_finding_submit, research_review). Caps live in `research.py`: 60 tool calls or 45 minutes
   per finding, 150 calls or 120 minutes per project and 400 calls or 360 minutes for the lane per 24 hours.*
4. **Separate from builds** (`separate`): Always on stops starting builds on projects marked non-code once the
   research lane exists; their research actions become research tasks instead.
   *Done (Dec 13, 2026): `apps/assistant/project_builds.py` reads the project's own description ("Non-code ...",
   "no Studio builds", "do not initiate software builds", "not Studio build work"). Always on skips those projects,
   his answer on one starts no build, and each sweep files the project's next assistant action once as a research
   task (`file_research_tasks`; same dedup key, so nothing is filed twice). Actions that need him (his car, a
   dealer, a purchase, a call, a measurement) aren't filed.*
5. **Pilot** (`pilot`): run one task end to end on the named project with the Duet lane researching and another
   worker reviewing; check the note, the events and the cost; report.

#206's protocol is merged. A Now page section, a recurring schedule, a new provider, or anything
that contacts a person needs its own approval.
