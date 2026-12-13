# Staged model selection for builds (Studio #173)

December 2026. This plan tests whether Dieter can make the two existing $20 subscriptions last longer by using a
stronger model for planning and review and a cheaper model for implementation. It extends the shared multilane
scheduler; runner selection and model selection remain separate. Nothing here changes dispatch, isolation,
approval, merge, or deployment behavior until a pilot is approved and implemented.

## Recommendation

Start with an opt-in, same-runner pilot: the scheduler chooses an eligible runner exactly as it does now, then a
stage profile chooses models that runner's existing subscription exposes. Use a short plan, one builder attempt,
one review, and at most one stronger-model repair. Compare complete builds, not advertised API prices. Do not add
an API key, paid usage, a new subscription, or an unofficial authentication path.

This belongs in shared build infrastructure because Studio, project, and Chat builds all use the same scheduler.
Another work source would use it by attaching the same stage profile to its normal build record; it would not need
its own planner or model integration.

## Supported controls and limits

These are the supported control surfaces as of December 11, 2026. Implementation must run a capability preflight
on the installed CLI and signed-in account rather than assuming that a named model is included.

| Runner | Supported model selection | Machine-readable run | Subscription boundary |
| --- | --- | --- | --- |
| Claude Code | `--model <alias-or-model>` per invocation; documented aliases include `opus`, `sonnet`, and `haiku`. `ANTHROPIC_MODEL` can set a process default, and `ANTHROPIC_DEFAULT_*_MODEL` changes alias resolution. | Print mode supports structured output; use the installed CLI's documented JSON/schema option for the short handoff. | A model flag selects only a model the signed-in Claude account currently offers. It does not make API billing part of Pro. `--fallback-model` is an availability/overload fallback, not Dieter's quality escalation policy. |
| Codex CLI | `codex exec --model <model>` (or `-m`) per invocation; config also has `model` and, for supported models, `model_reasoning_effort`. A one-run `-c key=value` override avoids changing the user's global configuration. | `codex exec --json` emits JSONL events; a final response can also be written to a file. | Saved ChatGPT authentication may be reused. Available models and their relative allowance consumption are account- and release-dependent, so the preflight must use the installed client's supported catalog/help and record unavailable rather than substituting silently. |
| Gemini / Antigravity candidate from #166 | Google ended Google AI Pro consumer access to Gemini CLI via Login with Google on June 18, 2026 and directs those users to Antigravity. | Not yet established for Dieter's unattended worker. | Do **not** plan around the old Gemini CLI entitlement. Antigravity becomes a candidate only after #166 documents an official noninteractive automation path, quotas, isolation, privacy, and zero additional cost. API-key or Vertex paths are paid/API paths and require a separate Curtis decision. |

Primary references:

