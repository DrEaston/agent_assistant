# Google Cloud cost telemetry in Studio

Studio #323 restores the unbuilt telemetry from retired Studio #269 without restoring its proposed Usage dashboard.
It adds a compact, read-only Google Cloud cost card in Studio and an owner-scoped connector reading the same cached
snapshot. This plan does not enable a billing export, create a cloud resource, grant IAM access, change a budget,
alter pipeline scheduling, or make a paid call.

## Intake and boundaries

This is **part of Studio's existing operational view**, not a new app or dashboard. Shared collection,
normalization, storage, forecasting, and alert logic belongs in `core/` so Studio and authorized assistants read
the same snapshot. Studio owns only its compact presentation. The card's exact existing page is a product choice
to settle before its UI phase; the recommended location is Now because it already holds build health and actionable
warnings. No Assistant Usage page is recreated.

This fits Dieter's mission by keeping his work moving while making an important operating limit visible and leaving
him in charge of cloud settings. It does not replace Google Cloud Billing, infer missing money, or automatically
change or stop resources.

## Supported sources and the capability gate

The first implementation begins with a read-only capability check and records the result. It may use only sources
that are already configured and authorized:

1. An existing Cloud Billing export in BigQuery is the source for daily actual net cost and service breakdown. A
   query selects the current billing month in the billing account's configured currency and Phoenix presentation
   time zone, grouping by invoice month, usage date, project, and service. It reports gross cost, credits, and net
   cost separately. The adapter discovers the export table through configuration; it never creates or changes one.
2. The Cloud Billing Budget API is the source of the named, configured budget amount and its filters. The dashboard
   displays the real returned amount (expected to be $40), currency, scope, and last read; `$40` is never a code
   default. If the API cannot be read, the budget is unavailable, not assumed.
3. Existing Google budget notifications may be consumed only if Dieter already has authorized access to their
   destination. Phase one alerts can instead be derived from successive cached cost snapshots, so this report does
   not create Pub/Sub topics, subscriptions, or duplicate Google's alarms.

