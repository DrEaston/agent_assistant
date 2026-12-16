# Merge rules that match the risk of the change

Studio report #224 (Dec 13, 2026). This is part of the build system redesign (`docs/build_system_redesign_plan.md`)
and goes after #223, which put "test main before every deploy" live. Today every pull request with green `ci` merges
itself the same way. With Codex, Duet and Claude Code merging in parallel, a wrong change to the build system, to
spending or to saved data costs the most. So those changes get a second look by an agent from a different provider
before they merge. Everything else keeps merging on green.

**Intake:** this belongs to the existing build system. The risk rules are a small script next to `merge_gate.py`.
The review records live with agent coordination in `core/coordination/`. There's no new app and no new page.

## Outcome

- Every pull request gets a risk label (`risk:low`, `risk:normal` or `risk:high`) worked out from the files it
  changes. The label shows on the pull request, and the build's Studio report gets one note with the level.
- `risk:low` and `risk:normal` merge on green, as today.
- `risk:high` merges only after a passing review by an agent from a different provider than the one that built it.
  A new push needs a fresh review, except for a conflict-free merge of `main` whose pull-request diff is unchanged.
  A failing review holds the merge, and the reason goes on the report.
- The `hold` label and the safety-workflow rule (deploy, undo, automerge wait for Curtis) stay exactly as they are.
- CLAUDE.md lists the rules and the file list, so every agent follows them.

## Risk levels

One tested registry in `.github/scripts/merge_risk.py` decides the level. It reads the changed paths and, for the
schema check, the added lines of the diff. The highest match wins.

- **high**:
  - Build and routing logic: `core/chat/` (builds, lanes, usage gates, scheduler, routes) and `apps/pipeline.py`.
  - Merge and worker scripts: `.github/scripts/`, and workflows other than the three safety ones.
  - Saved data: `database.py`, any `store.py`, and any diff that adds `CREATE TABLE`, `ALTER TABLE` or `DROP`.
  - Money and spending: paths matching `usage`, `credit`, `spend`, `billing`, `payment`, `checkout`, `order` or
    `instacart`.
- **low**: every changed file is under `docs/` or `tests/`, or is a `*.md` file. A comments-only change can't be told
  apart from a code change by its file list, so it counts as normal.
- **normal**: everything else.

An unknown or unreadable diff counts as high, never low.

## Who may review

