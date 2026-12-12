# Staged model paired pilot (Studio #173)

December 12, 2026. This is the phase-four offline result for
[`staged_model_builds_plan.md`](staged_model_builds_plan.md). It makes no model calls, does not authenticate or
change an account, and cannot merge or deploy.

## Result

The deterministic harness replayed six public synthetic task shapes once in each arm, in a fixed randomized order:
documentation, localized bugs, multi-file contract changes, and failing-test repairs. Both arms passed all six
acceptance fixtures. Four tasks passed first try; two exercised repair. The staged arm made exactly one repair on
each of those two and then passed final review. The control records the same fixture outcome without pretending to
measure model stages. There were zero provider calls in both arms.

This proves the paired assignment, ordering, stage contract, repair bound, and content-free result shape. It does
**not** show that one model is better, cheaper, faster, or more quota-efficient than another.

Run `python scripts/run_staged_build_pilot.py` to reproduce the JSON result. The output contains task identifiers,
strata, numeric outcomes, and read-only local CLI capability results; it contains no prompts, handoffs, repository
paths, or private content.

## Capability and quota visibility

The read-only preflight can establish whether an installed Claude or Codex CLI advertises its model-selection and
structured-output flags and can record its version. Help and version output cannot establish which models the
signed-in subscription currently permits, how much allowance a model consumes, or a subscription's remaining
quota. Those fields therefore remain `unknown`. The pilot does not sign in, list account data, invoke a model, or
infer quota from percentages.

## Decision boundary

Curtis approved a three-task live trial using only the subscriptions already in place, with no paid API or account
changes. The laptop worker stopped safely before the first task: its signed-in Codex subscription did not support
the proposed economical model, and no Claude CLI was available. One minimal read-only capability probe was made;
there were no task model calls, paid API calls, account changes, or code changes.

Curtis then chose to finish the experiment with the safe harness rather than substitute a different comparison or
wait for another subscription model. The staged profile therefore remains disabled. The provider-neutral contract,
isolation checks, bounded handoffs, one-repair limit, telemetry, and deterministic replay harness stay available for
a future experiment, but this pilot makes no claim about live model quality, savings, or subscription usage.

Studio #173 is complete on that basis. Any future proposal to enable staged builds needs a new capability check and
an economical model officially supported by an existing subscription, or a separate approval for account or cost
changes. The existing single-agent path remains the default.
