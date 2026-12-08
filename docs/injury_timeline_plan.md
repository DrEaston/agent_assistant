# Trainer injury history and exposure analysis

Studio #98. This extends Trainer's recovery check-ins into a durable, injury-aware record that any authorized
assistant can use. It belongs in Trainer because symptoms are interpreted beside Trainer's activity log; the
storage and deterministic analysis stay behind a small Trainer interface so other Dieter surfaces do not copy
health logic.

The first version records and retrieves evidence. It does not diagnose, predict injury, score a workout's risk,
or claim that an activity caused a symptom. Statistical work waits until there is enough reviewed longitudinal
data.

## What the record means

An **episode** groups observations about one problem (for example, left arch soreness). An **observation** is one
statement about symptoms, function, trend, context, an intervention, or its response. Observations remain useful
without an episode and may be attached to one later.

The original statement and its provenance are immutable evidence. A normalized interpretation makes retrieval
possible, but never replaces the statement. Each observation stores:

- the person it belongs to; source kind and source identifier; original text; reporter; and created time;
- observed start and end, their precision (`instant`, `part_of_day`, `day`, `range`, or `unknown`), and the
  separately recorded report time;
- body location and optional laterality; symptom; optional severity value, scale bounds, and units;
- trend (`new`, `improving`, `unchanged`, `worsening`, `resolved`, or `unknown`), training effect, and context
  (`rest`, `start`, `during`, `end`, `after`, `next_morning`, or `unknown`);
- optional intervention and response, each as the person's words plus a small normalized label;
- optional workout identifiers and whether the link was stated, time-matched, or added after review; and
- interpretation status (`captured`, `needs_review`, or `reviewed`) and explicit uncertainty notes.

An episode stores person, normalized location/laterality, a plain title, first and last observed bounds, status,
and optional resolution time. Episode dates are derived from observations unless a person states them directly.
Deleting or editing an imported source does not silently rewrite the evidence: corrections create a superseding
observation, and retrieval omits superseded values while preserving the audit trail.

## Additive Trainer storage

Put the implementation in `apps/trainer/injuries.py`, using tables created on first use and `db._commit()`:

| Table | Purpose |
| --- | --- |
| `tr_injury_episodes` | One person's grouped problem, its bounds, location and status. |
| `tr_injury_observations` | Original evidence, normalized fields, observed/reported times, provenance and review state. |
| `tr_injury_workout_links` | Optional many-to-many links to imported workouts, including link basis. |
| `tr_injury_source_imports` | Source cursor/version and a stable fingerprint for repeatable, deduplicated backfill. |

Every query is scoped by the authenticated person before filtering by episode or source. Existing coach sharing
does not grant health-history access. A future coach view must be an explicit, separately approved grant. Connector
tools use the current Dieter user and never accept a user ID from a caller.

Deduplication uses a stable source identifier when one exists. Otherwise it uses a fingerprint of person, source,
normalized original text, reported time and observed bounds. Similar text is not silently merged; it is flagged
for review. Saving the same connector request twice returns the existing observation.

## Capturing and backfilling evidence

`trainer_save_recovery` remains compatible, but also writes one or more injury observations when the answer
contains symptoms. A new `injury_record` tool accepts casual updates from Dieter and external assistants. It asks
only when a missing detail would materially change chronology or identity (for example, which side when two active
episodes could match); otherwise it saves `unknown` and the uncertainty. It never invents a severity, date,
resolution, or workout link.

Phase 1 backfills only sources Dieter is already authorized to read for the current person:

1. recovery check-ins;
2. run reflections and their linked workouts; and
3. reviewed Logbook facts or memory notes explicitly retrieved as relevant health/training evidence.

Chat history is not swept wholesale. An assistant may submit an authorized statement it has actually retrieved,
with its source reference and report time. Backfill is rerunnable and records source cursors and fingerprints.
Ambiguous interpretations are `needs_review`; the raw statement is still retrievable. A dry-run summary reports
counts by source, duplicates, uncertainties and failures before committing a batch.

## Chronology and exposure windows

All ordering uses the observation's best observed bound, never the report time when an observed time is known.
Reported time remains visible. If observed time is uncertain, results show the range and do not force an order
inside overlapping ranges.

For each observation, deterministic exposure windows end at the earliest possible observed time. This prevents
same-day or future activity from leaking into a preceding window. An activity overlapping an uncertain boundary
is returned separately as `boundary_uncertain`, not counted as preceding. The windows are 24, 48 and 72 hours and
7 days.

