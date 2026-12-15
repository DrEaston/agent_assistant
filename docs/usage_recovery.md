# Recovering a usage-blocked runner (Studio #245)

Connector tools (Studio app, admin only), usable by ChatGPT, Claude, Duet and other authorized agents:

- `studio_usage_diagnostics` (read-only): per runner, each allowance window, its source, age, freshness limit, reset,
  reserve, configured vs actual Codex capacity and the exact blocking reasons. A window a plan never reports (a
  weekly-only plan has no five-hour row) shows `not_applicable_to_plan` and does not block.
- `studio_usage_refresh`: queue a "read usage now" command for a runner. A repeat joins the open one. It carries no
  numbers; it cannot change limits or reserves, spend, or restart builds. Returns a correlation id.
- `studio_usage_refresh_status`: queued, accepted, succeeded or failed, with the audit trail and what the scheduler
  said afterwards.
- `studio_usage_reevaluate`: ask the scheduler to look again with its ordinary rules; never forces a start.

How it works: the PC worker's idle check-in claims the command (`/chat/api/usage-refresh/claim`), runs its own usage
collector, and answers. Dieter calls it a success only when a real new reading from that runner's sources arrived after
the claim. A collector that finds nothing retries (3 attempts, 1 and 3 minutes apart, 10 minute answer timeout) and then
fails with its cause and a push to For you. The hourly usage tick also asks once per 30 minutes for a runner that is
blocked only by a reading more than 15 minutes past its freshness limit.

Not done: refreshing without a PC worker (no provider offers a direct call today), and the live demonstration on a
real blocked lane, which needs the worker updated on the PC.
