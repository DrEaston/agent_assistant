# Strava misses short, hard running: a Sprint / Intensity Load Score

Portfolio write-up draft for the capstone (project 11). Method and limits are final; the **Results** section is
filled in only from numbers rebuilt from the stored data (acceptance check 3 in `docs/capstone_plan.md`). Nothing
below is a result until it has a number next to it.

## The question

Strava's Relative Effort is built on heart rate, which is slow to rise. A 15-second hill sprint or a set of strides
ends before heart rate catches up, so it can look like an easy run. Does Relative Effort underrate short, intense
sessions, and can simple rules on pace streams find those efforts?

## Method

- **Data**: one runner's Strava runs (pace, heart rate, grade), kept in Dieter's training log. Relative Effort is
  Strava's own number, read as stored.
- **Labels**: no hand labelling. Each session is labelled from Strava's workout type, title and description
  (`apps/trainer/capstone_labels.py`): easy, long, tempo, threshold, strides, hill sprints, short reps, track reps,
  race. Stated counts such as `4x` or `18x400` become the expected rep count. Default titles ("Morning Run") count as
  easy.
- **Detector**: rule-based, frozen at speed.py version 13 (`apps/trainer/capstone_v13.py`; a test fails if it
  changes). It smooths pace, adjusts for grade and keeps stretches 6 s to 3 min long above a personal threshold with
  a fast rise.
- **Score** (`apps/trainer/legload.py`): hard-effort count, time hard, longest effort, peak acceleration, heart-rate
  lag compensation, and *leg load* = seconds x (flat-equivalent speed / easy speed - 1)^2 per effort, with a "high"
  flag at 1.5x his recent median. Weights are set by hand and frozen. No model is trained on Strava data.
- **Hypotheses** (pre-registered Dec 2, 2026):
  - H1: the rules find the efforts. Confirmatory test on runs from Dec 2 on: recall and precision at least 0.85.
    Past runs are exploratory, because the detector was tuned on them.
  - H2: Relative Effort per minute is no higher for short intense sessions than for easy runs of similar length.
    Report the effect size and an interval either way.

## Results

To fill from the rebuilt numbers; each gets a chart of summary figures only.

| Item | Status |
| --- | --- |
| Label counts by session type | not yet rebuilt |
| H1 exploratory (past runs): recall, precision | not yet rebuilt |
| H1 confirmatory (Dec 2 on): recall, precision | not yet rebuilt; needs enough labelled forward runs |
| H2: Relative Effort per minute, short intense vs easy | not yet rebuilt |
| Track session of Nov 28 (18x400) flagged high leg load | not yet checked |

Planned figures: (1) detected vs stated rep counts, (2) Relative Effort per minute by session type with intervals,
(3) leg load by session type. Screenshots: the run page and weekly page in Dieter, taken from the demo data so no
real route or stream appears.

## Limitations

- One runner, one watch, a modest number of sessions: effect sizes will be wide and don't generalise.
- Labels come from titles and descriptions, so they are only as accurate as what he wrote. Untitled hard runs land
  in the easy bucket, which makes H2 conservative for those.
- The detector was tuned on past runs; only forward runs are confirmatory, and there may be few of them.
- Leg load is descriptive. It is **not** validated against how the legs feel or against fatigue, and the write-up
  makes no such claim. "Felt trashed" can only be read from existing perceived exertion, reflections and check-ins,
  with missing treated as unknown.
- Relative Effort's formula is Strava's and not public in detail, so the comparison says how it behaves, not why.
- Cycling power sprints are out of scope (no bike power data yet).

## Data note

Per Strava's API terms (re-read before publishing): the score is hand-built rules with no model training; raw streams,
routes, maps and per-activity tables stay inside Dieter; only counts, correlations, effect sizes and charts of
those summaries are published.

## Before it is published

1. Rebuild every number and chart with one command from the stored data: `python scripts/capstone_report.py --user <id>`
   (written; it needs a run on the live data, then the Results table above is filled from `results.json`).
2. Re-read Strava's current API agreement and check this page against it.
3. Independent review and Curtis's sign-off (`docs/review_process.md`, steps 4 to 6).
