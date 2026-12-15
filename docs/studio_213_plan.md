# Studio #213: pause Claude builds and prevent repeat work

## Goal

Protect Claude Code's weekly allowance without stopping Dieter's work. A pause can last until a known reset,
Codex or Duet can keep taking eligible work, the picker does not rebuild an unchanged report soon after a
successful reply, and Assistant can distinguish a current Claude Code reading from a failed refresh.

This belongs in the shared build and usage infrastructure: every app and connector sees the same pause,
eligibility, and usage-source state. The Assistant connector and pages remain thin views of those shared rules.

## Existing pieces to keep

- `core/chat/builds.py` already owns lane pauses, build history, picker eligibility, and handoff.
- `scripts/refresh_claude_usage.py` already reads the unattended Claude OAuth usage endpoint without starting a
  Claude build, and the Codex worker attempts that refresh every 15 minutes.
- `core/usage_monitor/` already records source attempts, successes, and unavailable reasons, and its two-hour
  Anthropic freshness rule is the definition of current.
- Existing daily caps, open-pull-request checks, chained plan phases, answered questions, and explicit Start now
  requests continue to take priority. This change must not turn a cooldown into a permanent block.

## Phase 1 — Reset-aware Claude pause

Key: `reset_pause`

1. Give the shared pause setter an explicit requested-until path, bounded by the existing maximum. The connector
   handoff accepts an optional reset time; automatic limit detection continues to use the provider reset when one
   is supplied and the one-hour fallback only when it is unknown.
2. During the pause, ordinary work is routed to available Codex capacity. Claude Duet keeps its independent
   reservation and rules. Pausing Claude must not rewrite a report's explicit Duet assignment.
3. Handoff queues the newest eligible unfinished work, not only failed Claude attempts. It must reuse the existing
   build/work continuation records, avoid a second active build for the same subject, and preserve the subject's
   branch or pull request.
4. Expose the exact pause-until value and a date-aware label in status/Now so a weekly reset is not displayed as an
   ambiguous same-day time.

Tests cover an explicit multi-day reset, unknown-reset fallback, Codex routing while paused, Duet isolation, and
deduplication of already queued or active work.

## Phase 2 — Event-aware repeat suppression

Key: `repeat_guard`

1. Add one shared eligibility helper for report rebuilds. After a successful `replied` build, the ordinary picker
   suppresses another build of that report for two hours when the report has not changed since that build began.
2. Treat a newer report note/status change, an answered question, an explicit Start now request, or an unfinished
   chained plan phase as new work. These bypass the quiet window. A failed/stopped build is not a success cooldown;
   existing failure and retry rules still apply.
3. Compare durable event timestamps or monotonic database IDs already stored by Studio/build history. Do not infer
   change from prose and do not add a process-local cache.
4. Return a specific picker reason such as `recent successful build; no newer report activity` so Now and logs can
   explain why work was skipped.

Tests reproduce the repeated-build sequence, show that an unchanged report is skipped, and show each real event
that makes it eligible again.

## Phase 3 — Fresh Claude Code usage or a plain reason

Key: `usage_freshness`

1. Keep the lightweight OAuth endpoint refresh in the Codex worker and record every refresh attempt in
   `usage_sources`, including its failure reason. A failed attempt must not overwrite the last successful snapshot.
2. Make the worker retry stale Claude usage on its normal check-in cadence, even while no build is running and
   while Claude itself is paused. Avoid calling Claude Code just to obtain usage.
3. Shape Assistant's AI usage result with the reading age, freshness, last attempt, and the stored unavailable
   reason. When the last success is more than two hours old, show the reason instead of presenting it as current.
4. Keep secrets and raw provider responses out of logs, build replies, and the database.

Tests cover a successful refresh, a failed refresh that retains the prior snapshot and saves a safe reason, a
paused/idle worker refresh, and the exact stale-state data rendered by Assistant.

## Delivery and verification

Each phase adds its focused unit tests. The implementation pull request also adds
`tests/test_studio_213.py` and `tests/studio_reports/213.json`, then runs the complete test suite. After deployment,
verify the connector status shows the chosen pause, an unchanged recently completed report is skipped while a new
event releases it, and Assistant reports either a sub-two-hour Claude Code reading or the refresh failure reason.

No account settings, credits, secrets, safety workflows, or visual redesign are part of this work.
