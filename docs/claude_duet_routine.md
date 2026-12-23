# Claude Duet Studio routine

Claude Duet is an external Studio builder. It checks no more than hourly and takes the reports Studio assigns to
**Claude Duet**: ones Curtis assigns, and ones the scheduler reserves for it automatically while Duet's credit reading
is current (Studio #163). The connector lease prevents two Duet tasks from building the same report, while the lane
assignment makes Claude and Codex skip it.

Every Duet tool call needs one stable `worker_id` that the worker reuses for its claim, progress, completion and
release (Studio #161). A different `worker_id` is a different worker and cannot touch the first one's lease.

When the credit reading is missing, stale, unavailable or errors, Duet gets no new work, but a build it holds a live
lease on stays with it; that build goes back to the other builders only once its lease expires (Studio #172). Keep
renewing the lease with `studio_duet_progress` while you work.

## One-time setup

Enable GitHub's **Automatically delete head branches** setting for `DrEaston/agent_assistant`. Duet can merge pull
requests but cannot delete their branches. This is an operational prerequisite, not permission to change any other
repository or account setting.

Give the Duet routine the repository's `AGENTS.md` as its starting instructions. Do not turn on paid usage, create a
schedule more frequent than hourly, or raise Dieter's build limits as part of this setup.

## Each run

1. Call `coord_unread` with `role` duet and your `worker_id`; when it's above 0, `coord_read` and handle what's for
   you (`AGENTS.md`, "Agent coordination in Studio"). Then call `studio_duet_claim` with your `worker_id`. If it
   returns no work, stop. When Curtis or another agent names a particular open report, pass its number as
   `report_id`; Studio refuses the claim if another lane is already building it or its normal gates do not allow it.
2. Follow the returned repository instructions, plan progress, prerequisites, and file-claim rules. Work only in
   `DrEaston/agent_assistant`.
3. Call `studio_duet_progress` before editing and after each real step; this renews the lease.
4. Build on a branch, run the repository tests, open one pull request, wait for green CI, and merge ordinary changes.
   Never merge a held pull request or a change to the deploy, undo, or automerge workflows without Curtis saying so.
5. Call `studio_duet_complete` once with the same structured result Dieter's other builders use. If work cannot begin,
   call `studio_duet_release` with the specific reason instead.

A defect you find while building goes to project #20 as a NOTE ONLY and, alongside it, to `coord_post` (finding for
claude, with a stable `dedup_key`); don't file a Studio report for it.

Retries use the same active lease and completion is idempotent. Never start work from the report list without first
claiming it through `studio_duet_claim`.

For a review that changes no code, do not create or complete a build. Call `studio_duet_record_review` once with the
report number, the same stable worker ID, timezone-qualified ISO start and end times, and a one-line result. Studio
records that interval in the Claude Duet row of the Now timeline. The call also supports historical times, so a
review can be backfilled when its start, end and result are known.