The adapter must distinguish four outcomes: `not_configured`, `permission_denied`, `source_error`, and a successful
reading. A missing export or permission becomes a visible blocker with the exact missing capability; it never
becomes `$0`. The implementation links to Google's documentation for
[Cloud Billing export](https://cloud.google.com/billing/docs/how-to/export-data-bigquery),
[exported cost fields](https://cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/detailed-usage), and
[budget resources](https://cloud.google.com/billing/docs/reference/budget/rest/v1/billingAccounts.budgets/get).

Before enabling collection in production, verify the existing #266 billing review identified the correct billing
account, export table, budget resource, and read-only runtime identity. If any is absent, stop with the blocker;
enabling an export or widening IAM requires a separate decision from Curtis.

## Data contract and storage

Add a provider-neutral cost snapshot module, proposed as `core/cost_monitor/`. It owns an additive store created on
first use after database restore and written with `db._commit()`. Studio and the connector read one view model from
this module.

Each immutable collection records:

- source kind and source identifiers safe to display, collection start/end, success/error, and observed-through
  time supplied by the source;
- billing account alias (not a secret or full identifier in UI), currency, invoice month, reporting time zone, and
  the export's data latency label;
- gross cost, credits by category where supplied, and net actual cost as exact decimal strings/minor units;
- daily net totals and service totals for the selected month, including uncategorized rows instead of dropping them;
- budget resource identity, display name, amount, currency, filters/scope, and read time;
- query bytes processed and any job metadata needed to prove collection cost without storing credentials.

The current view is the newest successful snapshot plus the newest failed attempt. A failed refresh does not erase
the last good figures. Ownership is per Dieter user. No credential, raw billing row, project name, SKU description,
or personal billing detail is logged or committed to this public repository.

Retention starts with daily aggregates and service aggregates, not raw export rows. Keep enough snapshots to show
the current and previous billing month and to deduplicate alerts; define a bounded retention period in code and test
it. This avoids copying Google's billing ledger into Dieter.

## Calculations and honest labels

- **Month-to-date actual** is the sum of net cost through the source's `observed_through` time. Gross cost and total
  credits appear alongside it so net does not hide credits.
- **Remaining** is `budget amount - net actual`, allowed to go negative and labelled `over budget` when it does.
- **Estimated month end** is a Dieter estimate, never a Google actual: net actual divided by elapsed billing days,
  multiplied by days in the month. The label says `Estimated at current daily pace`, includes the method and sample
  count, and is unavailable before two complete days or when the source is stale.
- **Daily trend** uses complete source days. Partial/today data is visually marked and excluded from the average.
- **Service breakdown** reconciles to the displayed net actual within a defined rounding tolerance. Credits that
  Google cannot attribute to a service remain a separate line rather than being spread across services.

All calculations use the returned currency and invoice month. No exchange-rate conversion is in scope. Google
billing data can arrive late or be corrected; the page says `Billing data may be delayed` and gives both refreshed
and observed-through times.

## What Curtis and authorized assistants see

Use an existing Studio page and shared design components. Add one compact **Google Cloud cost** card with:

1. A compact summary row for month-to-date net actual, the clearly labelled month-end estimate, the real budget and
   remaining/over amount.
2. A small daily trend using the existing chart vocabulary, with partial days distinguished and an accessible text
   table/fallback.
3. A compact leading-services list ordered by net cost, with gross cost and credits available without implying they
   are extra charges. Detailed rows stay out of the card.
4. `Observed through`, `refreshed`, time zone, delayed-data note, and one status: current, stale, unavailable, or
   error. Stale data remains visible with its age.
5. A manual refresh action only when a source is configured. It is per-user, CSRF-protected, limited to one attempt
   per hour, runs the same collector as the scheduled job, and returns the cached result while another refresh is in
   flight. It cannot bypass the daily collection/query budget.

If collection is blocked, the section shows the specific read-only prerequisite and no numeric placeholders. This
is the intended first live result when the existing export or permissions do not exist.

Add an owner-scoped, read-only connector tool that returns the cached summary, recent daily costs, leading services,
budget, and freshness/status fields. It never triggers collection, returns raw billing rows, or exposes full billing
resource identifiers. Its values and unavailable state come from the same view model as the card.

## Refresh, query cost, and alerts

Run collection once daily after the existing hourly maintenance path is available, with a deterministic per-user
jitter so deployments do not cause a burst. Cache every successful result. Limit the BigQuery query to the current
invoice month, select only required fields, require partition filtering when the export supports it, set a maximum
bytes-billed ceiling, and reject a dry run that exceeds that ceiling. The initial ceiling is a conservative code
setting, not permission to spend; production activation requires evidence that the existing export query is within
the project's free/approved usage. Store bytes processed so telemetry cost can be reported as negligible or flagged.

Use the existing notification store and For you list. Do not create cloud alarms. Compare the new complete daily
total with a robust recent baseline (median of up to seven prior complete days) and post one actionable alert when:

- a complete day is at least twice the baseline and the absolute increase is at least $2; or
- actual net cost crosses 50%, 75%, 90%, or 100% of the returned budget; or
- the forecast first crosses 100% of budget; or
- successful data becomes more than 48 hours stale.

Alert keys include billing account alias, invoice month, alert kind, threshold/window identity, and the underlying
day or stale period. A later refresh updates the same condition rather than posting duplicates. Every alert links to
Usage, names the service(s) driving the increase when available, shows the compared amounts and observation times,
and says to check Google Cloud Billing. Recovery clears stale-source alerts; money alerts remain in history and do
not repeatedly push for the same threshold.

## Phases

1. **`capability` — Prove the existing read-only sources.** Add the source interfaces, configuration/capability
   check, normalized fixtures, and a connector-safe diagnostic. From an authorized PC/cloud session, verify the
   #266 account/export/budget identifiers without changing cloud settings. Stop with a precise blocker if either
   required source is unavailable.
2. **`actuals` — Collect and cache actual cost.** Implement the bounded BigQuery and Budget API adapters, additive
   store, daily schedule, source/error states, net/gross/credit normalization, query-cost evidence, and unit tests.
3. **`studio_card` — Show the shared snapshot in Studio and the connector.** After Curtis settles the existing
   Studio page, add the compact summary, daily trend, leading services, freshness and unavailable states there,
   plus the owner-only read-only connector and rate-limited manual refresh. Test ownership, mobile content,
   accessibility, stale/error behavior, connector/card parity, and that missing values never render as zero.
4. **`alerts` — Detect actionable increases without duplicates.** Add budget, forecast, daily-spike and stale-source
   rules through the existing notification system. Test threshold identities, delayed corrections, deduplication,
   recovery, and links.
5. **`live_validation` — Reconcile and measure.** Compare the displayed month total, credits, budget, and leading
   services with Google Cloud Billing for the same observed-through window; run two refreshes to prove caching and
   deduplication; record bytes processed and estimated telemetry cost. Mark the report done only after the live
   deploy succeeds and discrepancies or unavailable permissions are reported honestly.

Phases 2–5 continue without another approval when phase 1 finds the existing authorized sources. A missing export,
missing read-only permission, request to enable an export, IAM expansion, a paid resource, or a query above the
approved ceiling is a real blocker and must return to Curtis as a separate decision.

## Regression coverage and definition of done

Implementation adds `tests/test_studio_323_cloud_costs.py` and `tests/studio_reports/323.json`. Fixtures contain only
invented billing rows and budgets. Coverage includes credits and negative adjustments, invoice-month boundaries,
partial days, late corrections, currency separation, forecast eligibility, service reconciliation, source latency,
stale/error caching, per-user ownership, refresh rate limits, bounded query construction, budget scope, alert
deduplication, and no-number unavailable states.

Done means the live Studio card and owner-only connector show the same real authorized month-to-date net cost,
gross/credits, labelled estimate, recent daily trend, leading services, real configured budget and remaining amount,
freshness and delayed-data status; alerts are actionable and deduplicated; telemetry cost is measured and
negligible; and the values are reconciled for the same billing window. If authorized billing data is unavailable,
done instead requires a precise visible blocker and evidence that Dieter made no cloud/IAM/resource change and
invented no figures.
