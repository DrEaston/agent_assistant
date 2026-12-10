# Strava misses short, hard running: a Sprint / Intensity Load Score

Internal write-up draft for the capstone (project 11). Do not publish this draft or screenshots of its results.
The independent review on Dec 9, 2026 found a blocking conflict with Strava's current API Policy.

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

## Internal results (not for publication)

The rebuild included 1,012 Strava runs; 977 had a readable saved pace series. The automatically derived labels were
887 easy, 41 threshold, 22 track reps, 20 strides, 20 hill sprints, 12 races, 6 short reps and 4 tempo runs.

| Item | Result |
| --- | --- |
| H1 exploratory (past runs) | 4 runs with stated counts; 22 of 24 stated efforts matched. Recall 0.917 and precision 0.880, so both cleared the 0.85 exploratory threshold. |
| H1 confirmatory (Dec 2 on) | No qualifying forward run had both a stated count and a readable series, so the confirmatory test cannot be estimated yet. |
| H2: Relative Effort per minute | 60 short-intense runs had a median of 0.81, versus 0.73 across 788 similar-length easy runs. The mean difference was 0.03 with a 95% bootstrap interval of -0.11 to 0.17. This does not support the hypothesis that Relative Effort per minute is lower for short-intense sessions. |
| Track session of Nov 28 (18x400) | The stored title and description labels did not identify this session, so the planned case check could not be run. |

The reproducible command and internal findings remain documented so the study can be audited, but the generated
summary JSON and charts have been removed from this public repository. Screenshots of results were not taken.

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

## Terms review and independent review

Reviewed against Strava's API Agreement and API Policy effective June 1, 2026 on Dec 9, 2026. This is a project
record, not legal advice.

| Finding | Rank | Evidence and consequence |
| --- | --- | --- |
| Public summary results are not allowed under the current policy | **Blocking** | Policy 5.4 prohibits analytics or analyses of Strava Data, including aggregated, de-identified and derived output. Counts, effect sizes and charts therefore cannot be published merely because they omit individual activities. |
| The study's rule evaluation conflicts with the AI restriction | **Blocking** | Policy 5.3 bars use of Strava Data for development or evaluation of an AI Application and expressly includes derived and aggregated data. The detector is rule-based rather than trained, but Dieter is an AI-enabled assistant and this evaluation is not clearly exempt. Obtain written permission before continuing this use. |
| Retention needs a separate compliance audit | **Blocking** | Policy 6.2 limits caching to seven days and otherwise bars storing Strava Data or derived data except as permitted. Dieter's long-lived training log needs review against the registered application's purpose and current retention terms. |
| The original conclusion was too large | **Should fix** | The exploratory detector result was encouraging, but the confirmatory sample was empty and H2 did not support the proposed underestimation claim. The title and conclusion must remain conditional even if publication later becomes permitted. |
| Best alternative explanation | **Note** | Short-intense sessions may not be systematically underrated; session labels are noisy and Relative Effort per minute may already reflect enough cardiovascular load to erase the expected difference. |

Acceptance-check review: check 2 passed internally; check 3 passed; checks 1 and 5 did not pass on the available
data; check 4 failed because the current Strava policy is stricter than the data rules assumed in the brief.

The safe next paths are either written permission from Strava for this specific study or rebuilding the evidence
pack from data obtained independently of the Strava API, such as a direct watch export, with provenance documented.
Until then, do not publish results, charts, screenshots, or a portfolio narrative based on the API-derived data.

## Before it is published

1. Resolve the three blocking terms findings above, preferably with written guidance from Strava or a clean
   non-Strava data source.
2. Rebuild the evidence pack only from a permitted source and repeat independent review.
3. Create screenshots only from synthetic or otherwise permitted data.
4. Curtis's sign-off (`docs/review_process.md`, step 5).
