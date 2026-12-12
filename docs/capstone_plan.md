# Capstone: Sprint / Intensity Load Score

Dieter project 11. Reviewed with `docs/review_process.md`. This file is the brief (steps 1 and 2). Curtis signed it off on
Dec 2, 2026, with the amendments in the review log (made before any capstone results were looked at).

## Brief

- **Question**: Does Strava's Relative Effort underrate short, intense sessions (strides, hill sprints, short
  reps), and can simple rules on the activity streams find those efforts reliably?
- **Claim (if it holds)**: Rule-based detection from pace streams finds strides, reps and sprints (H1), and
  Relative Effort per minute scores short intense sessions no higher than easy runs of similar length (H2). The
  Sprint / Intensity Load Score summarises what was found. Its leg load number is descriptive: it is **not**
  validated against how his legs feel, and the write-up doesn't claim it predicts fatigue.
- **Deliverable**: the score inside Dieter Trainer (on the run page and in the weekly load), plus a short
  write-up: method, results, charts, limitations.
- **Out of scope**: replacing TrainingPeaks or Relative Effort, whole-training-load modelling, injury
  prediction, fatigue prediction, cycling power (no bike data yet), any machine learning on Strava data (see Data rules).

## Data rules (Strava terms)

Data came from Strava for the internal study. The Dec 9, 2026 review found that the planned public write-up does
**not** stay within the API Policy effective June 1, 2026:

- **No public analytics or derived summaries.** Policy 5.4 expressly covers aggregated, de-identified and derived
  output. The public results JSON and charts were removed after review.
- **No analysis, AI development or long-term storage of API copies, even privately.** Policy 5.4, 5.3 and 6.2 make
  no exception for an athlete's own data or for research. Whether 5.3 reaches the rule-based detector by itself is
  unclear; 5.4 applies either way.
- **His own export is a different source.** Policy 6.6 leaves each user's bulk export unrestricted. Older runs can
  be used for private research and model training from that export or from watch files, kept outside Dieter and
  apart from the API copies, with the source recorded. Clause by clause: `docs/capstone_writeup.md`, Dec 10 re-check.
- **Strava data is only shown to Curtis inside Dieter.** Per-run charts, maps and streams stay in Dieter.
- **The draft stays internal.** Do not publish counts, correlations, effect sizes, charts, or screenshots derived
  from the API data without written permission. A publishable replacement must use a clean permitted source such
  as direct watch exports and document its provenance.
- **It's a complement, not a copy.** The score measures what Relative Effort leaves out. It doesn't recreate
  Strava features.
- Before anything is published, the agreement is re-read and the write-up checked against it (review step 4).

## Pre-registration

**Data**

- Runs from Strava (pace, HR, elevation/grade, cadence, laps), kept in Dieter's training log. Relative Effort is
  the `suffer_score` field already stored.
- **Session labels**: derived reproducibly from Strava's workout type, title and description
  (`apps/trainer/capstone_labels.py`): easy/default, long, tempo, threshold, strides, hills/sprints, short reps,
  track reps and race. Counts and distances are read from forms such as `4x` and `18x400`; titles such as `100s`
  supply the rep distance when the count is absent. Default titles such as "Morning Run" are put in the
  easy/default comparison bucket. The old manual queue is not used and sends no prompts.
- **Detector**: frozen at speed.py VERSION 13 (commit `ee7126e`), kept as `apps/trainer/capstone_v13.py`.
  `tests/test_capstone.py` fails if that file changes. Trainer's live detector can keep improving.

**Split**

- The v13 detector was tuned on his past runs, so H1 on labelled past runs is **exploratory**. The
  **confirmatory** H1 test uses only runs from Dec 2, 2026 on, labelled the same way, scored with the frozen v13.
- Leg load weights are set on past runs only, then frozen before the forward runs are scored.

**Hypotheses and measures**

| | Hypothesis | Measure | Counts against it |
| --- | --- | --- | --- |
| H1 | The rules find the hard efforts (strides, reps, sprints) | Per-effort recall and precision: frozen v13's count of strides/reps vs his labelled count, on runs from Dec 2, 2026 on | Recall or precision below 0.85 |
| H2 | Relative Effort underrates short intense sessions | Relative Effort per minute: short intense sessions vs easy runs of similar length | Short intense sessions already score clearly higher |

H2 is also checked against Dieter's own HR load score, so the result isn't only about Strava's number.

**Acceptance checks** (signed off Dec 2, 2026)

1. H1 holds on runs from Dec 2, 2026 on (recall and precision ≥ 0.85), with the frozen v13 detector.
2. H2 is reported with its effect size and interval, whichever way it comes out.
3. Every number and chart in the write-up is rebuilt by one command from the stored data.
4. The write-up passes the Strava data rules above (reviewer checks).
5. The score shows on the run page and in weekly load, and the 18x400 track session (Nov 28, 2026) is flagged as
   high leg load.

## Score v1

From each run's streams, after smoothing GPS pace and adjusting for grade:

- **Hard efforts**: stretches above a personal threshold (pace or grade-adjusted pace above ~threshold pace,
  with a fast rise), 6 s to 3 min long. Strides, reps and sprints all fall out of this.
