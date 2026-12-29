# Trainer rebuild pace and hybrid bike weeks (Studio #435)

Keep this in Trainer's existing block planner. The same weekly calculation should feed
the preview, coach review and accepted schedule. Never change existing plans on preview.

## Calendar decision

The current calendar rejects a bike session and discards miles for every non-run.
The planner passes each session to PlanStore.add_session after it starts saving a week.
Adding rides to the draft alone could therefore leave a partly saved week.

Recommend separate Ride entries with their own distance and completion switch. This
extends apps/trainer/plan.py and the session editor beyond the three planner files.
The alternative keeps each ride in the details of its paired easy run, with a single
completion switch for both. Both choices schedule rides in the preview. Only the first
can track a missed ride separately. Ask in Studio before changing saved sessions.

## Delivery order

### 1. Record the plan (plan)

Record the calendar choice in Studio. Ship the remaining steps together with tests
once the choice is known. Keep all examples synthetic.

### 2. Correct completed history (history)

- In multiweek.history_anchors use the earlier of the requested Monday and the current
  Monday on Trainer's local clock as an exclusive end. Bucket the preceding 52 weeks
  once per athlete. Include zero weeks in 4 and 12 week averages and annual miles.
  Take the best consecutive three-week average wholly inside the last 26 weeks.
  Count distinct weeks with running in the last 12 for eligibility.
- Apply the existing AI source filter before aggregation. Use COROS, FIT and manual
  distance only, with stimulus-v1 for effort. Never include Strava. Share one ride
  predicate with ride_week_evidence covering bike and ride categories plus Ride,
  VirtualRide and cycling. Count each activity once. Keep the explicit week lookup
  independent of the completed-history cutoff. Return recent COROS bike miles/week.
- Test a future start midweek, an older backdated start, Sunday and Monday boundaries,
  sparse history, another athlete, excluded sources and a peak outside the old window.

### 3. Rebuild and gate pace (pace)

- Standard is the default. For a short dip with sustained running and cycling, blend
  the 4-week average, 12-week average and proven peak (initial weights 60/25/15).
  Require a positive recent base, annual weekly average at least 70% of peak,
  a stronger 12-week average and rides in at least two of the last four weeks.
  Limit the uplift to 25% of recent mileage, 5% for mild symptoms. Keep the old
  cautious path for sparse history, prolonged gaps and Conservative pace.
- On eligible Standard build weeks add 4 miles below peak, 3 for mild symptoms.
  Above peak use 5% growth and stabilize in race preparation after reaching the
  intended ceiling. Keep mild builds at or below proven volume. Preserve down weeks,
  tune-ups, taper and time limits. Resume from the last build, not the down week.
  Allow explicit starts through proven peak and peak requests through the greater
  of 135% of proven volume and 55 miles. Never let overrides create evidence or
  bypass symptom holds. For unrestricted build weeks use a long-run floor of the
  smaller of 6 miles and 35% of the week, subject to available time.
- Require positive proven volume, at least eight recent running weeks, a completed
  four-week average at least 75% of peak and no unresolved symptoms for Ambitious.
  Use 4.5 miles below peak and 6% above. Evaluate from stored evidence and current
  constraints on every preview. A forced locked choice becomes Standard with a reason.
  Active or worsening symptoms hold volume and remove fast work regardless of pace.
- In routes.py and trainer_multiweek.html show annual mileage, pace, disabled reason
  and accurate override hints. Test both sides of each gate and forged submissions.

### 4. Schedule rides and verify acceptance (hybrid)

- Default to run_focused. Offer hybrid_bike and impact_protected with optional peak
  bike miles prefilled from recent COROS rides. Ignore that field in run-only mode.
  Show Bike and Run-Eq columns only for cross-training. Calculate run equivalents
  as run miles plus easy outdoor miles / 4 plus tempo or indoor miles / 3.
  Explain the estimate and keep it separate from actual running and recorded activity.
- In Hybrid subtract half the peak bike credit from the automatic run peak. In
  Impact Protected subtract the full credit. Scale the start consistently. Build rides
  from about two thirds of the bike target, ease off on down weeks and reduce late
  race-specific volume before taper. Schedule structured efforts on easy days away
  from key runs, long runs, races and rest days. Report any unplaced distance.
  Recompute week and blueprint totals from scheduled work after adjustments.
- Implement the selected calendar representation. Validate all selected weeks before
  writing any. Preserve requires_approval, coach restrictions, conflicts and partial
  acceptance. Test old drafts, round trips, bike-only completion where supported,
  and that ride miles never inflate run totals.
- Exercise a synthetic 13-week 5K with a 40-mile proven peak and a short dip.
  Check a low-20s start, near-proven volume by weeks 6-7, low-40s peak, two taper
  weeks, a lower mild peak and roughly 35 running plus 60 easy bike miles for
  50 equivalent miles in Hybrid. Run Trainer and design-rule tests. Verify deploy,
  signed-in preview where available and recent Studio errors without saving a plan.
