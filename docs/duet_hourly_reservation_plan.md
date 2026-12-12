# Hourly Claude Duet reservation without queue stalls

Studio report #169 (Dec 12, 2026). This follows the automatic Duet lane from #163 and replaces #119's temporary
ten-minute fallback. It stays inside the shared build scheduler: Duet remains an extra lane, while Claude and each
live Codex worker keep their own capacity.

## What is happening now

The scheduler already gives Duet at most one queued or working build. The idle picker then asks `_codex_busy()`
whether Codex has room. That check treats **any** queued build as Codex work, including the queued Duet reservation.
With Codex selected as the background runner, one waiting Duet build therefore closes the picker before it can
queue ordinary Codex work. The ten-minute fallback in #119 eventually frees that build, but it both wastes the
reserved hourly Duet opportunity and leaves Codex idle in the meantime.

## Design

Use a deadline tied to Duet's real polling schedule, and account for runner capacity by lane.

- When Dieter reserves a build for Duet, persist a `duet_reserved_until` deadline just after the next hourly
  `:33 UTC` wake-up. Use a five-minute claim grace period. A reservation made immediately after a wake therefore
  waits at most about 65 minutes; one made later waits less. Persisting the deadline makes recovery deterministic
  across deploys and makes the boundary visible in tests and build history.
- Duet may still hold only one queued or working build. A fresh, current credit reading with an end time after the
  reservation deadline is required to create the reservation. If the reading becomes stale or unavailable, or
  the credit ends first, recovery happens immediately rather than waiting for the deadline.
- A queued Duet build consumes only Duet capacity. `_codex_busy()` counts queued or active Codex work, not work
  whose `builder_lane` is `claude_duet`; the ordinary picker can therefore queue the next eligible report for an
  idle Codex worker during the same pass. Existing area, repository, approval, execution-requirement, and file-claim
  gates still serialize work that genuinely conflicts.
- At the deadline, the next Codex check-in or picker pass atomically changes both `model` and `builder_lane` to the
  selected fallback lane, clears the report's Duet assignment, and may claim the work. Every transition keeps
  `model == builder_lane`; no intermediate mixed attribution is exposed.
- Keep the wake minute and grace period as named scheduler constants. This is more direct and less fragile than a
  general calendar service for the one fixed external poll, while the deadline helper can accept another schedule
  if a future external runner needs one.

This is preferable to reserving a permanent scheduler slot: the reservation belongs to the Duet lane, not to one
of the three ordinary build slots. It also improves on a fixed 10- or 70-minute timeout because each build waits
for exactly one known opportunity to be claimed.

## Delivery

1. **Plan the reservation.** Record the observed stall, the next-wake deadline, lane-specific capacity, fallback
   invariants, and the checks below.
2. **Implement and prove it.** Add the additive deadline storage and helper, make Codex capacity lane-specific,
   update Duet recovery, and add Studio #169 regression coverage and manifest registration. Run the full unit suite,
   then check live build state after deployment; no synthetic live report is required if that would consume a real
   Duet credit opportunity.

## Regression checks

- A Duet reservation made before and after `:33 UTC` expires five minutes after the next wake and never waits more
  than 65 minutes.
- A fresh queued Duet build and an idle Codex worker cause the picker to queue a second, non-conflicting report for
  Codex immediately.
- The one-Duet-lease cap and ordinary maximum-running limit remain independent.
- Same-area and overlapping-file claims still block parallel dispatch even when lane capacity exists.
- A claim before the deadline keeps the Duet attribution; a missed deadline falls back once and can be claimed by
  an eligible Codex worker.
- Stale or unavailable credit and credit ending before the next wake fall back immediately.
- Creation, claim, recovery, and completion always store matching `model` and `builder_lane` values.

This changes no account, credit, usage, concurrency, deployment, rollback, or merge setting.
