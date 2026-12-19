# Trusted builder attribution for workflow pull requests

Studio report #267, Dec 17, 2026. This repairs the independent-review gate added by #224. It does not add a new
runner or weaken the rule that a high-risk change needs review by a provider that contributed none of its code.

## Problem

The gate currently combines two different questions:

1. Which provider built this exact pull-request head?
2. Which providers contributed code to the pull request?

Linked `claude` commits answer both questions for ordinary Claude commits. Generic `github-actions[bot]` and
`claude[bot]` commits do not. Treating every unknown bot as untrusted is safe, but it also blocks legitimate heads
made by Dieter's Claude workflow and merge commits made by `refresh-prs`. A pull request opened by an authenticated
agent outside a Dieter Chat build can also lack a build row even though the workflow that produced it is known.

Names, commit messages, branch names, labels and pull-request text remain untrusted. In particular,
`github-actions[bot]` is never mapped globally to Anthropic.

## Evidence model

Add an append-only exact-head provenance record beside `dieter_pr_builder_heads`. Each record contains the pull
request, exact head SHA, provider, runner lane and worker/build identity; the GitHub workflow ID and run ID; the
workflow path and triggering actor returned by GitHub's API; the evidence kind; and the time it was verified.
Conflicting provider records make the head ambiguous and unusable. A later head gets no evidence automatically,
except for the existing unchanged-merge carry-over rule.

There are three accepted evidence paths:

- **Dieter Chat workflow:** the build-token callback already identifies the build and its GitHub run. When the build
  names a pull request, Dieter reads that pull request's current head and the run from GitHub, checks that the run is
  this repository's `claude-chat.yml` run for that build, and records the build's provider for that exact head.
- **Authenticated agent workflow:** `pr_review_register_builder` keeps using the signed-in agent role, but verifies
  an exact GitHub workflow run supplied by the caller. The run must belong to this repository, be a configured
  provider-owned workflow, be started by an allowed authenticated actor, and be linked to the same exact head.
  This covers scheduled/manual Claude work with no Dieter build row without trusting its prose or author name.
- **Refresh merge:** a generic workflow-bot commit is neutral only when GitHub proves it is a two-parent merge, one
  parent has trusted provenance, the other is the then-current base commit, and the risk gate's canonical PR diff
  fingerprint is unchanged. The carried provider set comes from the parent; the bot is not assigned a provider.

Known linked provider accounts remain valid evidence for their own commits. An unknown bot, a run for another
workflow or repository, a moved head, a stale run, an actor mismatch, a missing parent/fingerprint, or conflicting
evidence fails closed with a specific audit reason.

## One shared decision

Put resolution in `core/coordination/` and use the same resolver from `pr_review_queue`, `pr_review_claim` and
`pr_review_submit`. It returns either a provider set plus evidence, or a structured refusal. Queue and submission
must therefore agree: a head shown to a reviewer can be submitted under the same evidence unless its head or
evidence changed.

The resolver checks every commit in the pull request. Human commits without a mapped provider do not invent a
provider. Known provider commits add that provider. Workflow-bot commits require exact-head evidence or the narrow
refresh-merge proof above. If code commits came from multiple providers, a reviewer must be independent of all of
them. The builder provider is also included even when GitHub presents the workflow commit under a neutral bot.

## Repair and audit

Add an idempotent reconciliation operation for open high-risk pull requests. It re-reads GitHub and writes only
evidence that passes the rules above; it never edits commits, labels a provider from prose, or overwrites a
conflict. Queue/claim may invoke this safe repair once when a head lacks evidence. The record keeps the verified
GitHub URLs and rejection code so a refusal can be diagnosed without guessing.

Existing #224 registrations remain readable. They are accepted only when they already name the exact head and
provider; new workflow-backed registrations use the stronger run fields. No existing review is rewritten.

## Phases

1. **Exact-head records:** add the evidence schema, GitHub verification helper and authenticated recording paths.
2. **Shared resolver:** make queue, claim and submission use one provider/contributor result with explicit refusal
   reasons, including mixed-provider and unknown-bot cases.
3. **Refresh carry-over:** recognize only unchanged, verified `refresh-prs` merge commits and preserve the parent
   provider set without treating the generic bot as a provider.
4. **Reconciliation and live check:** safely repair eligible open heads, then demonstrate that queue and submission
   agree for both provider directions and that stale, spoofed and conflicting evidence stays blocked.

Phases 1–3 belong in one pull request because exposing a partially trusted evidence path would either remain
unusable or weaken only one side of the gate. Phase 4's live check happens after that pull request is independently
reviewed, merged and deployed.

## Regression coverage

Studio #267's tests and `tests/studio_reports/267.json` will cover:

- a Claude Chat workflow-bot head with an exact build/run link accepts a Codex review and rejects Claude;
- an authenticated Claude workflow with no Dieter build row can establish exact-head evidence;
- queue, claim and submit resolve the same providers and rejection reason;
- a changed head, stale or unrelated run, unknown bot, editable label/name, actor mismatch and conflicting evidence
  all fail closed;
- known Codex and Claude author accounts continue to work;
- mixed-provider code requires a provider independent of every contributor;
- an unchanged `refresh-prs` merge carries provenance and review eligibility, while a changed diff or ordinary bot
  merge does not.

The full unit suite runs before the implementation pull request is made ready. Because it changes the independent
review gate, that pull request is `risk-high` and must receive a passing review from another provider before merge.