- Anthropic: [Claude Code model configuration](https://code.claude.com/docs/en/model-config) and
  [CLI reference](https://code.claude.com/docs/en/cli-reference).
- OpenAI: [Codex CLI command-line options](https://learn.chatgpt.com/docs/cli/reference),
  [non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode), and
  [configuration reference](https://learn.chatgpt.com/docs/config-reference).
- Google: [consumer Gemini Code Assist deprecation](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals).

The XDA article is the hypothesis source, not evidence of savings here: its API-cost comparison does not describe
Curtis's subscription allowances.

## Stage contract

Add a provider-neutral `stage_profile` to a build. It names roles and capability tiers, never a runner:

1. **Plan — strong.** Read the request, repository instructions, relevant plan/history, and claimed area. Produce a
   bounded JSON handoff: goal, acceptance checks, expected files, constraints, decisions already made, unknowns,
   and test commands. No code changes.
2. **Build — economical.** Receive the original request plus plan handoff, edit only in the existing isolated
   worktree, test, and produce a result handoff: files changed, tests/results, deviations, unresolved risks, and
   commit. The current Dieter reply/claim/progress protocol remains authoritative.
3. **Review — strong.** Inspect the diff, both handoffs, tests, Studio regression requirement, and the original
   acceptance checks. Return `pass` or a small, structured repair list with severity and evidence. It cannot merge,
   waive tests, expand scope, or manufacture Curtis approval.
4. **Repair — economical by default.** Give the builder one repair attempt. Escalate that repair to strong only for
   a high-severity correctness/privacy/safety finding, a failed economical repair, or an explicit `cannot_proceed`.
   Then run one final strong review. If it still fails, stop normally with the PR open; do not loop.

Handoffs are build artifacts with strict size and field limits, stored with the build rather than in chat memory.
They contain no credentials, raw private data, full transcripts, or copied repository files. The planner and
reviewer receive read-only intent; only the builder/repair stage may edit the one worktree. Every stage records the
actual provider, model, CLI version, start/end time, outcome, and why a fallback or escalation occurred.

## Scheduler design

- Keep `runner_preference` and all eligibility/capability gates unchanged. First reserve one normal build and its
  current runner/worktree; only then resolve that runner's stage profile.
- Store provider-neutral tiers (`economical`, `strong`) and a versioned runner-specific mapping discovered by a
  preflight. Never put a provider model name in queue eligibility or route a stage to a different machine.
- The entire staged build keeps one ownership lease, claim set, branch, PR, approval state, and deployment path.
  Stage boundaries do not release the lane or allow another build into the worktree.
- If the economical model is unavailable, mark the pilot ineligible or run the documented control profile. Do not
  silently use a stronger model and call the result economical.
- Existing single-agent behavior remains the default and control. A kill switch disables new staged pilots without
  interrupting an active build.

## Measurement

Use existing build identity/outcomes and the provider-neutral usage work in
`docs/ai_build_token_telemetry_plan.md`. Add stage and experiment identifiers; do not infer exact use by subtracting
allowance percentages. Unknown stays unknown.

For every control and staged build record:

- task ID, task stratum, runner, profile/version, actual model per stage, CLI version, and timestamps;
- first-pass success: builder output passes tests and first review with no repair;
- rework: repair attempts, review findings by severity, files/lines changed after first review, and extra test runs;
- final result: CI pass/fail, merged/not merged, deploy outcome, and later linked Studio regressions;
- wall time and per-stage duration;
- attributable input/cache/output/reasoning tokens when the runner exposes supported counters;
- subscription allowance snapshots immediately before/after only as labeled observations, plus resets or other
  concurrent activity that make the delta unusable.

Do not combine Claude and Codex tokens, percentages, quotas, or prices. The primary comparison is within one runner:
staged profile versus that runner's current single-agent profile. Report medians and individual results because the
sample will be small. A win requires no worse completion/CI/regression result, lower median attributable usage or a
credible lower allowance draw, and no material increase in elapsed time or Curtis intervention. “Cheaper” is not
claimed when quota data is unavailable.

## Pilot

1. **Dry-run harness.** Use synthetic fixtures against the stage resolver, handoff validation, escalation bound,
   and telemetry. No provider calls.
2. **Capability check.** On each candidate runner, record installed version, supported flags, signed-in model
   availability, structured-output support, and whether usage counters are exposed. Do not authenticate a new
   provider or turn on API billing.
3. **Baseline.** Select 6–10 already completed, public-repository tasks across documentation, a localized bug, a
   multi-file change, and a test failure. Replay in disposable worktrees with the current single-agent profile.
4. **Paired staged trial.** Replay the same tasks in randomized order with the staged profile. Neither arm may
   merge or deploy. Use fixed prompts, limits, CLI versions, and acceptance tests.
5. **Approved live trial.** Only if synthetic results are safe and Curtis approves the chosen tasks, run 3–5 low-
   risk real builds. Exclude safety workflows, secrets/cloud settings, data migrations, and ambiguous UI changes.
6. **Review.** Publish the paired results and failure examples. Keep, revise, or retire the profile; do not make it
   the default from a tiny sample.

## Implementation phases

1. **`contract` — Capability and handoff foundation.** Add the provider-neutral stage/profile schema, bounded
   handoff validator, installed-runner preflight, and synthetic tests. No live staged dispatch.
2. **`orchestration` — One isolated staged build.** Add stage execution inside one existing reservation/worktree,
   enforce edit permissions and the single escalation, retain current approvals and merge rules, and add a kill
   switch. Initially opt-in and dry-run/replay only.
3. **`telemetry` — Comparable outcomes.** Persist stage events and join supported per-build token telemetry,
   allowance observations, CI/rework/regression outcomes, and experiment assignment. Add an export containing
   aggregates and task IDs, not prompts or private content.
4. **`pilot` — Paired evaluation.** Run the baseline and staged replays, document actual model availability and
   quota observability, then ask Curtis before any live tasks or spending.

Phase 4 concluded on December 12, 2026. The offline paired harness passed, but the approved live trial was
ineligible before its first task because the signed-in Codex subscription did not offer the economical model and
the worker had no Claude CLI. Curtis chose to finish with the safe harness. Staged builds remain disabled and the
pilot makes no live quality, savings, or quota claim; see
[`staged_model_builds_pilot.md`](staged_model_builds_pilot.md).

Each behavior phase must add or update `test_studio_173_...` and its `tests/studio_reports/173.json` file. Tests cover runner
and model independence, unavailable models, malformed/oversized handoffs, builder-only writes, lease continuity,
bounded escalation, kill-switch behavior, telemetry idempotence, unknown usage, and control/staged assignment.

## Decisions and stop conditions

No decision or spending is needed to merge this plan. Before phase 4 uses real builds, Curtis chooses the live-task
set after seeing replay results. Any proposal to use paid API calls, buy another plan, change account settings, or
adopt Antigravity is a separate Studio question with the expected cost and privacy/isolation consequences.

Stop the experiment if a staged run bypasses an approval or claim, crosses worktrees, exposes private content in a
handoff/telemetry record, exceeds its one escalation, shows a serious regression, or cannot attribute which model
actually ran. The normal build path remains available throughout.
