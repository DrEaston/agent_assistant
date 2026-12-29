# Missing watch segments on synced runs (Studio #434)

Trainer already owns the run log, shoes and speed calculations. Keep this feature in Trainer.
Use one read-time calculation for the page, connector and summaries so that clearing an addition
restores the current watch values everywhere. No changes to sync, streams or provider records.

## Decision before implementation

How should Trainer count recovery between manual repetitions? Four 400 m repetitions in 90 seconds
with 60 seconds between them take nine minutes, six spent running. Recommend showing all nine in
the set duration and using six for moving pace and training load. Alternatively count all nine
toward pace and load for active recoveries. In either case count only three rests, award speed
points only for work, and never infer recovery distance. A separately entered recovery jog
supplies its own distance and time and must not also be entered as rest. Preserve the recorded
elapsed clock separately since a watch pause can already include the gap.

## Delivery order

### 1. Record the plan (plan)

Capture the recovery decision in Studio before changing saved data or the page. The remaining
steps can ship together with their tests.

### 2. Store and retrieve additions (store)

- In apps/trainer/run_supplements.py follow race_result.py. Create tr_run_supplements on first
  use with a row id, user_id, run external id, stable order, placement, normalized metres and
  seconds per repetition, repetition count, rest_seconds, label, notes and entry timestamp.
  Keep steady segments distinguishable from intervals. Index by owner and run. Commit through
  db._commit(). Validate the entire batch before replacing anything.
- Resolve the owner's live run by run_id, local date with optional time, or latest=true. Require
  one selector and return choices without writing for ambiguous dates. Reject non-runs and
  inaccessible records. Use sessions.aliases for both reads and writes, never session grouping
  (a warm-up and a race can be different runs). Resolve the live copy after source_policy
  filtering. Count each stored row once per linked run, even when both ids appear in a query.
  Test a Strava addition before COROS replacement and another sync after replacement.
- Provide save, list, replace, remove, clear, totals_for_run and batched totals_by_external_id.
  Authorize changes by owner and linked run even for a single row id. Never copy additions into
  trainer_imported_workouts or tr_run_speed.
- Accept two of distance (miles, km or metres), duration (seconds or M:SS), and pace (M:SS per
  mile). Validate finite positive values, unit conflicts, seconds fields and placement. Intervals
  take positive integer reps, distance, time or pace per rep, and optional nonnegative rest.
  Keep precision until display. Test a two-mile prepend at 9:30 per mile adds 3218.688 m and
  1140 s, invalid replacements preserve data, and another user with the same id sees nothing.

### 3. Calculate totals and load (totals)

- Apply the batch lookup once to eligible runs in strava.log and reuse it in summary. Cover
  analysis overview and week views, session totals and connector reads. Sum raw distances and
  times before calculating pace. Keep the watch date and run count. Use analysis.load's no-HR
  fallback for added minutes separately so recorded heart rate applies only to measured time.
- In speed.py keep measured inputs to model_at, bests, critical speed and D-prime fitting
  unchanged. Build manual=True interval efforts and histogram bins from per-rep speed and
  work time. Combine only at run_load and display time, including weekly, recent and run
  detail. Handle runs without a speed row and missing thresholds without inventing samples.
  Test speed points and near-sprint metres against known thresholds and compare fitted model
  and bests before and after an unusually fast manual set.
- In shoes.py add the distance once to whole-run and default assignments at read time.
  Preserve explicit splits, legacy distances and unassigned runs. Test re-sync, replacement,
  clear and linked copies across all totals. Verify restricted sources remain excluded.

### 4. Connect chat and run detail (surfaces)

- Register owner-only trainer_supplement_run in connector.py with the selectors above,
  segments, replace and clear. Accept a single prepend with miles and pace. Reject conflicting
  operations. Return the updated trainer_run breakdown including watch_miles, added_miles,
  total_miles and added_segments with ids. Test permissions, selection and round trips.
- In runpage.detail and trainer_run.html show Watch, Added and Combined distance, time and
  pace only on supplemented runs. Label manual sets with work and rest, placement and notes.
  Show prepend before and append after recorded work. Label middle as during the run without
  inventing a GPS location or timestamp. Keep charts measured. Provide owner-only POST
  actions in routes.py to remove one addition or clear all. Test isolation and restoration.
- Run focused Trainer tests and tests/test_design_rules.py. Check a synthetic run before and
  after adding, replacing and clearing via chat and the page. Verify deployment and recent
  errors. Record any signed-in checks unavailable to the worker.
