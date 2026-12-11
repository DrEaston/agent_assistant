# Owned run history plan

Studio #153. Trainer should be able to build a durable run history from an athlete's own watch exports and direct
watch-provider connection, while keeping Strava as an unchanged comparison source. This belongs in Trainer: it is
training data used by the existing log, baseline, and analysis features. The reusable part is a small source-neutral
activity identity and matching layer inside `apps/trainer/`, so a later watch importer can use the same path.

This plan deliberately does not put exports, activity samples, account details, or coverage results in the public
repository. Tests use synthetic fixtures only. Importing the real export and checking live coverage happen after the
code is deployed.

## Outcome

- COROS history walks every available date window, resumes safely, and repairs invalid summary dates from the FIT
  activity's actual start time.
- Trainer accepts a password-free Zepp export as either its zip file or selected extracted CSV files. Runs enter the
  existing workout log with `source = 'zepp'`; minute heart-rate samples supply average and maximum heart rate when
  present.
- A History coverage page compares Strava runs with owned-source runs by month. It shows matched totals and expandable
  Strava-only and owned-only lists without changing or deleting either source.
- Re-importing, restarting a backfill, or refreshing matching is idempotent. Every stored activity remains scoped to
  its athlete.

## Data model and boundaries

Keep the existing `trainer_imported_workouts` rows as the canonical log. Add Trainer-owned tables, created on first
use, for:

- import jobs and their state, file fingerprints, accepted/skipped counts, and non-sensitive error summaries;
- source activity identity (`user_id`, source, stable external id or deterministic fingerprint) and provenance;
- match decisions between two source activities, including score, reason, algorithm version, and whether a human
  overrode the automatic result.

Do not combine source records into one row. A COROS or Zepp activity and its Strava counterpart remain separate facts;
the match table says they describe the same workout. Existing analyses can then choose an owned-source-preferred view
without destroying provenance. FIT blobs continue through the existing blob store. Uploaded archives and extracted
CSV bytes are temporary processing inputs and are not committed or retained after a completed import.

The first Zepp importer reads `SPORT` and `HEARTRATE_AUTO`. Other files are reported as recognized but not imported;
adding sleep, daily activity, or body data is separate work because those records do not belong in the workout log.
Malformed rows are skipped with a count and a safe reason, never with raw private row contents in logs.

## Matching rules

Only compare run-like activities belonging to the same athlete. Generate candidates close in start time, then score
them using elapsed time and distance. An automatic match requires:

1. start times within five minutes;
2. distance within the larger of 250 metres or five percent; and
3. no competing candidate with an effectively equal score.

Store ambiguous candidates as unmatched instead of guessing. The coverage page can explain why a row did not match,
and a later small correction control can record an explicit link or unlink without rewriting either activity. Matching
is versioned and can be recomputed from source facts.

## COROS backfill

Replace the fixed one-year history assumption with a persisted cursor that moves through bounded date windows until
the provider returns no older records. Refresh the most recent completed window once to catch an out-of-order page,
then mark the backfill complete. Deduplicate by COROS label id before spending the daily FIT allowance, and resume after
rate limits or transient errors.

Treat COROS summary dates as hints only. Strictly validate all parsed dates. Once a FIT file is available, use its
timezone-aware activity start for `started_at` and its local training day for `day`; repair an existing invalid or
empty summary value during the same idempotent upsert. Rows whose FIT file still cannot be obtained remain visible in
sync diagnostics rather than becoming malformed workouts.

## Zepp import

Add an authenticated Trainer import route and page using the shared upload limits and CSRF conventions. It accepts a
zip or multiple CSV files, finds files by their exported table name rather than folder layout, rejects encrypted or
oversized archives with a plain explanation, and protects against zip path traversal and decompression bombs.

Parse timestamps with their supplied UTC offset. Convert sport duration to seconds, distance to metres, and pace only
when it passes physical and format validation. For each run, scan the already ordered minute heart-rate samples in its
start/duration interval to derive average and maximum heart rate. Use a deterministic fingerprint of normalized source
fields when the export has no activity id. A repeat import updates the same Zepp source rows and reports the same
counts.

## Coverage page and connector

Add **History coverage** under Trainer's Log area. The default view is a compact month table with Strava, owned,
matched, Strava-only, and owned-only counts. Selecting a month reveals dated activity rows with source, distance,
duration, and match state. It does not offer deletion or replacement. Import and COROS backfill status appear above the
table so incomplete coverage is not mistaken for a real gap.

Expose a read-only connector tool returning the same summary and unmatched lists. This lets an assistant verify the
live import and answer coverage questions without scraping the page or receiving raw uploaded files.

## Phases

### `foundation` — Source-neutral identity and matching

Add the additive schema, canonical identity/fingerprint helpers, deterministic matcher, synthetic two-athlete tests,
and the Studio #153 regression manifest entry. Prove matching, ambiguity handling, provenance, idempotency, and athlete
isolation before connecting either importer.

### `coros_history` — Complete and repair COROS history

Implement the persisted full-history cursor, daily-limit resume behavior, strict date parsing, FIT-authoritative date
repair, and sync diagnostics. Test multi-window history, malformed provider dates, out-of-order refresh, restart, and
no duplicate FIT downloads.

### `zepp_import` — Safe Zepp run import

Build the zip/multi-CSV parser, temporary upload flow, run normalization, heart-rate aggregation, import summary, and
synthetic regression fixtures. Test malformed rows, archive safety limits, UTC offsets, duplicate imports, and account
isolation.

### `coverage` — Monthly coverage view and read-only tool

Build the monthly comparison query, History coverage page, unmatched detail lists, incomplete-sync warning, and
connector tool. Test matched and unmatched counts across month boundaries and verify that Strava rows are unchanged.

### `live_validation` — Import and verify the real history

After deployment, run the COROS backfill to completion, upload the real password-free Zepp export through the private
page, and use the connector coverage result plus recent-error checks to verify the earliest/latest owned dates,
plausible monthly totals, unmatched examples, and a successful deploy. Record only aggregate verification in Studio;
do not copy the export or activity details into GitHub.

## Completion gate

The report is done only when all five phases are deployed, COROS reports a completed history cursor, the Zepp import
finishes with its skipped-row summary, every month in the requested interval appears in coverage, Strava remains
unchanged, the Studio #153 regression tests pass, and the live connector check reports no unexplained import or match
errors. Reopen if a repeat import creates duplicates, a provider restart loses progress, invalid dates enter the log,
or the monthly totals change without a source-data change.
