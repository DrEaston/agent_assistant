# Dieter's own executive function: initiative that doesn't depend on the agent

Studio #81 (from ChatGPT for Curtis, Dec 7, 2026). Today, keeping a project moving depends on the agent's own
initiative: Claude is good at it, Codex much less so, and he has stopped relying on Codex takeover
(`docs/codex_fallback_plan.md`). Question: can Dieter supply that initiative itself, so any model can execute?

This is a **hypothesis to test**, not an assumed capability. It is part of the Dieter-owned AI roadmap
(`docs/local_model_plan.md`, Studio #60) and does not duplicate it: #60 is about which model answers and how a model
is trained and evaluated; this is about *what to do next* on a project. It reuses #60's ground rules (his data stays
his, nothing gets worse, measured not felt, reproducible) and its evaluation harness, and its stage 5 "routing" is
the same family of question. Automatic Codex fallback stays off unless he approves it.

## Intake

Part of **Assistant** (projects, scheduler): the project state, actions and builds already live there
(`apps/assistant/`, `apps/assistant/project_builds.py`). The decision log is shared storage (intake question 3) in
`core/executive/`, so Kitchen/Trainer projects can use it later. No new app.

## Design: the executive is separate from the executor

```
observe state -> propose candidate actions -> select one (with a short reason) -> check permissions
   -> execute (any model) -> record outcome and cost -> evaluate
```

- **Executor** is whichever agent runs the step (Claude Code, Codex, a local model). It never decides what is next.
- **Executive** is Dieter: explicit state, explicit rules, and a Claude-backed policy that ranks candidates. No model
  is trained from scratch.
- **Observed state** (per project, read-only): open actions, waiting_on, open questions, last note and its age, open
  and merged pull requests, last build result, time since anyone touched it, spend so far.
- **Candidate actions** come from rules first: run the next open action, answer-restart after his reply, retry a
  failed build, split a stalled action, write the missing note, ask him one question, do nothing.
- **Safe vs. blocked.** Each candidate is labelled `safe` (inside the project, reversible, bounded) or `needs him`
  (spends money, deletes data, changes how a page looks, touches secrets, build system, another repository). `needs
  him` candidates become one question in his For you list, never an action. A blocker is only a blocker if it is
  on this list or an open question; everything else the executive keeps moving.
- **Bounds.** At most N steps and a cost cap per project per day, a stop condition on every step (tests fail twice,
  no new progress, cap reached), and a kill switch on the project.
- **Rationale** is a one or two sentence reason written for him, never hidden reasoning.

## What gets recorded (the trajectory log)

One row per decision, in `core/executive/store.py` (tables made on first use, additive): project, state snapshot
(counts and ages, not his text), candidates, selected action, short reason, policy name and version, who executed,
his approval or correction, blocker (if any), outcome (progress made, tests, merged, reverted), minutes idle before and
after, tokens and cost. Provenance on every row. Private projects and restricted notes are never logged; the log is
his, stays out of this public repository, and nothing leaves Dieter without opt-in.

## Measuring "useful progress" (needs a definition before any comparison)

Per step: an action ticked off, a pull request merged and live with tests green, a question answered, a note a
human would keep. Quality: reverts and reopened reports within 7 days, human corrections. Also counted: human
interventions, idle time between steps, cost per useful step. A rater (him, sampled weekly, about 10 steps) scores
usefulness 0-2 to calibrate the automatic measure.

## Experiments

1. **Baseline (no change).** Two weeks of just logging what happens today, with the agent choosing: the five measures
   above, per agent.
2. **Controlled comparison.** Pair similar tasks (same project type, size) and alternate: *agent-only* vs.
   *Dieter-directed* (the executive picks the next action and hands it to the same agent). Same agent, same cap, order
   randomised, so only who chooses differs. Needs enough pairs to see a difference (aim for 30 per arm; report
   intervals, and say so if it is too few to tell).
3. **Policies compared offline on logged trajectories:** rules only, rules + Claude ranking, then a small supervised
   next-action ranker (a gradient-boosted or small text model) trained on the log, evaluated on **held-out projects**
   (not held-out steps, to avoid leakage). It earns a place only if it beats rules on held-out projects and matches
   the Claude policy at lower cost. Same "nothing gets worse" rule as #60.

## Steps (each one pull request; later steps wait on his answers)

1. **Plan** (this document).
2. **Passive logger.** `core/executive/` store plus an observer that records state, candidates (from rules) and what
   actually happened next. Changes nothing for him; a "Decision log" count on the Assistant page.
3. **Rules policy, in shadow.** It proposes the next action and the reason beside what the agent did; nobody acts on it.
   Shows how often they agree.
4. **Claude-backed policy, in shadow.** Same, ranking candidates. Cost tracked.
5. **Dieter-directed mode for opted-in projects**, with bounds, stop conditions, the safe/needs-him split and the
   kill switch. Starts the controlled comparison.
6. **Ranker study** on the log, offline only; write-up in the research repository (as #60).

## Decisions for him

1. Where it starts: one chosen project (recommended: a Dieter-building one), or all projects in shadow only.
2. How much of the log may feed model training later: summaries only (recommended), or text too after review.
3. Cost cap per project per day for the Claude-backed policy (a number; nothing is spent before he sets it).
4. Who rates usefulness: him weekly, about 10 steps (recommended), or only automatic measures.

Nothing here starts paid compute or changes live behaviour until step 5, and step 5 needs his OK.
