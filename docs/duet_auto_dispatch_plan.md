# Automatic Claude Duet dispatch

Studio report #163 (Dec 11, 2026). This extends the one scheduler from Studio #151 and the leased Duet lane from
Studio #159/#161. Duet is an extra runner, not a replacement for Claude or Codex.

## Outcome

- A current Claude Duet credit-spend reading whose end time is still in the future lets Always on reserve the next
  eligible Studio report for Duet automatically.
- Duet holds at most one queued or working attempt. Claude and Codex continue independent work at the same time;
  area and declared-file collisions still serialize conflicting work.
- An unclaimed automatic reservation waits through two hourly Duet polls. An expired working lease, an unavailable
  reading, or ended credit atomically returns the attempt to the ordinary Claude/Codex scheduler.
- Missing or stale credit information is conservative: it creates no new Duet reservation.

## Phases

1. **Recognize Duet capacity.** Read the provider-neutral usage history and expose Duet as an eligible runner only
   while the latest credit reading is current and unexpired.
2. **Dispatch in parallel.** Let the shared picker reserve one safe report for Duet while its ordinary Claude/Codex
   lanes continue to fill.
3. **Recover and prove safety.** Return stale or unavailable Duet attempts atomically and cover priority, concurrency,
   approval, capability, area, claim, expiry, and fallback behavior with Studio #163 regression tests.

This changes no account, credit, concurrency-limit, deployment, rollback, or merge setting. Another externally
polled runner can reuse the same availability, capacity, lease, and fallback boundaries.
