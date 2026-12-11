# Testing a Sprint / Intensity Load Score

Internal capstone draft. Do not publish this draft or screenshots of its results. Publication is a separate decision
after provenance, source terms, validation and independent review have all been checked.

## The question

Can wearable streams identify and quantify short, high-intensity and neuromuscular work that conventional session
summaries do not describe well? The target includes sprints, strides, hills, short anaerobic repetitions and cycling
bursts. The study asks whether the resulting measures agree with known workout structure and, where independently
available, physiological load, perceived exertion, recovery and performance.

This is not a comparison with Strava Relative Effort and does not need to show that a competitor's score is inferior.
The capstone focuses on the novel neuromuscular component. Trainer's broader model may also represent aerobic and
threshold load, but incompatible dimensions will not be collapsed into one score without validation.

## Proposed outputs

The existing implementation provides candidate measurements rather than validated claims:

- detected hard efforts and sprint count;
- time at high effort and peak effort duration;
- peak acceleration and an anaerobic-load estimate;
- a leg-stress score, kept distinct from aerobic and threshold load; and
- a possible recovery signal, only if later evidence supports one.

The score describes training stimulus. It does not by itself measure fitness improvement, fatigue or readiness.

## Method

- **Primary evidence**: eligible COROS or other direct-device files whose provenance and permitted research and
  publication uses have been recorded. Data collected through a third-party API is not silently treated as direct
  device data.
- **Synthetic checks**: constructed pace, grade, heart-rate and cycling traces cover hard efforts, strides, hills,
  repetitions and bursts, along with easy-session and sensor-noise controls. These tests establish predictable
  detector behaviour; they do not establish physiological validity.
- **Labels**: workout structure and independently recorded labels are used where their source is eligible. Missing
  perceived exertion, recovery or next-day observations remain unknown rather than negative.
- **Detector**: the existing rule-based method is preserved (`apps/trainer/capstone_v13.py`). It smooths pace,
  adjusts for grade and retains stretches 6 seconds to 3 minutes long above a personal threshold with a fast rise.
- **Score**: the existing implementation (`apps/trainer/legload.py`) combines hard-effort duration and intensity,
  acceleration and heart-rate lag compensation. Hand-set weights stay labelled as assumptions until calibrated.
- **Evaluation**: exploratory data may refine definitions and expose failure modes. A frozen detector is then tested
  prospectively or on an independent eligible cohort. Results report uncertainty, negative findings and missingness.

No wholesale rebuild is part of this study. Existing speed-point and load implementations remain in place while the
evidence is improved around them.

## Hypotheses

These replace the Dec 2 hypotheses for the revised objective. Thresholds will be fixed before confirmatory data is
examined; until then the statements are directional and the work is exploratory.

- **H1 — effort detection**: on independently sourced, labelled workouts, the frozen rules detect the stated hard
  efforts with useful event-level recall and precision. Results are broken out for strides, hills, repetitions,
  sprints and cycling bursts rather than reported only as one pooled number.
- **H2 — workout structure**: detected effort count and duration agree with known repetition structure within a
  pre-specified tolerance, and easy-session controls have a low false-positive rate.
- **H3 — independent load evidence**: candidate anaerobic load and leg stress have the expected directional
  association with eligible independent measures such as power, perceived exertion, recovery or subsequent
  performance. Each measure is analysed separately; missing measures are not imputed as normal recovery.
- **H4 — added dimension**: the neuromuscular score distinguishes sessions with similar aerobic or threshold load
  but materially different short-intensity structure. This tests whether it adds a useful dimension, not whether
  another service under-rates a workout.

Passing synthetic tests is a software acceptance check, not confirmation of H1–H4.

## Evidence stages

1. Record provenance, acquisition route, date coverage and permitted uses for available direct-device data.
2. Lock synthetic examples and failure cases for each target effort type.
3. Run exploratory evaluation on eligible historical data and freeze the method and thresholds.
4. Run confirmatory evaluation on later workouts or an independent eligible cohort.
5. Consider a portfolio narrative only after an independent review and a separate publication decision.

## Earlier exploratory history

The first version of this capstone used session labels derived from Strava workout type, title and description and
compared the detector with Strava Relative Effort. The detector had been tuned on older runs, so those runs were
exploratory. There were no qualifying forward runs for a confirmatory test. The Relative Effort comparison did not
support the proposed underestimation hypothesis, and the stored labels did not identify the planned 18x400 check.

Those outcomes are retained here as history: they explain why the objective changed and are useful negative findings.
They are not evidence for the revised hypotheses, are not a publication dataset, and do not create a requirement to
repeat the Strava comparison. API-derived summary files and charts remain absent from this public repository.

## Limitations

- A single athlete or watch cannot establish general validity; modality, terrain, device and athlete differences may
  require separate calibration.
- Workout descriptions and remembered structure are imperfect labels. Independent sensor evidence can also be noisy.
- Synthetic traces test code paths, not physiology or real sensor artefacts.
- The detector was tuned on historical running data. Reusing those sessions for confirmation would overstate the
  evidence, and cycling needs modality-specific validation.
- Hand-set weights and thresholds may fit one athlete. Uncertainty and sensitivity to those choices must be shown.
- Leg stress is descriptive until validated. A next-day recovery warning must not be claimed without prospective
  recovery evidence.
- Aerobic, threshold and neuromuscular load may overlap within a session. They remain a vector of dimensions unless
  evidence supports a combined score and independently validated accumulation and recovery time constants.

## Data and terms guardrails

The Dec 9–10, 2026 review of Strava's API Agreement and API Policy found that the API-derived copies used by the
earlier study were not an eligible basis for this analysis or a public evidence pack. That review remains the reason
the old results are history only; it is not the revised study's data plan. No personal Strava export is a prerequisite.

For every candidate source, record how it was obtained and distinguish permission for private research or model
development from permission to publish. Re-check the applicable source terms before use. Do not combine an ineligible
API-derived source into the independent dataset, infer rights from ownership of the activity, or publish charts,
screenshots, examples or summary statistics merely because they are aggregated.

## Before any portfolio or publication use

1. Complete the provenance and permitted-use inventory for the chosen independent data.
2. Freeze the hypotheses, outcomes, matching rules and thresholds before confirmatory evaluation.
3. Rebuild the evidence pack only from eligible sources, with synthetic screenshots where appropriate.
4. Repeat independent methodological and terms review.
5. Obtain Curtis's separate sign-off under `docs/review_process.md`.
