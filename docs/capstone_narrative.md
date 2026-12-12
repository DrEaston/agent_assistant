# Capstone portfolio narrative: template

This file is the outline and fixed wording of the capstone's portfolio narrative (Studio #190, capstone action #62).
It holds no measured numbers or charts. `scripts/capstone_narrative.py` fills each `{{placeholder}}` from stored data
and writes the finished narrative, its charts and a results file to `data/capstone_narrative/`, which git ignores and
which `scripts/check_public_files.py` refuses to commit. Nothing here is published. Publication stays a separate
decision under the guardrails in `docs/capstone_writeup.md`.

Rebuild everything with one command:

```
DB_PATH=projects.db python scripts/capstone_narrative.py --user 1
```

Edit the wording below freely. Keep the placeholders where their numbers should appear.

---

# Measuring the short, hard work that session summaries miss

*Draft for a portfolio narrative, built {{built}} from data through {{through}}.*

## The question

Can a wearable's second-by-second stream find and size the short, high-intensity work that ordinary session summaries
flatten out: strides, hill sprints, short repetitions and cycling bursts? The project keeps that neuromuscular work
as its own dimension next to aerobic, threshold and severe-domain time, rather than folding everything into one
training-load number, and asks how each dimension relates to the measures Trainer already had.

## Data and where it came from

{{data}}

Only data that came straight from the watch is used here (COROS activity files and other direct-device files).
Rows that arrived through a third-party API are filtered out before any number is worked out. The COROS records
permit private research on his own data; publishing results from them is deferred until the source terms are
checked again. The cohort is one athlete and is still growing: Zepp-era files are not imported yet and will be added
when they are.

## Method

- **Detector**: a rule-based effort detector, frozen before this evaluation (`apps/trainer/capstone_v13.py`). It
  smooths pace, adjusts for grade, and keeps stretches 6 seconds to 3 minutes long that rise fast above a personal
  easy-speed threshold.
- **Synthetic checks**: constructed traces with known repetitions, strides, hill efforts, short bursts and easy
  running (`tests/test_capstone_synthetic.py`). They show that the code behaves as designed. They say nothing about
  physiology or real sensor noise.
- **Stimulus model (stimulus-v1)**: each session's time is split into aerobic, threshold, severe and neuromuscular
  bands against that day's critical-speed or critical-power anchor, fitted only from data available up to that day.
  Heart rate is a fallback that cannot see short efforts, so those sessions have no neuromuscular value.
- **Comparison**: each dimension is paired with Trainer's existing session load and with the frozen leg-load score,
  modality by modality. Pearson correlations are reported with sample sizes and approximate 95% intervals (Fisher z).
  This is descriptive: the thresholds were not fitted to these sessions, and no outcome is being predicted.
- **Sprint / Intensity Load v1**: per-run hard efforts, sprint count, peak effort length, anaerobic load and leg
  stress (`apps/trainer/sprint_load.py`), with a flag when a run is well above the previous four weeks.

## Results

### Synthetic detection checks

{{synthetic}}

### Stimulus dimensions against existing measures

{{correlations}}

### Sprint / Intensity Load v1 on watch runs

{{sprint_load}}

### Charts

{{charts}}

## Limitations and negative findings

- One athlete, one main device, a few weeks of eligible sessions. Nothing here generalises to other runners, devices,
  terrain or cycling without separate calibration.
- Strong agreement between severe-domain time and leg load is expected in part by construction, because both respond
  to sustained fast running. It shows consistency, not validity.
- A weak or negative relation for neuromuscular time is a finding in its own right: either the dimension captures
  something the older scores miss, or it is noisy. These data cannot tell which.
- The recovery flag is noisy on stride days and has no recovery outcome to check it against yet.
- Hand-set thresholds and weights may fit this athlete only. Missing anchors and missing heart rate leave gaps that are
  counted, not filled in.
{{missing}}

## Earlier exploratory history

The first version of this project labelled sessions from Strava titles and compared the detector with Strava's
Relative Effort. That work was exploratory, used API-derived data that is not eligible for this analysis, and did not
support its own hypothesis. It is kept as history that explains why the question changed. None of its numbers are
used above.

## What comes next

Freeze the hypotheses and thresholds, add the Zepp-era files and later COROS runs as an independent confirmatory set,
and only then consider demo screenshots and a publication review. Demo screenshots wait for Curtis.
