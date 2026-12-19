# Dec. 19, 2026: idle Codex lanes behind a held pull request

## Classification

Capacity/dispatch incident, not a worker outage. No approval, security hold, spending gate, or manual pause was
bypassed.

## Timeline and evidence

- At 06:18 America/Phoenix, both configured laptop Codex slots were healthy and idle.
- Build 955 for Studio #283 conflicted with stopped build 957's active `.github/workflows/deploy.yml` claim.
- Build 957 had produced pull request #670. At the observation time GitHub reported it open and mergeable, with CI
  and its risk label successful, preview skipped, and no independent review recorded. Its `hold` and `risk-high`
  labels were expected production-security gates, not a stale lock.
- The other named work was not immediately dispatchable: Studio #236 still had open pull request #629 and a
  no-incremental-spend approval requirement; #256 depended on #253 and #266. Studio #204 had an unfinished
  simulation/evidence phase, but the incident snapshot did not retain a scheduler decision for it, so no more
  specific eligibility claim can be made after the fact.
- Pull request #670 merged at 06:22:52 America/Phoenix (13:22:52 UTC). A later worker status check showed both slots
  healthy and occupied. This bounds the observed starvation interval; it does not turn the earlier hold into an
  outage or prove why #204 was absent from the queue.

## Scheduler review

The scheduler treats these as separate decisions:

1. `report_wait_reason` leaves the report owning an open pull request alone.
2. File claims block only work whose claimed paths overlap the holder.
3. `idle_pick` records the conflict in `why_not` and continues scanning reports in priority order.
4. With two live Codex slots, one held candidate does not consume either slot; an independent eligible product
   report can still be queued and claimed.

The regression test `test_a_held_build_does_not_starve_independent_codex_work` covers that combination directly.
No scheduler defect was reproduced, so this incident adds no retry, approval bypass, or broad routing change.

## Follow-up rule

If this recurs, capture the Now/worker status and the picker's eligibility reasons before the held pull request is
merged. A recurrence where an independent report is shown eligible but no build is queued is evidence for a narrow
scheduler fix; an absent historical eligibility snapshot is not.
