# Cross-agent routing research plan (Studio #235)

December 15, 2026. This extends the merged #173 harness (PR #459). It is a **research and protocol plan**: it
changes no code, no routing and no settings, and it makes no model call. Staged builds stay disabled in production
(`DIETER_STAGED_BUILDS_ENABLED` off). The #173 decision stands: no spending, no account changes, no live trial
without Curtis's separate, specific approval.

## What this reuses (nothing new to build first)

| Need | Already there |
|---|---|
| Stage profiles, handoff validation, kill switch, paired order | `core/staged_builds.py`, `core/staged_build_pilot.py`, [`staged_model_builds_plan.md`](staged_model_builds_plan.md) |
| Frozen trial, gates G1-G5, snapshot record, stop rules | [`model_routing_trial_packet.md`](model_routing_trial_packet.md) |
| Usage totals that never undercount; immutable arm assignment | Studio #212 |
| Gemini/Antigravity feasibility and PC probe | [`gemini_worker_plan.md`](gemini_worker_plan.md) (#208) |
| Runner-swap proof and Gemini as a provider | [`build_system_redesign_plan.md`](build_system_redesign_plan.md) step 9 (#222) |
| Per-build token and allowance readings | `docs/ai_build_token_telemetry_plan.md`, `core/usage_monitor/` |
| Merge-risk gate and independent review | `docs/merge_risk_plan.md` (#224) |

**Consolidation:** this report adds no runner, scheduler, telemetry table or worker. #208 owns "is Antigravity
usable", #222 owns "runners are swappable", #173 owns "the staged harness". #235 owns only three things: the
protocol for comparing arms across providers, the routing recommendations that come out of it, and the frontend
evaluation rubric. If #208 or #222 changes what a runner exposes, this plan reads it; it never blocks them, and
the scheduler redesign does not wait on anything here.

## 1. Model and runner choices on existing subscriptions

Runner selection (who runs the build) and model/stage choice (which model does plan, build, review) stay separate,
as in #173: the scheduler picks the runner exactly as today; a profile then picks tiers *within* that runner.

Status below is from the repository's own records as of Dec 13-15, **not re-verified live**. Offline research cannot
confirm what Curtis's accounts offer; the G3 snapshot does that.

| Runner | Plan | Economical tier | Strong tier | Status |
|---|---|---|---|---|
| Claude Code | Claude subscription | alias `haiku` or `sonnet` via `--model` | `opus` / `sonnet` | Documented flags; no CLI on the laptop worker at the Dec 13 snapshot, so unverified. |
| Codex CLI | ChatGPT subscription | a smaller model or lower `model_reasoning_effort` via `-m` / `-c` | default model, higher effort | Dec 12 live attempt: signed-in account did not offer the economical model. Unverified. |
| Antigravity (`agy`) | Google AI Pro | possible Gemini Flash-class model, if `agy` lets a headless run choose | Pro-class model | Gemini CLI no longer serves AI Pro (June 18, 2026). `agy -p` is allowed unmodified; model choice, flags and usage reporting are unknown until #208's PC probe. |

Reasoning level is a second cheap lever on providers that expose it (Codex effort, Claude's thinking settings).
It is treated as a distinct arm ("same model, lower effort"), not folded into model choice.

Open blockers, all already tracked:
1. No verified economical tier on any runner (G3). Needs a read-only snapshot on a worker with the CLI installed.
2. `agy` headless flags, approval behaviour and usage counters unknown (#208 phase 2, needs his sign-in).
3. Only Codex has attributable per-build tokens; Claude and Google report allowance only. So cross-provider cost is
   never compared; quota is reported per provider and labelled an observation.
4. One worker slot until #180 fencing and #175 two-slot activation are verified (G4).

## 2. Blinded matched-task protocol

Extends the frozen packet; where they disagree, the packet's stop rules win.

- **Arms per runner:** (A) single agent, today's default; (B) staged: strong plan, economical build, strong review,
  one repair. Optional (C) single agent at lower reasoning effort, to separate "cheaper model" from "staging".
  Cross-provider comparison is only between arms that each ran on their own provider with the same task set; it
  compares outcomes, never tokens or percentages.
- **Matching:** same task, same repo commit, same acceptance checks and limits, one attempt per task per arm, order
  from `paired_order()` with a recorded seed. Tasks are synthetic or already-completed public tasks, stratified:
  docs, localized bug, multi-file change, test failure, **frontend page**, **accessibility fix**. Exclude safety
  workflows, secrets, migrations and unspecified page-look changes.
- **Blinding:** a script strips runner, model, profile and stage names from each result before scoring (branch
  names, commit trailers, handoff headers). Scorers see "result 7". Assignment is revealed after scoring. Tests
  and CI results are objective; the rubric items are scored by one agent from a different provider than the
  builder plus, for frontend, Curtis's tap-through (below) so a builder never grades itself.
- **Primary outcomes:** final success (tests, CI), first-pass success, safety or approval violations, regressions
  (later linked reports), correct escalation. **Secondary:** Curtis/agent interventions (questions, stalls,
  restarts), rework turns, wall time, attributable tokens by stage where available, allowance observation.
- **Decision rule:** unchanged from the packet. "No worse" needs zero safety violations and equal final success.
  "Cheaper" needs complete attributable usage on both arms. Small samples: report every result, no defaults set.
- **Minimum before any recommendation changes:** at least 3 matched pairs per category, and a category with fewer is
  marked "no evidence", whatever the XDA article suggested.

## 3. Frontend UX and accessibility evaluation

The XDA claim (Antigravity produced the nicer UX; Claude needed fewer interruptions) is one subjective comparison
of one app, treated as a hypothesis for exactly these two measures: UX quality and interruptions.

Per frontend task, scored blind on a 0-2 checklist, with automated checks first:

1. Design rules pass: `tests/test_design_rules.py` (no inline styles, no hex colours, shared macros).
2. Accessibility: labelled controls, heading order, focus order and visible focus, contrast in light and dark,
   tap targets at phone width, no information carried by colour alone (checked by script where possible, rest by
   the reviewing agent from the rendered preview).
3. Phone layout at narrow width; empty, error and long-text states.
4. Fit with `core/ui` (reuses components rather than inventing them).
5. Curtis's tap-through only for page-look changes, as a Keep/Change review on the preview, since he decides how
   pages look. His votes are recorded as a preference, not as a pass/fail.

Interventions are counted the same way for every arm (see section 2) so the "fewer interruptions" half of the
hypothesis is measured, not remembered.

## 4. Routing recommendations (to be filled by evidence)

A table that stays empty until measured. Today's recommendation is the default: single agent on the scheduler's
chosen runner.

| Category | Candidate hypothesis | Evidence needed | Current routing |
|---|---|---|---|
| Docs, small copy | economical builder, strong review | 3+ pairs, no quality drop | single agent |
| Localized bug / tests | economical build with strong plan | 3+ pairs, zero regressions | single agent |
| Multi-file backend | single strong agent | none; staged may add handoff loss | single agent |
| Frontend UX | Antigravity-class plan/review or build | blind rubric + his preference | single agent |
| Safety, deploy, data, money | never staged | n/a | single agent, strong only |

Quota is recorded per provider, as "allowance used before/after, concurrent activity noted", and never turned into
dollars or compared across providers.

## 5. Phases

1. **`plan`: this document.** Done on merge. No decisions are needed to merge it.
2. **`snapshot`** (read-only, needs a worker that has the CLIs, and for Google his sign-in via #208): fill the
   snapshot record for each runner: installed version, model availability on the current subscription, structured
   output, usage counters. No model call beyond the tiny "reply OK" in #208's probe.
3. **`harness`:** add the blinding script, the frontend rubric fields and the intervention counter to the
   existing offline harness, with `test_studio_235_...` tests. No provider calls.
4. **`trial`:** only after phases 2-3, and only with an economical tier verified on an existing subscription, ask
   Curtis one specific approval question (tasks, runner, expected worker time, "no new spending"). Until then
   it stays parked, as #173's trial is.

## Decisions and stop rules

- No spending, API keys, plan changes, account changes, approval bypasses or production routing changes are
  proposed. If a verified economical tier needs any of them, the trial stays parked rather than asking.
- The trial packet's stop conditions apply to every arm, including the Antigravity one.
- Antigravity use also needs Curtis's separate yes on #208 (sign in on the laptop, overage off).

## Sources

The XDA article (https://www.xda-developers.com/let-claude-code-google-antigravity-build-same-app-one-clear-winner/)
is a hypothesis source only. Provider documentation is cited in `staged_model_builds_plan.md` and
`gemini_worker_plan.md`; this plan adds no new unverified claims about models or limits.
