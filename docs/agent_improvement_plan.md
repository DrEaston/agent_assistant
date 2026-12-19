# Evidence-driven agent improvement (Studio #239)

December 2026. This plan turns corrections and observed agent outcomes into repeatable evaluations, then uses those
evaluations to decide whether a model, prompt, tool, or autonomy level is ready. It consolidates Studio #240 into
#239 and extends existing infrastructure; it does not create a second evaluation platform or agent queue.

## Intake and boundaries

This belongs in shared evaluation and Studio infrastructure because every Dieter app and every agent runner can use
it. An app contributes a sanitized task adapter, outcome checks, and task tags; it does not build its own harness.
The first pilot is correction to regression evaluation, not a new page, production shadow traffic, or a model change.

No phase spends money, expands an agent's authority, changes reserved human approvals, or puts personal/provider-
restricted data in this public repository. Fixtures are synthetic by default. An authorized real example must be
minimized and sanitized before capture, and its raw source remains in private Dieter storage. Observed outcomes and
counterfactual predictions are separate record types and are never pooled as if both happened.

The methodology follows Anthropic's useful distinctions: evaluate the final environment state where possible; keep
capability and regression suites separate; prefer deterministic graders and calibrate any model grader against human
review; run multiple trials for stochastic behavior; inspect failures rather than trusting aggregate scores; and
version tasks, graders, harnesses, policies, models, and environments. Evaluation criteria are frozen before a
candidate is run against the release set.

## Capability map and gaps

