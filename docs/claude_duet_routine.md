# Claude Duet Studio routine

Claude Duet is an external Studio builder. It checks no more than hourly and only takes reports Curtis explicitly
assigns to **Claude Duet**. The connector lease prevents two Duet tasks from building the same report, while the lane
assignment makes Claude and Codex skip it.

## One-time setup

Enable GitHub's **Automatically delete head branches** setting for `DrEaston/agent_assistant`. Duet can merge pull
requests but cannot delete their branches. This is an operational prerequisite, not permission to change any other
repository or account setting.

Give the Duet routine the repository's `AGENTS.md` as its starting instructions. Do not turn on paid usage, create a
schedule more frequent than hourly, or raise Dieter's build limits as part of this setup.

## Each run

1. Call `studio_duet_claim`. If it returns no work, stop.
2. Follow the returned repository instructions, plan progress, prerequisites, and file-claim rules. Work only in
   `DrEaston/agent_assistant`.
3. Call `studio_duet_progress` before editing and after each real step; this renews the lease.
4. Build on a branch, run the repository tests, open one pull request, wait for green CI, and merge ordinary changes.
   Never merge a held pull request or a change to the deploy, undo, or automerge workflows without Curtis saying so.
5. Call `studio_duet_complete` once with the same structured result Dieter's other builders use. If work cannot begin,
   call `studio_duet_release` with the specific reason instead.

Retries use the same active lease and completion is idempotent. Never start work from the report list without first
claiming it through `studio_duet_claim`.
