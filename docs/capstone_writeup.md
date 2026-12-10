# Testing a Sprint / Intensity Load Score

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

## Results

API-derived results, generated summary JSON and charts have been removed from this public repository following
the terms review below. The study did not produce a confirmatory test of H1, and H2 did not support the proposed
underestimation claim. Screenshots of results were not taken.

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

Reviewed against Strava's [API Agreement](https://www.strava.com/legal/api) and
[API Policy](https://www.strava.com/legal/api_policy), effective June 1, 2026, on Dec 9, 2026. This is a project
record, not legal advice. The first three findings were re-checked on Dec 10; that section below is the current reading.

| Finding | Rank | Evidence and consequence |
| --- | --- | --- |
| Public summary results are not allowed under the current policy | **Blocking** | Policy 5.4 prohibits analytics or analyses of Strava Data, including aggregated, de-identified and derived output. Counts, effect sizes and charts therefore cannot be published merely because they omit individual activities. |
| The study's rule evaluation conflicts with the AI restriction | **Blocking** | Policy 5.3 bars use of Strava Data for development or evaluation of an AI Application and expressly includes derived and aggregated data. The detector is rule-based rather than trained, but Dieter is an AI-enabled assistant and this evaluation is not clearly exempt. Obtain written permission before continuing this use. |
| Retention needs a separate compliance audit | **Blocking** | Policy 6.2 limits caching to seven days and otherwise bars storing Strava Data or derived data except as permitted. Dieter's long-lived training log needs review against the registered application's purpose and current retention terms. |
| The original conclusion was too large | **Should fix** | The exploratory detector result was encouraging, but the confirmatory sample was empty and H2 did not support the proposed underestimation claim. The title and conclusion must remain conditional even if publication later becomes permitted. |
| Best alternative explanation | **Note** | Short-intense sessions may not be systematically underrated; session labels are noisy and Relative Effort per minute may already reflect enough cardiovascular load to erase the expected difference. |

Acceptance-check review: check 2 passed internally; check 3 passed; checks 1 and 5 did not pass on the available
data; check 4 failed because the current Strava policy is stricter than the data rules assumed in the brief.

### Re-check on Dec 10, 2026: research use and publishing, separately

Studio #141 asked whether the three blocking findings are stricter than the agreement. Both documents were re-read
(API Policy and API Agreement, effective June 1, 2026). Quoted words are Strava's.

The answer depends on **how the data was obtained**. The agreement defines Strava Data as data "you access or
collect from the Strava API Materials" (Agreement 2.3). The policy makes no exception in 5.3, 5.4 or 6.2 for an
athlete's own data, for research, or for private use. But it also says each user may export their own data with
Strava's Bulk Data Export Tool, and "Nothing in this Agreement is intended to limit or condition that user-facing
right" (Policy 6.6).

| Finding | Clause it rests on | Private research on the copies Dieter got through the API | Private research on his own bulk export or direct watch files | Publishing results |
| --- | --- | --- | --- | --- |
| 1. Summary results | Policy 5.4: no processing **or** disclosing Strava Data "for the purposes of analytics, analyses"; also covers derived and aggregated output | **Still blocking.** The Dec 9 wording was too narrow here: the clause covers doing the analysis, not only publishing it | **Not blocked by this clause**: not collected from the API | **Still blocking** for results from API copies, with or without per-run examples. For export or watch data, re-check the source's own terms first |
| 2. AI restriction | Policy 5.3: no use "in connection with the development, training, evaluation, or operation of any AI Application", derived data included | **Still blocking** for training or evaluating a model, and for an AI assistant reading the runs. **Loosened to unclear** for the rule-based detector run by itself as a plain script: it isn't an AI model, and neither document defines "AI Application". Finding 1 still stops that use | **Not blocked by this clause** | Same as finding 1 |
| 3. Retention | Policy 6.2: cache for at most seven days, otherwise "you may not store Strava Data"; 5.5: no building up a dataset through repeated API calls beyond the app's operational scope; 6.4: keep data only as long as its original purpose needs | **Still blocking** for keeping API copies as a research dataset. The wider question about Dieter's training log also stays open | **Not blocked by 6.2 or 5.5** if the files stay outside Dieter. Files loaded into Dieter could count as "Developer Application Data" (Agreement 2.3), which 6.4 also covers | Not a publishing rule |

So no finding is cleared for the API copies. What changes is that older runs don't have to be dropped, and the
dataset doesn't have to be rebuilt from scratch: the same history can be sourced again from his own export.

**What would clear them**

- *Research and model training*: request the bulk export (free, on Strava's website) and use that, plus direct
  watch files. Keep it outside Dieter, separate from the API copies (5.4 also bars combining Strava Data with other
  data), and record where each file came from.
- *The API copies themselves*: written permission from Strava that names this study, its retention period and any
  model training.
- *Publishing*: a permitted source, a check of that source's own terms, and sign-off. Relative Effort is Strava's
  own calculated number, so publishing anything about it needs a separate check even if it comes from the export.

**Limits of this re-check**

- It is a reading of the text, not legal advice. The text doesn't say outright that an exported file falls outside
  the agreement; that is the plain reading of 2.3 and 6.6 together.
- Developers have asked Strava these same questions in its forum
  ([private rule-based analysis](https://communityhub.strava.com/developers-api-7/clarification-requested-deterministic-personal-coaching-analysis-under-api-policy-sections-5-4-and-6-2-13846),
  [long-term history and exported files](https://communityhub.strava.com/developers-api-7/api-policy-6-2-retaining-an-athlete-s-own-long-term-history-14010)).
  Neither thread had an answer from Strava when checked.
- Policy 3.5 lets a subscriber use their own AI application with their own data through Strava's MCP for personal
  use. It doesn't say the storage or analytics limits are lifted, so it isn't relied on here.
- Policy 7.4 requires deleting API data within 30 days if Dieter's access is revoked or it stops using the API.
  Get the export before changing either.

Until a permitted source replaces them, do not publish results, charts, screenshots, or a portfolio narrative based
on the API-derived data.

## Before it is published

1. Resolve the three blocking terms findings above, using the routes in the Dec 10 re-check.
2. Rebuild the evidence pack only from a permitted source and repeat independent review.
3. Create screenshots only from synthetic or otherwise permitted data.
4. Curtis's sign-off (`docs/review_process.md`, step 5).