Providers are companies, matching the provider records in #216: Anthropic (Claude Code, Claude Duet), OpenAI
(Codex, ChatGPT), Google (Antigravity, once #208/#222 bring it in). The builder is the runner recorded on the build
whose pull request it is (#215's runner record). A Codex build can be reviewed by Claude Code or Duet. A Claude
Code or Duet build can be reviewed by ChatGPT or Codex. If no build is recorded for the pull request (for example, a
person opened it), any agent may review it.

A review counts only for the head commit it names. A new push needs a new review, except when the new head is a merge
commit with the reviewed head as a parent and the canonical pull-request diff has the same fingerprint. That narrow
exception lets GitHub merge `main` into a reviewed branch without making the same work cycle through review again;
any changed pull-request line or ordinary push still needs a fresh review. Reviews use agent time like any other work,
under the allowances in #216.

## Records and tools

The additive table `dieter_pr_reviews` holds: pull request, head commit, risk, builder provider, reviewer role and
worker id, verdict (`pass` or `fail`), what was checked, notes, and time. It's made on first use and saved with
`db._commit()`.

Connector tools (the role comes from the sign-in, as with `coord_*`):

- `pr_review_queue`: high-risk pull requests waiting for a review, with builder, risk reasons and the report.
- `pr_review_submit`: verdict for one pull request at one head commit. It's refused when the reviewer's provider
  is the builder's, or when the commit isn't the pull request's current head. A `fail` adds a note on the report
  ("Held: review by <role> found ...") and a coordination message to the builder's role.

Internal endpoint for the workflow, signed with the build token like `/chat/api/main-test-failure`:
`POST /chat/api/pr-merge-check` with the pull request, head commit, risk and reasons. It records the level on the
build (one report note per pull request and level) and answers `{"ok": true}` for low and normal. For high, it
answers ok only when a passing review exists for that head commit. Otherwise it answers with the reason.

## Gate in automerge

After the existing hold and safety checks and before `merge_gate.py`, `automerge.yml` runs `merge_risk.py`, sets the
risk label, and calls `/chat/api/pr-merge-check`. A high pull request without a passing review gets one comment
("Waiting for an independent review: ...") and isn't merged. When a review passes, Dieter immediately re-runs the
pull request's latest `ci`, so the next automerge run picks it up; the scheduled recheck remains a fallback. If Dieter
can't be reached, a high pull request isn't merged.

**Waiting too long (default, he can change it):** if no review arrives within 30 minutes, Dieter sends the agents one
escalation (no push to Curtis: a missed review is theirs to fix, Studio #254). Merged and closed pull requests leave the review line. The pull request never merges without a review. He can still merge it himself with
"merge <number>".

This gate depends on reviews actually happening. The 30-minute alert makes sure a high-risk change never just sits
there unnoticed even if every eligible provider is unavailable.

## Phases

1. **Plan:** this document.
2. **Records:** `merge_risk.py` with tests, plus the review table, the two tools and the merge-check endpoint, with
   tests. No workflow changes, so nothing is gated yet. Merges on green.
3. **Gate:** wire the risk label and the merge check into `automerge.yml`, and add the rules to CLAUDE.md. Opened with
   the `hold` label, and Curtis merges it.
4. **Check live:** after his merge, confirm a docs-only pull request merges on green, and that a high-risk pull
   request waits for a review and then merges once the review passes.
5. **Reviewer capacity:** keep independent reviews moving even when every coding slot is occupied. This is a
   recovery phase added after the live gate exposed a scheduling deadlock; it does not change which reviews count.

## Reviewer capacity recovery

The live gate can correctly hold a high-risk pull request and still stop all delivery: review work currently has to
wait for an ordinary coding slot. When all eligible cross-provider slots are building, no reviewer is started, the
held pull requests cannot merge, and their reports remain ineligible. Expired coding leases do not reliably help
because the next ordinary build can take the freed slot first.

Reviews become their own work type with their own short lease. They share each provider's existing allowance but do
not consume a coding slot. A provider adapter polls for review work as well as builds and may run one review beside
its coding work. The server hands out only a pull request that the adapter's authenticated provider may review, and
the review still has to be submitted through `pr_review_submit` for the exact current head. A changed head expires
the task; the worker fetches no replacement identity from branch names, pull-request text or commit text.

The reserved review share is bounded and configurable. By default, at most one reviewer task runs per provider and
review work may use no more than 10% of the provider's measured allowance window. It never uses Curtis's personal
reserve, turns on usage credits, increases slots, or adds spending. When the allowance reading is unknown, stale or
inside the personal reserve, no new reviewer starts. The Now page shows the review capacity, active lease and the
reason it is idle, using the same allowance readback as coding work.

Each eligible high-risk head wakes cross-provider reviewer adapters immediately, with the ordinary periodic poll as
a fallback. Claims are atomic and expire after 15 minutes. A worker renews its own lease while reviewing; an expired
or failed attempt returns to the queue with bounded backoff. After three failed attempts or four hours without an
eligible provider, the existing overdue escalation names the blocker. Retries never relax provider independence or
allow the builder's provider to claim the task.

Implementation stays shared: the review-task store and admission decision live in `core/coordination/`; runner
claim/renew/finish endpoints live beside the existing runner routes; each provider adapter supplies only the small
piece that starts its agent with the review prompt. A future Google adapter uses the same endpoints by reporting its
authenticated provider and allowance state.

Regression checks cover: a reviewer claim while all coding slots are occupied; one active review per provider;
atomic competing claims; same-provider refusal; exact-head expiry; lease recovery and bounded backoff; unknown,
stale and reserve-bound allowance refusal; no coding-slot consumption; and visible idle/active state. The live check
queues high-risk heads from both provider directions, confirms a cross-provider reviewer wakes while coding slots
are full, and confirms a pass merges while a fail remains held with its reason.

## Tests

`tests/test_studio_224.py` covers: risk levels for each path family and the schema rule; an unknown diff counts as
high; the same provider can't review; a review for an old head doesn't count; a failing review holds and notes the
report; the endpoint needs the build token; low and normal pass the check. `tests/studio_reports/224.json` lists them.

## Recovery gaps found live

The live checks on Dec 14 added three idempotent recovery rules without weakening independent review:

- A pull request is risk-labelled and, when high, queued for review as soon as it opens or changes, while CI runs.
  The early workflow uses the ordinary pull-request event, is limited to branches in this repository, and checks
  out trusted `main`; this avoids the platform startup failures seen with its original target-event trigger.
- A clean branch that falls behind `main` is updated automatically and gets an explicit CI run; an unchanged
  conflict-free merge of `main` may inherit the prior passing review under the rule above.
- A continuation build ignores claims held by an earlier build for the same work, while those claims still block
  unrelated work. The hourly tick also syncs GitHub pull-request state so merged or closed work releases claims
  without somebody opening Studio Now.
- A failed review of the current head re-queues its Studio report for a correction build even while the held pull
  request remains open. A failure on an older head does not re-queue work after a correction has been pushed.
