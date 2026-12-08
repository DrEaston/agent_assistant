# COROS-first workouts in Trainer

Studio report #107 asks Trainer to treat COROS as the record of workouts captured by the watch and Strava as a
supplement for activities COROS does not have, especially Zwift rides. The existing COROS connection already has
most of the pieces, but the live activity-list response is text that does not contain a usable date. Dieter mistakes
digits in the COROS label ID for a date, filters those rows out before reading their downloaded FIT files, and leaves
the canonical `trainer_imported_workouts` log entirely on Strava.

The change belongs in Trainer. `trainer_imported_workouts` remains the one canonical workout log used by weekly
miles, load, speed, leg load, injury exposure, and capstone labels. COROS does not get a parallel reporting path.

## Intended result

- A watch-recorded activity appears once in `trainer_imported_workouts`, with `source = 'coros'` and the start,
  sport, distance, duration, heart rate, laps, and streams read from its FIT file.
- When the same activity exists on Strava, the canonical COROS row keeps the Strava activity ID and Strava-owned
  labels: title, description/raw label fields, workout category, perceived exertion, gear, and other annotations.
- A Strava activity with no same-sport COROS match remains a normal Strava row. This includes Zwift/VirtualRide.
- Existing history before the COROS connection remains unchanged. The repair is bounded to activities at or after
  the saved COROS takeover time.
- Log and run views continue to use the canonical table and show the row's actual source, so downstream totals do
  not double-count anything.

## Implementation

### 1. Make FIT files authoritative

Update `apps/trainer/coros.py` so a listed activity does not need a trustworthy list date before Dieter can process
it. A valid list date can prioritize downloads, but an unknown or invalid date must remain eligible. After reading a
FIT file, overwrite the COROS staging row's `day`, `started_at`, `distance_m`, and `seconds` with values derived from
the FIT session. Sport comes from the FIT session as it does today.

Tighten the text-list parser so it only accepts a real calendar date adjacent to the activity and never interprets
digits inside `labelId` as a date. Preserve the raw list response for diagnosis.

Add a repair path for staging rows that already have `fit_key`/`fit_bytes` but bad or empty metadata. It reads the
saved blob through the existing blob store, fills staging metadata from FIT, and imports the activity if its FIT start
is at or after the takeover time. If an old blob is unavailable, clear only its saved marker so the normal bounded
COROS download queue can fetch it again. The repair remains subject to the existing per-pass and daily limits.

### 2. Match by time and sport, then merge

Replace the current time-only lookup with one shared matcher used in both directions. A match requires:

- start times within five minutes; and
- compatible normalized sports (`Run` with run, `Ride`/`VirtualRide` with ride, and likewise for other known
  sports).

Choose the closest compatible start when more than one candidate exists. This prevents a run and ride started near
each other from being merged. Add tests at the boundary and for simultaneous different sports.

When COROS arrives after Strava, create/update the COROS canonical row, copy the Strava-owned metadata, move existing
workout relations (shoes, reflections, check-in skips), then mark the old Strava row replaced as today. When Strava
arrives after COROS, update the matching COROS row's Strava-owned metadata instead of skipping the event outright.
Strava deletion must clear or mark only the linked Strava metadata; it must not delete the COROS workout.

Add nullable linkage fields to `trainer_imported_workouts` for the counterpart Strava activity ID and its last
metadata payload. Keep COROS's label ID as the canonical row's `external_id`, because COROS streams and speed rows
already key on it. The explicit Strava link lets later webhook updates find the COROS row without changing existing
speed, ride, or relation keys. Schema changes are additive and created through Trainer's existing first-use setup.

The metadata merge must preserve at least title, description/raw fields used by capstone labels,
`workout_category`, `perceived_exertion`, gear, and the Strava activity ID. COROS remains authoritative for measured
facts such as start time, activity type, distance, duration, elevation, heart rate, laps, and streams.

### 3. Keep all consumers on the canonical row

Audit Trainer queries that explicitly require `source = 'strava'`, especially capstone label refresh and stream
analysis. Change those that mean “a workout with Strava labels” to accept the linked COROS row, while leaving code
that truly calls the Strava API restricted to Strava-backed/linkable activities. Weekly mileage, load, leg load,
injury exposure, shoes, run pages, and ride pages continue reading the non-replaced canonical rows.

The log already exposes `source`; add or adjust only the data passed to its existing source label if needed. This
plan does not redesign the page.

### 4. Tests and rollout checks

Extend `tests/test_trainer_coros.py` and the relevant Strava/capstone tests to cover:

- a text response containing only label and sport does not invent a date;
- a row with no list date is downloaded and gets correct FIT-derived date, time, distance, and duration;
- a previously saved FIT staging row is repaired without another download;
- COROS replaces only a same-sport Strava workout within the time window;
- the COROS row keeps the Strava ID, title, description, category, perceived exertion, gear, and relations;
- a later Strava update refreshes those labels without creating a second workout;
- a Strava-only VirtualRide remains in the log;
- pre-connection history is untouched; and
- weekly mileage/load, speed, leg load, injury exposure, and capstone labels count the merged workout once.

Run the full unit suite. After deployment, run a forced COROS catch-up and inspect the live Trainer log plus database
summaries: recent watch runs should be COROS rows with correct local dates and retained Strava labels, Zwift should
remain Strava, no active same-sport pair should start within five minutes, and recent weekly totals should not rise.
Check recent application errors after the catch-up. The repair is resumable, so a failed pass can safely continue on
the next one without deleting or rewriting pre-connection history.

## Delivery sequence

This plan is the plan-first pull request. Once merged, the next Studio run implements the four sections above in one
code pull request and performs the live catch-up and verification after deployment. No decision is waiting on Curtis:
the report already specifies COROS priority, Strava-only fallback, retained Strava labels, and unchanged history.
