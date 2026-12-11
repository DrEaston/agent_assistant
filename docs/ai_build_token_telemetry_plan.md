# Per-build AI token telemetry plan (Studio #136)

## Goal

Show how many AI tokens each Dieter build used, when a runner exposes reliable counts, without treating allowance
movement as a bill or collecting prompts, responses, credentials, or raw session logs. This extends the provider-neutral
usage work from Studio #112: allowance snapshots remain observations, while attributable build usage is a separate
kind of record tied to a Dieter build.

The feature belongs in shared build and usage infrastructure because Studio, Chat builds, Claude cloud runs, and the
Codex laptop worker all need the same record. The Studio timeline will be the first consumer; another app can use the
same store/service methods to summarize build efficiency without knowing a provider's log format.

## What exists now

- `core/usage_monitor/` stores allowance, purchased-credit, and API-spend snapshots. It deliberately does not have
  per-build token events.
- `scripts/collect_ai_usage.py` reads only rate-limit windows from Codex session JSONL or Claude's status line. It
  must not reinterpret a changing allowance percentage as one build's exact consumption.
- `dieter_chat_builds` already owns build identity, report/project links, runner, timestamps, outcome, and pull
  request. The Studio Now timeline reads those rows.
- The Codex laptop worker knows both the Dieter build ID and the Codex session ID. Claude cloud/local paths know the
  build ID, but token fields depend on what their supported runner output exposes.

## Data contract

Add an additive `build_token_usage` table owned by the shared usage monitor. One row is one provider session's latest
cumulative reading for one Dieter build. Its stable identity is `(user_id, build_id, provider, runner, session_id)`;
an upsert replaces that session's cumulative values, so retries and repeated callbacks never add them twice.

The row contains only:

- build ID; provider; runner (`codex_local`, `claude_local`, or `claude_cloud`); provider session ID when exposed;
- model, observed start/end times, duration, and terminal outcome when exposed;
- separate input, cached-input/read, cache-write, output, and reasoning token counts, each nullable;
- collection time, source kind, and an availability/reason pair for unsupported or missing fields.

Counts must be non-negative whole numbers. Text identifiers are length-limited and control characters are rejected.
The ingestion contract has no prompt, completion, tool-call, filesystem path, command, or arbitrary metadata field.
Unknown means `NULL`/“Not available”, never zero. A build total is the sum of its distinct session rows; allowance
snapshots may be shown beside it as observations but are never subtracted to manufacture a per-build count.

## Phases

### 1. `store` — Store and ingest attributable usage

- Add the table, validation, idempotent upsert, build/user ownership check, and read methods in
  `core/usage_monitor/`.
- Add a build-authenticated endpoint alongside the existing build callbacks. Accept the narrow numeric contract only.
- Cover attribution, cumulative updates, duplicate retries, multiple sessions, missing fields, invalid/private-shaped
  fields, and cross-user build IDs.

### 2. `collectors` — Collect supported runner counts

- In the Codex laptop worker, use the App Server session ID already returned at session start and extract only the
  final supported token-usage counters. Post them before the worktree is removed. A failed or interrupted build still
  reports a final reading if one exists.
- For Claude cloud/local, add the same post step only where the runner exposes supported machine-readable counters.
  Record an unavailable reason where it does not; do not parse prose, estimate from file size, or upload logs.
- Keep allowance collection from #112 unchanged and best-effort. Telemetry failure must never fail, restart, or delay
  a build.
- Test successful collection, retries, interruption/failure, missing provider fields, and network failure.

### 3. `timeline` — Show usage and attempt the #117 backfill

- Join usage rows into Studio's existing build timeline/details. Show provider, model, runner, session (shortened),
  duration, outcome, and the separate token categories. Label unavailable fields plainly and keep allowance movement
  described as an observation.
- Add compact build and report/phase summaries without changing the timeline's scheduling or achievement semantics.
- Run a one-time, local-only backfill scanner for Studio #117 builds. It may write a row only when a retained session
  has a reliable session ID/timestamp match to exactly one Dieter build and exposes cumulative counters. Ambiguous or
  absent logs are skipped, and the command reports aggregate counts and reason categories only—never paths or content.
- Tests use synthetic logs for reliable, ambiguous, cumulative, and missing-data cases. The live verification note
  states how many #117 builds were attributable or why none could be recovered.

## Verification and privacy gate

- Add `test_studio_136_...` regression coverage and the Studio regression manifest row with the behavior phase.
- Run the full unit suite before every pull request is merged.
- Verify a synthetic/recent build reaches its own timeline row, a replay does not increase its totals, missing fields
  say “Not available”, and no recent application errors appear.
- Review the schema, endpoint, worker logs, and UI payloads to confirm no conversation text, prompts, responses,
  credentials, raw logs, or local paths can be stored or displayed.

No decision is needed before implementation: the report already chooses conservative attribution, separate token
categories, explicit unknowns, and privacy-preserving collection. Any provider field not supported at implementation
time remains unavailable rather than delaying the other runners.
