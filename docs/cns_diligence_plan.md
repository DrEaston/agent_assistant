# CNS diligence workspace

Studio report #294 (Dec 19, 2026). This plan adds a private, paper-only clinical-trial reading and calibration
workspace for Project #28. It uses public ClinicalTrials.gov data and Curtis's own notes; it does not connect to a
brokerage, place trades, recommend position sizes, buy data, or present itself as investment advice.

## Intake and fit

This is part of Assistant's existing project and research work, so it belongs in `apps/assistant/diligence/` and is
linked from Assistant and Project #28 rather than becoming a separate app or tile. Trial fetching, normalization,
calibration math, and memo rendering are small reusable modules inside that package. Another Assistant research
page could reuse them by passing a normalized public trial record and an authenticated owner ID.

The six named 2027 trials are starter references, not protocol facts committed to this public repository. Their
current metadata is fetched through the same API path as a pasted NCT ID and cached in owner-scoped data. Tests use
synthetic payloads only. API failures leave already saved trials readable and explain that fresh metadata is
temporarily unavailable.

## Experience

`/apps/assistant/diligence` has the standard page header, a compact calibration summary, an add-by-NCT form, a
starter-trials picker, and a filterable list. Each row shows sponsor/ticker, drug and mechanism, phase/enrollment,
status, estimated primary completion, verdict, locked probability, and open/resolved paper status with Brier score.
Ticker and mechanism can be corrected in the reading view because ClinicalTrials.gov does not reliably supply them.

`/apps/assistant/diligence/<nct_id>` is one mobile-friendly reading page using the shared shell and components. It
contains normalized protocol details, safe external research links, optional cash/burn inputs with calculated
runway, four structured note fields, calibration controls, resolution, and Markdown memo copy. There are no inline
styles, legacy page classes, live-search requests while typing, or client-side-only persistence.

Locking is an explicit confirmation action. Before lock, verdict, probability, thesis, and paper size remain
editable. Lock stores their snapshot and UTC timestamp append-only; later edits create a new working draft but do
not alter the locked record. Resolution records outcome 1 or 0 once and computes `(probability / 100 - outcome)^2`
from the locked probability. A correction is a separately timestamped resolution event rather than an overwrite.
The overview uses the latest resolution while retaining the audit trail.

The memo is rendered on the server from the saved protocol snapshot, notes, financial inputs, latest lock, and
resolution. Its footer says it uses public information, is a paper diligence exercise, and is not investment advice.
The copy button copies that rendered Markdown; a plain download/copy fallback remains usable without JavaScript.

## Data, ownership, and network boundary

An additive `apps/assistant/diligence/store.py` creates tables on first use and saves through `db._commit()`:

- watchlist entries: owner ID, NCT ID, normalized protocol JSON, source update/fetch times, editable ticker and
  mechanism, and archive state;
- working notes: owner ID plus NCT ID, the four note fields, optional cash and burn, draft verdict/probability/thesis/
  paper size, and update time;
- lock events: immutable owner/NCT snapshot, probability, verdict, thesis, paper size, protocol snapshot hash, and
  UTC timestamp;
- resolution events: owner/NCT lock reference, binary outcome, computed Brier score, optional public source note,
  correction-of reference, and UTC timestamp.

Every query includes the authenticated owner ID. Assistant authorization rejects Kitchen-only beta users before a
trial lookup, including POST routes. NCT IDs are canonicalized and validated (`NCT` plus eight digits); users cannot
supply an arbitrary URL. The ClinicalTrials.gov adapter constructs its fixed API-v2 URL and calls the existing
SSRF-safe shared fetcher from Studio #285 with response-size and JSON checks. Research links are generated from
validated identifiers or URL-encoded search terms and are never fetched by Dieter.

Starter selection and pasted IDs are deduplicated per owner. Public API metadata may be refreshed, but refresh never
changes notes, locks, or resolutions. Export and overview calculations read only the requesting owner's rows.

## Acceptance checks

1. An authorized Assistant user can add a valid NCT ID from a mocked API-v2 payload or choose any starter; invalid,
   missing, oversized, offline, and malformed responses fail safely without losing saved work.
2. The overview filters the owner's trials and accurately summarizes memo count, locked predictions, and the mean
   Brier score over resolved locks. A second user and a Kitchen-only user cannot read or mutate them.
3. The reader normalizes title, conditions, interventions/arms, endpoints, enrollment, status, and completion date,
   and generates only the four approved public research links: the ClinicalTrials.gov record, PubMed by NCT ID,
   PubMed by drug and condition, and SEC EDGAR search by sponsor.
4. All four note fields and optional financial inputs persist. Runway is shown only for positive burn and uses
   `cash / quarterly burn * 3` months.
5. A lock preserves the exact prediction and timestamp. Later draft edits cannot alter it. Resolution uses the
   locked probability, preserves corrections, and calculates Brier scores at boundary and midpoint cases.
6. Memo Markdown contains the saved scientific notes, calibration state, source attribution, and scope note without
   exposing another user's data or implying live trading.
7. Route, store, adapter, authorization, memo, calibration, design-rule, dark-mode, and narrow-layout tests pass
   without network access.

## Phases

1. **Plan and boundaries** (`plan`): agree the pages, immutable event semantics, ownership, public-data boundary,
   reusable module seams, acceptance checks, and build order in this document.
2. **Trial adapter and records** (`records`): build normalized ClinicalTrials.gov parsing, fixed-host safe fetching,
   starter references, owner-scoped additive tables, authorization, and unit tests.
3. **Watchlist overview** (`overview`): add routes and the shared-design overview with add, starter selection,
   filtering, summary calculations, and isolation/route/design tests.
4. **Reader and notes** (`reader`): add protocol reading, safe research links, four persistent note pads, editable
   ticker/mechanism, financial inputs, runway calculation, and tests.
5. **Calibration and resolution** (`calibration`): add immutable lock and resolution event flows, Brier summaries,
   confirmation/error states, and audit/isolation/math tests.
6. **Memo and project links** (`memo`): add server-rendered Markdown copy/download, scope note, Assistant navigation,
   and Project #28 deep-link integration without coupling the app to one project's data.
7. **Live verification** (`live`): verify the deployed routes with an owner account, add and reopen a public trial,
   exercise a synthetic paper lock/resolution, inspect recent errors, and document anything that cannot be checked.

The phases are ordered so each pull request can remain useful and testable if ClinicalTrials.gov is unavailable.
No additional product or visual decision is required: the report already specifies a compact shared-design list and
focused reading page, and this plan defines the ambiguous lock/correction behavior conservatively as append-only.