Exposure summaries group by sport and include, where present, duration, distance, intensity, speed, power,
cadence, elevation, recovery context and cumulative load. Each field carries coverage (`complete`, `partial`,
`unavailable`, or `unknown`) and the source activity count. Zero is returned only when coverage is known complete;
otherwise the value is missing with a reason. The response also lists activities in chronological order so an
assistant can verify the aggregate.

## Connector interface

Use discoverable names (the connector adds the Trainer prefix where appropriate):

- `injury_record`: idempotently capture an observation, optionally attach it to an episode or workout.
- `injury_history`: episodes, current status and observations, with provenance and uncertainty.
- `injury_timeline`: a chronological evidence stream interleaving observations, interventions and activities.
- `injury_exposures`: preceding windows for selected observations, plus boundary and coverage details.
- `injury_correlations`: deterministic comparisons of worsening, improving and stable observations in comparable
  contexts; return counts, exposure differences, counterexamples, interventions and missingness, not a formal
  coefficient when samples are sparse or incomparable.
- `injury_patterns`: recurring descriptive patterns across episodes, with supporting and contradicting examples,
  minimum sample rules and an explicit limitations section.

Tool descriptions instruct assistants to retrieve history and the exposure timeline before answering a
personalized injury/training relationship question, inspect counterexamples and competing exposures, distinguish
absence of a report from a report of no symptoms, and describe temporal associations without causal language.
Responses include machine-readable fields and a short plain-language summary grounded in cited observation and
activity identifiers.

## Trainer page

After the data and tools are proven, add an **Injury history** section to Trainer using the shared design system.
It shows episodes and a readable chronological timeline of exact statements, symptom observations, interventions
and linked training. Uncertain dates, report-time differences, missing activity coverage and inferred workout
links are visibly labelled. It supports corrections and episode grouping; it does not display a risk score or
medical recommendation. This UI is a later pull request so the storage and wording can be checked first.

## Delivery phases

Each phase is one small pull request and keeps the report in progress until the final agreed phase is live.

1. **Structured evidence.** Add storage, idempotent capture, episode grouping, recovery/reflection adapters and
   tests. Keep existing recovery tools working. No historical batch runs automatically.
2. **Deterministic retrieval.** Add timeline and exposure-window computation over run, ride and other available
   Trainer activities; expose history, timeline and exposure tools with coverage and anti-leakage rules.
3. **Reviewed backfill.** Add dry-run/import support for existing authorized sources, run it against live data,
   review uncertain rows, and verify the Nov 24-Dec 7 examples without putting personal examples in this public
   repository.
4. **Comparisons and retrieval protocol.** Add correlation/pattern summaries, conservative sparse-sample rules,
   counterexamples, competing exposures, interventions and connector instructions.
5. **Readable Trainer timeline.** Add the correction/grouping page after the data shape and language work live.
6. **Later research.** Only after enough reviewed observations exist, write and approve a separate phase-2 plan
   for preregistered lagged and within-person analysis. Predictive models and workout risk scores remain deferred.

Another app would use this through Trainer's read interface or connector tools; it would not import Trainer's
tables or analysis module.

## Verification

Unit and connector regression tests must cover:

- observed time differing from report time, date ranges and unknown precision;
- an observation before a same-day ride, with that ride excluded from preceding exposures;
- an observation after a same-day activity, with that activity included;
- uncertain boundary activities separated rather than counted;
- missing activity coverage staying missing rather than becoming zero;
- repeat connector saves and repeat backfills producing no duplicates;
- similar-but-distinct statements remaining separate;
- superseding corrections and episode resolution without losing originals;
- user isolation and no coach access without a future explicit grant;
- sparse/incomparable samples returning descriptive evidence and limitations, not a correlation estimate;
- improving and worsening examples, competing exposures, interventions and counterexamples; and
- tool descriptions requiring history-first retrieval and non-causal wording.

After each deploy, inspect connector results and recent errors. For the historical acceptance check, verify the
requested Nov 24-Dec 7 chronology and source coverage in live private data: the Nov 27 ride precedes the Nov 28
morning observation, the Nov 28 ride does not; later symptom and intervention reports retain their actual observed
and report times; and the Dec 5 ride is considered before the Dec 6 observation reported Dec 7. Record only the
result and limitations in Studio, never the private statements in the repository or pull request.

## Decisions already made by the report

- Phase 1 is structured data and deterministic retrieval; statistical analysis follows later.
- The canonical record is independent of workouts and links to them only optionally.
- Missing reports are not evidence of no symptoms, and temporal order is not causation.
- Health history stays private to its person under current access rules.
- Predictive models and workout risk scoring are out of scope until sufficient validated data exists.

No additional decision is needed before phase 1. The next build should implement Structured evidence only.
