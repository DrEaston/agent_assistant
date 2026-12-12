# Training stimulus baseline (Studio #146)

Sent by ChatGPT for Curtis, Dec 2026. Goal: track aerobic, threshold and neuromuscular stimulus over time, for runs
and rides, from his own second-by-second data and measured anchors, without Strava's own scores. Separate from #124
(injury exposure) and #141 (terms review). No GPU, no page changes without his OK, existing metrics untouched.

## What Trainer already measures (inventory, Dec 12, 2026)

| Where | What | Kind |
| --- | --- | --- |
| `analysis.load` | TRIMP-style session load from average HR (or minutes x session weight without HR); fitness (42-day), fatigue (7-day), form | estimated load, one number |
| `speed.fit_critical_speed` | critical speed and D' from his hard efforts in the last 26 weeks | measured fitness |
| `speed.d_prime_used` | metres above critical speed, in D' "tanks" | estimated load, severe domain (runs) |
| `speed.near_top_metres`, `speed.stride_speed` | metres at 90%+ of top speed, stride speed | top-end exposure (runs) |
| `legload.py` (frozen, capstone) | hard efforts 6 s to 3 min, leg load, HR lag, acceleration | descriptive, not validated |
| `rides.py` | normalized power, best 5 and 20 min power, time in HR zones | measured (rides), per ride only |

Missing: time spent in the aerobic and threshold domains (by speed or power, not average HR), a top-end count that
works for rides too, the same definitions for both modalities, rolling histories per dimension, and an explicit
"unknown" when a session can't show a dimension.

## Definitions: stimulus-v1 (`apps/trainer/stimulus.py`)

Per session, time in four domains, each measured against his own anchors:

- aerobic: from a floor (run 60%, ride 45% of threshold) up to 90% (run) or 88% (ride) of threshold;
- threshold: up to 105% of threshold (critical speed for runs, critical power for rides);
- severe: above that, but not near his top end (runs already have D' used for this; kept here as time only);
- neuromuscular: seconds at or above 85% of top speed (runs) or 70% of peak 5-second power (rides).

Heart rate is the fallback for aerobic and threshold (60 / 85 / 92% of max HR); it leaves neuromuscular unknown.
No data, or no anchor, leaves every dimension unknown with a reason. The bands are set by hand and frozen; a change
is a new version (stimulus-v2), never an edit. Nothing is summed across dimensions or across runs and rides.
Rolling histories (7 and 42 days) total each dimension per modality and count the sessions that couldn't measure it.

## Steps

1. **Definitions and synthetic tests** (this pull request): `stimulus.py`, tests for easy, threshold, sprint and
   mixed sessions, rides, heart-rate-only, missing data, gaps and rolling windows. Nothing reads his data yet.
2. **Read his stored data**: a read-only function that runs stimulus-v1 over the series Dieter already keeps
   (`tr_run_speed` for runs, `tr_ride_series` for rides) with anchors from `speed.py` (critical speed, top speed),
   `rides.py` (best 20-minute power as the critical power estimate, best 5 seconds as peak) and `analysis` (max HR),
   plus a connector tool so agents can read the history. No new tables, no page.
3. **Evaluation on eligible data**: once #153's own-watch history is in, compare stimulus-v1 histories with the
   existing load and with the capstone's frozen leg load, on direct-device data or synthetic data only (no data
   from Strava's API for research, per the capstone's data rules). Findings go in `docs/capstone_writeup.md` style
   notes, coordinated with Capstone project #11; nothing is claimed as validated.
4. **Showing it**: only if Curtis wants it on a page; that's his decision when step 3 is done.

## Not in this plan

Any combined "training load" score, readiness or injury prediction, or a replacement for `analysis.load`.
