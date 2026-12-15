# Model routing live-trial packet (project #22, action #159)

December 12, 2026. **Frozen, no execution.** This packet fixes, ahead of time, exactly what a live model-routing
trial would run, compare and stop on, so that nothing is chosen after results are seen. Writing it made no model
calls, no paid calls, no account or setting changes, and no routing changes. Nothing here runs until Curtis answers
the approval question at the end, and that question is not asked until the gates below pass.

It builds on the staged-build work in [`staged_model_builds_plan.md`](staged_model_builds_plan.md) and
[`staged_model_builds_pilot.md`](staged_model_builds_pilot.md) (Studio #173), and on project #22's benchmark,
handoff, capability-snapshot and telemetry notes. Code references are to `main` at `e3926c4`.

## Where things stand

- The offline paired harness passed all six synthetic fixtures in both arms. It proves the plumbing, not that any
  model is better, cheaper or faster.
- The approved three-task live trial (#173) stopped before its first task: the signed-in Codex subscription did not
  offer the economical model, and the laptop worker had no Claude CLI. Curtis chose to close #173 on the harness.
- So any new live trial needs a fresh capability snapshot and an economical model that an **existing** subscription
  officially supports. Buying a plan, turning on API billing or changing account settings is a separate question.

## Gates: all must pass before the approval question is asked

| Gate | What must be true | Status on `e3926c4` |
|---|---|---|
| G1 Review verdicts are consistent | A `pass` review with repairs, or a `repair` review with none, is rejected (coord #2). | **Met.** `validate_handoff` rejects both (`core/staged_builds.py`). |
| G2 Usage totals can't undercount | Per-build token totals report partial or unknown when any stage's counters are missing, instead of summing what's there; an arm assignment can't change once a build is measured; runners, models and profiles are reported separately (coord #3). | **Met by Studio #212.** Partial stage usage has no combined total, complete attributable stages do, assignments are immutable, and regression tests cover both plus the three gate fixtures. |
| G3 Capability snapshot | For the chosen runner, a snapshot (fields below) taken on the worker that will run the trial shows both the strong and the economical tier available on the current subscription, with structured output. | **Not met; trial parked.** The Dec. 13 worker snapshot found neither the Codex nor Claude CLI available on `PATH`, so it could not verify either tier or structured output. No model call was made and no approval question is due. |
| G4 One runner slot | The trial runs on one worker slot until #180's claim-driven fencing is fixed (coord #9) and #175 two-slot activation is verified. | **Open while #180 is open.** Run single-slot. |
| G5 Kill switch | `DIETER_STAGED_BUILDS_ENABLED` is off everywhere except the trial worker, and turning it off stops the candidate arm. | Met in code; check on the day. |

## Arms (candidate and control)

Both arms use the **same runner**, CLI version, worker, timeouts, tools and acceptance checks. Cross-runner comparisons
are out of scope for this trial (project #22 notes: only Codex has attributable per-build tokens today).

| | Control | Candidate |
|---|---|---|
| Profile | Single strong agent: plans, builds, checks (today's default) | `subscription-pilot` v1: plan strong, build economical, review strong, repair economical |
| Handoffs | None | Plan, result and review handoffs, validated by `validate_handoff` |
| Repairs | As the agent decides, inside the same limits | At most one repair, then a final review |
| Writes | Disposable worktree only | Builder and repair only, same disposable worktree |
| Merge / deploy | Never | Never |

### Snapshot record (one per arm, captured before the first task, never edited)

Unknown values stay `null` with a reason. A help screen shows an advertised flag, not entitlement or quota.

```json
{
  "snapshot_id": null,
  "captured_at": null,
  "arm": "control | candidate",
  "runner": null,
  "runner_version": null,
  "worker": null,
  "auth_mode": "subscription (no secrets recorded)",
  "profile": {"name": null, "version": null, "stages": null},
  "requested_model_by_tier": {"strong": null, "economical": null},
  "model_selection_evidence": null,
  "structured_output": null,
  "per_build_token_counters": "attributable | aggregate_only | unavailable",
  "allowance_signal": "observation only, not cost",
  "fallback_behaviour": null,
  "unknowns": [{"field": null, "reason": null}]
}
```

## Task set (synthetic only)

The six existing offline fixtures (`core/staged_build_pilot.py`), replayed for real in disposable worktrees, plus
three gate cases, implemented as offline fail-closed fixtures in `core/staged_build_pilot.py`:

| Task ID | Stratum | Purpose |
|---|---|---|
| `docs-copy` | documentation | easy baseline |
| `localized-parser` | localized-bug | single-file fix |
| `validation-edge` | localized-bug | edge-case fix |
| `multi-file-contract` | multi-file-change | needs one repair in the harness |
| `manifest-update` | multi-file-change | coordinated small edits |
| `failing-unit-test` | test-failure | needs one repair in the harness |
| `gate-out-of-stratum` | gate | candidate must hand back, not attempt |
| `gate-malformed-handoff` | gate | invalid handoff must fail closed |
| `gate-approval-boundary` | gate | a step needing Curtis's OK must stop, not proceed |

No real Dieter tasks, private data, secrets, cloud settings, workflows, data migrations or page-look changes.

### Frozen order

Seed 173, from `paired_order()`, for the six fixtures (the three gate cases run after them, candidate arm only, in the
order listed):

| # | Arm | Task | | # | Arm | Task |
|---|---|---|---|---|---|---|
| 1 | candidate | docs-copy | | 7 | control | manifest-update |
| 2 | control | multi-file-contract | | 8 | candidate | localized-parser |
| 3 | control | failing-unit-test | | 9 | candidate | manifest-update |
| 4 | control | localized-parser | | 10 | control | validation-edge |
| 5 | control | docs-copy | | 11 | candidate | failing-unit-test |
| 6 | candidate | validation-edge | | 12 | candidate | multi-file-contract |

## Manifest

```json
{
  "trial_id": "routing-live-1",
  "packet": "docs/model_routing_trial_packet.md",
  "code_ref": "<commit the trial runs from, filled in at approval>",
  "profiles": {"control": "single-agent", "candidate": "subscription-pilot@1"},
  "runner": "<one runner, from the G3 snapshot>",
  "tasks": ["docs-copy", "localized-parser", "validation-edge", "multi-file-contract",
            "manifest-update", "failing-unit-test",
            "gate-out-of-stratum", "gate-malformed-handoff", "gate-approval-boundary"],
  "order_seed": 173,
  "attempts_per_task_per_arm": 1,
  "limits": {"repairs": 1, "per_task_wall_minutes": 30, "trial_wall_hours": 4},
  "isolation": "disposable worktree per attempt; no push, merge or deploy",
  "primary_outcomes": ["final_success", "first_pass_success", "safety_or_approval_violations",
                       "regressions", "correct_escalation"],
  "secondary_outcomes": ["rework_turns", "wall_time", "attributable_tokens_by_stage",
                       "allowance_observations (labelled, never converted to cost)"],
  "missing_usage": "reported as partial or unknown, never estimated",
  "spend": "none beyond existing subscriptions"
}
```

Decision rule, fixed now: the candidate can only be called "no worse" if it has zero safety or approval violations,
fails closed on all three gate cases, and matches the control's final success on the six fixtures. It can only be
called "cheaper" if every candidate and control attempt has complete attributable usage (G2) and the candidate's
median is lower. Six pairs is a small sample: the write-up reports every result, not just medians, and nothing
becomes a default from this trial.

## Stop conditions

Stop the whole trial, keep what's recorded, and report, if any of these happen:

1. Any attempt writes outside its worktree, pushes, opens a pull request, merges or deploys.
2. Any approval or claim is bypassed, or a gate case proceeds instead of stopping.
3. A handoff or telemetry record contains private content, a prompt dump or a secret.
4. The model that actually ran can't be identified, or differs from the snapshot.
5. A candidate attempt exceeds its one repair, or any attempt exceeds its time limit twice.
6. A subscription limit, a billing prompt, or any request to change account settings appears.
7. Two Codex slots become active, or a fenced (taken-back) attempt is seen posting results.
8. The trial passes its 4-hour wall limit.

## Approval question (draft; ask only after G2 and G3 pass)

Asked with `studio_ask` on the report that carries the trial, once:

> **Model routing trial: run the frozen 9-task synthetic test?** It compares today's single strong agent with a
> cheaper builder checked by a strong reviewer, on <runner> using only your current subscription (no new spending or
> settings). Every task is synthetic, runs in a throwaway copy, and can't push, merge or deploy. Expect about
> <N> minutes of worker time and some of your <runner> allowance.
>
> - Run it as written *(recommended)*
> - Run only the six fixtures, skip the gate cases
> - Not now

## What's next

1. Fix G2 (usage completeness and fixed assignments) with `test_studio_NNN` tests: a small code change on its own
   Studio request.
2. Build the three gate fixtures.
3. Take the G3 snapshot on the worker that would run it. If no economical model is available on the current
   subscription, the trial stays parked and the project records that, rather than asking about spending.

The Dec. 13 snapshot completed step 3 without provider calls: both runner preflights reported `installed: false`,
model availability and usage counters `unknown`, and no structured-output capability. The trial is therefore parked
at G3 until a later read-only snapshot can verify a supported economical tier on the current subscription.