| Need | Existing evidence | Decision / genuine gap |
| --- | --- | --- |
| Versioned cross-app cases and deterministic scoring | `evals/shared/`, `docs/shared_intelligence_evaluation_plan.md` (#145); memory suites #55/#165 | Reuse. Add provenance and lifecycle metadata rather than another runner. |
| Corrections and decisions | `core/executive/store.py`, `core/memory/decisions.py`, Studio questions and regression links (#83/#113) | Gap: no privacy-safe path from an accepted correction to a candidate eval and no owner/review state. |
| Reproducible replay | `core/staged_builds.py`, `core/staged_build_pilot.py`, #173 telemetry and synthetic fixtures | Reuse contracts. Gap: task adapters for sanitized state snapshots and mock MCP/tool outcomes outside staged builds. |
| Failure and regression evidence | Studio report histories, per-report regression files (#117/#194), health checks (#126) | Gap: normalized failure taxonomy, deduplication, clustering, and links from a cluster to cases/fixes. |
| Model/task performance | Shared eval dimensions (#145), build experiment telemetry (#173/#235), local tool-choice benchmark (#123) | Gap: one task taxonomy and comparable model/prompt/harness version records; never compare unlike quotas as cost. |
| Risk and approvals | Merge-risk gate (#224), executive audit records, coordination policy versions (#164), security range (#234) | Reuse as hard constraints. Gap: versioned autonomy profiles and evidence gates for promotion/demotion. |
| Shadow execution | Staged dry-run/replay (#173) | Gap: counterfactual-only runner using recorded/synthetic inputs, blocked writes, explicit divergence scoring. |
| Readiness and rollback | CI, preview, deploy/undo, launch checklist, staged kill switch | Gap: a common release manifest that freezes criteria, names an owner, records evidence, and specifies rollback. |
| Improvement metrics | Build telemetry records CI, rework, regressions, time, tokens when available | Gap: longitudinal correction coverage, recurrence, cluster age, release-gate escape, calibration, and intervention rates. |

Do not duplicate #145 (shared scoring), #173/#235 (staged model experiments and task routing), #224 (risk-based merge),
#164 (coordination policy registry), or #234 (hostile security range). #239 supplies the lifecycle joining them. #240
is an addendum to this plan, not an independent platform. New implementation reports must reference the owning phase
below and be checked against these reports before filing.

## Record contracts

All identifiers are opaque; public fixtures contain no conversation text or personal data.

- **Evidence event:** source kind/id, observed timestamp, agent/model/harness/prompt/policy versions, task tags,
  actual outcome, expected outcome or correction, privacy class, and an immutable digest. Counterfactual is forbidden.
- **Eval candidate:** minimized synthetic/sanitized setup, outcome oracle, allowed/forbidden effects, provenance link,
  reviewer, disposition (`proposed`, `accepted`, `rejected`, `retired`), and suite destination (`capability` or
  `regression`). Acceptance is a review action, never automatic learning from a complaint.
- **Failure:** normalized stage, symptom, outcome mismatch, severity/risk, deterministic fingerprint, linked evidence,
  and optional cluster. Start with deterministic fingerprints and tags; statistical embedding/clustering may rank
  already-sanitized records only after it beats that baseline and cannot merge, approve, or expose raw content.
- **Replay fixture:** schema version, synthetic or authorization reference, sanitized state/mock MCP responses,
  deterministic clock/seed, permitted effects, teardown rules, and digests. It contains no reusable credential.
- **Trial/result:** frozen task/grader/environment versions; actual model, prompt, harness and policy; seed; outcome-
  based grades; latency/tokens/cost when attributable; observed versus counterfactual flag; and incomplete/error state.
- **Release manifest:** candidate versions, locked criteria and holdout digest, owner, baseline, results with exact
  denominators, exceptions, risk class, autonomy profile, rollback/kill switch, approval reference if required, and
  decision (`promote`, `hold`, `demote`, `retire`). A changed criterion or candidate creates a new manifest.

Retention follows the source's privacy policy. Sanitization is tested with canaries and deny lists; authorization can
be revoked, after which derived private fixtures are quarantined. Raw transcripts and model reasoning are unnecessary.

## Phases

1. **`correction_pilot` — One correction becomes one regression eval.** Extend the #145 case contract and add a
   private candidate ledger. From a synthetic Studio correction, create a minimized candidate, require review, build
   a mock-tool fixture, replay the old and corrected behavior, and promote the accepted case into the regression
   suite. The original evidence stays unchanged. Duplicate capture is idempotent. Rejection and revocation work.
   Acceptance: an end-to-end test proves provenance, sanitization, review, deterministic replay, fail-before/fix-after,
   and no production write or network call.
2. **`failure_learning` — Triage repeated failures.** Normalize evidence from Studio regressions, eval failures,
   review repairs, and health checks; fingerprint and group them; link clusters to eval cases, fixes, owners, and
   recurrence. Start rule-based. Evaluate any statistical clustering offline on labeled sanitized fixtures, reporting
   precision/recall and unmatched items; it remains advisory. Acceptance: repeated variants deduplicate, materially
   different failures remain separate, and every cluster can be traced to observed evidence.
3. **`replay_shadow` — Shared replay and counterfactual shadow.** Extract provider-neutral fixture adapters from the
   staged replay contract for mock MCP, filesystem, clock, and app state. Shadow trials receive recorded or synthetic
   inputs but capabilities block writes, sends, deletes, deploys, approvals, and external network. Compare proposed
   effects with the observed baseline and grade divergence; label all results counterfactual. Acceptance: deterministic
   replays agree, denied effects are recorded, teardown leaves no state, and dashboards cannot mix shadow with actual.
4. **`model_scorecards` — Task-specific evidence.** Define a shared task taxonomy and scorecard joining #145 quality
   results with #173/#235 build outcomes. Report per task/provider/model/prompt/harness version: success distribution,
   regression escapes, rework, interventions, latency, and attributable usage. Unknown remains unknown; small samples
   show individual trials and confidence intervals, not rankings. Acceptance: no cross-provider token/allowance math,
   stochastic tasks use repeated trials, and a model is eligible only for task classes it passed.
5. **`release_gates` — Frozen readiness and progressive autonomy.** Implement release manifests and versioned
   autonomy profiles. Profiles grant only already-supported actions, from `recommend` to `draft` to bounded reversible
   execution; reserved approvals can never be delegated. Promotion requires frozen capability and regression gates,
   clean safety checks, shadow evidence, named owner, rollback drill, and any existing human/independent-review gate.
   New failures automatically demote or disable within the predeclared risk bound. Acceptance: policy version is on
   every trial/action, stale evidence cannot promote, risk limits prevent widening authority, and rollback is tested.
6. **`operations` — Keep the loop honest.** Add scheduled suite-health and improvement reports: correction capture
   coverage, accepted/rejected/retired cases, time correction-to-test, failure recurrence, cluster age, capability and
   regression results, escape rate, grader-human calibration, shadow divergence, monitor coverage/review latency/
   escalation rate, intervention rate, rollback time, and suite saturation. Alerts name an owner and evidence.
   Acceptance: metrics use exact denominators, distinguish missing from zero, detect saturated or flaky cases, and
   never claim causal improvement from a counterfactual or an uncontrolled before/after comparison.

Each implementation phase gets its own Studio report after deduplication and its own numbered regression disposition.
The first report should implement only `correction_pilot`; later phases depend on its stable contracts. `replay_shadow`
depends on #173's replay primitives. `model_scorecards` coordinates with #235. `release_gates` follows #224's risk
gate and cannot weaken it. Security-specific adversarial execution remains in #234.

## Readiness, ownership, and stop rules

Studio owns the lifecycle record; the owning app or build subsystem owns its adapter and oracle; an evaluation owner
reviews cases and suite health; the production owner accepts releases; deterministic policy code enforces authority.
The same agent may propose a candidate but may not silently approve a sensitive correction or its own autonomy
promotion. Existing Curtis approvals and cross-provider review requirements remain authoritative.

Stop or roll back when a fixture leaks protected data, replay escapes its sandbox, a grader is materially
miscalibrated, observed and shadow data mix, provenance/version fields are missing, a candidate crosses its declared
risk or authority, regression/escape thresholds fail, or the owner/rollback path is unavailable. Failed and
incomplete trials stay visible and never count as passes.

No decision or spending is required to merge this plan. Building the phases does not itself approve production
shadow traffic, paid model calls, use of private examples, or broader autonomy; each remains bounded by the existing
approval rules and a specific Studio question if it ever becomes necessary.
