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

An actual paired model comparison now requires real provider calls. Per the approved plan, no live Studio task,
account change, paid API path, or additional spending begins without Curtis choosing the next step. If approved,
the smallest useful trial is 3–5 low-risk tasks, excluding safety workflows, secrets/cloud settings, database
changes, and ambiguous interface work. The existing single-agent path remains the default.
