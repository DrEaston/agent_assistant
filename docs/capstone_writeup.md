# Strava misses short, hard running: a Sprint / Intensity Load Score

Portfolio write-up draft for the capstone (project 11). Method and limits are final; the **Results** section was
rebuilt from the stored data on Dec 9, 2026 (acceptance check 3 in `docs/capstone_plan.md`).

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

The rebuild included 1,012 Strava runs; 977 had a readable saved pace series. The automatically derived labels were
887 easy, 41 threshold, 22 track reps, 20 strides, 20 hill sprints, 12 races, 6 short reps and 4 tempo runs.

| Item | Result |
| --- | --- |
| H1 exploratory (past runs) | 4 runs with stated counts; 22 of 24 stated efforts matched. Recall 0.917 and precision 0.880, so both cleared the 0.85 exploratory threshold. |
| H1 confirmatory (Dec 2 on) | No qualifying forward run had both a stated count and a readable series, so the confirmatory test cannot be estimated yet. |
| H2: Relative Effort per minute | 60 short-intense runs had a median of 0.81, versus 0.73 across 788 similar-length easy runs. The mean difference was 0.03 with a 95% bootstrap interval of -0.11 to 0.17. This does not support the hypothesis that Relative Effort per minute is lower for short-intense sessions. |
| Track session of Nov 28 (18x400) | The stored title and description labels did not identify this session, so the planned case check could not be run. |

The summary-only figures are [runs by session type](capstone_results/labels.svg),
[Relative Effort per minute](capstone_results/relative_effort.svg), and
[median leg load by session type](capstone_results/leg_load.svg). The underlying summary numbers are in
[`results.json`](capstone_results/results.json). No route, stream or per-run row is included. Screenshots of the run
and weekly pages still need to be taken from demo data so no real route or stream appears.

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
   (completed Dec 9, 2026; repeat before publication if the stored runs change).
2. Re-read Strava's current API agreement and check this page against it.
3. Independent review and Curtis's sign-off (`docs/review_process.md`, steps 4 to 6).