- **Outputs**: number of hard efforts, total time hard, peak effort length, time above mile pace, and a
  **leg load** number. Leg load weights each effort by how far above threshold it is, so ten 20-second strides
  count for more than their few minutes suggest.
- **HR lag**: short efforts don't raise HR much, which is why HR-based scores miss them. Effort detection uses
  pace, not HR.
- **High leg load flag** when leg load is high compared with his own recent sessions. It's a guide, not a
  validated fatigue warning (no fatigue data is collected).

Weights are set on the design half only, then frozen.

First code: `apps/trainer/legload.py` (hard efforts of 6 s to 3 min from frozen v13; leg load = seconds x (speed / easy speed - 1)^2 per effort; high flag at 1.5 x the median of recent sessions). Also reads heart rate (hr_rise, hr_lag, compensating for HR lag) when the run has it. Not on any page yet.

**v1 outputs** (Studio #189, capstone action #57): `apps/trainer/sprint_load.py` (version `sprint-load-v1`) keeps one
row per stored watch run (COROS or FIT files; Strava API copies and Strava-derived anchors are left out) in
`tr_sprint_load_v1`: hard efforts (frozen v13, 6 s to 3 min, with the efforts themselves), sprint count (efforts at
1.3 x easy speed or faster, flat-equivalent), peak effort length, anaerobic load (metres ahead of critical speed,
fitted from watch runs up to that day; empty when it can't be fitted), leg stress (leg load above), and a next-day
recovery warning (leg stress or anaerobic load at least 1.5 x the middle of the previous 28 days, needs 3 earlier
runs). Easy and critical speed come only from watch runs up to that day. Rebuilt by one call (the
`trainer_sprint_load` tool with `rebuild`, or `python -m apps.trainer.sprint_load <database> <user id>`); it refreshes
itself when a new watch run is stored. Read-only, not on any page or in weekly load. Not validated against fatigue.

**Portfolio narrative** (Studio #190, capstone action #62): `docs/capstone_narrative.md` is the outline and fixed
wording, with no numbers. `python scripts/capstone_narrative.py --user <id>` fills it from stored watch data only
(stimulus-v1 against existing load and leg load, with sample sizes and approximate intervals; sprint-load v1 summary;
the synthetic detection checks) and writes the narrative and its charts to the git-ignored `data/capstone_narrative/`,
every file marked private. Strava-era work stays labelled exploratory history. Demo screenshots wait for Curtis.

## Steps

1. ~~Curtis signs off this brief.~~ Done Dec 2, 2026.
2. ~~Next-day legs prompt.~~ Dropped Dec 2, 2026 (see review log).
3. ~~Create session labels.~~ Done automatically from Strava metadata; the project page shows the live breakdown.
4. Build the leg load score on labelled past runs, then freeze it. Run H1 (exploratory) and H2 on past runs.
5. Run the confirmatory H1 on runs from Dec 2, 2026 on using the Strava-derived labels.
6. Write up: method, results, limitations, data note.
7. Independent review, fixes, Curtis's sign-off (review process steps 4-6).

## Review log

| Date | Step | Who | Outcome |
| --- | --- | --- | --- |
| 2026-11-28 | Brief drafted | Claude | Waiting for Curtis's sign-off |
| 2026-12-02 | Sign-off | Curtis | Signed off as written (recall/precision ≥ 0.85) |
| 2026-12-02 | Amendment 1 | Curtis | H1 tested forward: speed.py v13 was tuned on his past runs, so it's frozen (`capstone_v13.py`, commit `ee7126e`) and H1 is confirmatory only on runs from Dec 2 on; past runs are exploratory |
| 2026-12-02 | Amendment 2 | Curtis | Labels include strides/rep counts, entered on a blind page |
| 2026-12-02 | Amendment 3 | Curtis | H3 and the next-day legs prompt dropped: he doesn't want a daily question. Claim narrowed to H1 + H2; leg load not validated against fatigue |
| 2026-12-02 | Disclosure | Claude | While building the label queue, Claude saw v13's stride counts on the 19 seed runs (not shown to Curtis). Nothing was tuned on them |
| 2026-12-07 | Amendment 4 | Curtis | Retired the manual labelling chore. Session types and stated rep counts now come from his existing Strava workout types, titles and descriptions; default run titles are the easy/default bucket. |
| 2026-12-09 | Independent review | Codex | **Blocking:** the current API Policy bars the planned public analytics/derived output and creates AI-evaluation and retention concerns. Public result artifacts were removed; screenshots and publication are paused pending written permission or a clean non-Strava rebuild. The evidence also does not support the original broad claim: the confirmatory sample is empty and H2 was not supported. |
| 2026-12-10 | Terms re-check | Claude | Re-read each blocking finding for research use (Studio #141). All three stand for data obtained through the API, private use included; the AI finding is loosened to "unclear" for the rule-based detector by itself. None of the three clauses reaches his own bulk export or direct watch files kept outside Dieter, so older runs can be used for research from those. Publishing stays paused. |
