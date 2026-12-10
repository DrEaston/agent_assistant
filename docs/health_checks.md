# Dieter health checks

Studio report #126 (Dec 9, 2026). Dieter should exercise the important paths that have broken before, show their
state on Now, and file one useful regression report before Curtis has to discover the problem himself. These are
production canaries, not a second test suite: they verify the live wiring and durable state that unit tests cannot.

**Intake:** health checking is part of Studio's existing job of finding and managing problems in Dieter. The
orchestrator, results, and report lifecycle belong in `apps/issues/`; reusable probes stay beside the behavior they
inspect and return a small common result. This adds no app and makes no AI call.

## Outcome

- The existing hourly tick runs every enabled check once per hour, with a lease so overlapping instances do not
  run a check twice.
- Studio's Now page has a Health section showing every check, the report it protects, whether it is on, its latest
  result and detail, and when it last ran and last passed. Each check has a one-tap on/off control.
- A first failure opens one Studio report named `[Health] <check> failing since <time>`, records concise evidence,
  flags it as a regression linked to the protected report, and remembers that report. Later failures update the
  same incident rather than opening duplicates.
- The first pass after recovery adds a recovery note and closes the incident automatically. A later failure opens
  a new incident, preserving the earlier history.
- Now shows how many incidents health checks opened in the current seven-day window. The count is based on health
  incidents, not every regression report.
- A bad check never prevents the other checks, the hourly tick, or Now from working. Probe errors are themselves a
  failed result with safe diagnostic detail.

## State and runner

Add `apps/issues/health.py` for the registry and runner, backed by additive tables created on first use through the
Studio store:

- `studio_health_checks`: stable key, enabled flag, protected report, last run, last pass, current state, failure
  start, short detail, open incident report, lease expiry, and update time;
- `studio_health_runs`: check key, start and finish times, outcome, short evidence, and incident report, retained
  for a bounded diagnostic window.

The code registry is the source of check names, protected-report links, and probe functions; the table contains
only settings and runtime state. Removing or renaming a key requires an explicit compatibility alias. Evidence is
bounded plain text and must contain no user content, tokens, callback bodies, or exception locals.

`apps.issues.routes.tick()` calls `run_due_checks()` before the existing digest work. It uses one atomic lease per
check, commits each result separately, and applies a timeout. A check due at the top of an hour may run on the first
tick after that hour; missed hours are not replayed. Disabled checks remain visible and do not run. The runner can
also execute one named check in tests and from an authenticated internal diagnostic endpoint, but the UI exposes
only enable/disable, not a button that mutates production on demand.

Report creation and recovery go through Studio's existing store methods, so actions, backups, ordering, and status
history remain consistent. Health reports are tagged by their durable check key, not matched by title. Opening an
incident sets its regression metadata with `caused_by_report` equal to the check's protected report. Recovery closes
only the incident recorded for that check; it never closes a report Curtis reopened or changed after recovery.

## Probe contract and safety

Every probe returns `ok`, a short machine-safe summary, and optional evidence fields. A probe is either:

1. an **invariant**, which reads existing operational rows or a public asset and changes nothing; or
2. a **canary**, which uses the dedicated synthetic user and a unique `health:<check>:<run>` marker, suppresses all
   push delivery, and cleans up only rows carrying that exact marker in a `finally` block.

Canaries never use Curtis's user id, subscriptions, reports, projects, workouts, or notifications. The shared
canary helper rejects a real user and gives marked rows a short expiry so a later cleanup pass can remove leftovers
after a process crash. Notification checks stop before web-push delivery: they verify the intended row or payload
was accepted by the notification store with a test subscription. HTTP checks have a short timeout and fetch only
Dieter's configured public base URL. Missing canary configuration fails the affected check clearly rather than
falling back to real data.

## Checks

The initial registry contains these ten checks, delivered in related batches:

1. **Strava run intake** (protects #120): submit a signed, synthetic Strava create event for an activity with no
   COROS duplicate, process it through the same callback service, and verify the marked workout exists within the
   allowed window; clean up the marked activity and workout.
2. **Held build callback** (protects #114): send a synthetic held-PR build result through the callback service and
   verify its merge notification is written in that same request; suppress delivery and clean up the marked build,
   report, and notification.
3. **Closed PR merge cleanup** (protects #111): inspect open merge/ready notifications against GitHub's cached PR
   state and fail if one points to a merged, closed, or conflicted PR; the probe does not close it itself.
4. **Build restart loop** (protects #118 and #119): query build history and fail when one report or project was
   started more than twice in an hour without any recorded commit or pull request. This is an invariant over the
   same start-attempt data used by the scheduler.
5. **Codex worker identity** (protects #121): fail when a running Codex build's selected worker is stale/offline or
   when more than one live worker identity is checked in. Multiple records for one stable instance are not counted
   as multiple workers.
6. **Service-worker click fallback** (protects #101 and #106): fetch live `/sw.js` and verify the versioned click
   handler contains the required focus/open fallback contract. The contract is exported beside the service-worker
   implementation so the probe does not rely on fragile formatting.
7. **Studio Now navigation** (protects #94): fetch the authenticated canary Now page and verify a successful render,
   the Now navigation item, and its selected state using stable test markers rather than visible wording.
8. **Completed to-do notification** (protects #99): create a marked canary to-do and notification, complete it
   through the normal Assistant service, and verify the notification closes; suppress delivery and clean up.
9. **Studio deletion audit** (protects #60 and #98): require every report removal to have a soft-delete audit row
   written by the one supported deletion path, and fail on any hard-delete audit violation since the last pass.
   Implementing this check first converts the current hard delete to an additive soft-delete state; existing
   reports are unchanged and no health run deletes a report.
10. **New error class** (protects the health system): group the last hour of `core.errors` entries by stable
    location and exception class, compare them with the previously acknowledged baseline, and fail on a class not
    seen in the preceding seven days. Repeated instances of a known class remain visible in recent errors but do
    not open duplicate health incidents.

The GitHub-backed checks share the existing cached pull-request reader and its rate limits. A GitHub outage is
reported as “could not evaluate” and fails that check; it never guesses that an item is healthy or mutates GitHub.

## Now

Extend `apps/issues/templates/studio_now.html` with a Health section below current work and before historical
regressions. Each compact row shows the check name, `OK`, `Failing`, `Not run`, or `Off`, relative last-run time,
last-passed time when failing, and its short detail. A failing row links to its health report; the protected report
number is also visible. The weekly line reads, for example, “2 breakages caught in the last 7 days.”

The enable/disable form is admin-only, CSRF-protected by the existing form pattern, and changes only that check's
setting. Turning a failing check off does not close its incident. Turning it back on makes it due immediately; a
successful run then performs the normal recovery transition.

## Delivery

Build after the regression-test fixtures from #117 and the scheduler safeguards from #119. Deliver one pull
request per run, in this order:

1. **Framework and Now:** schema, registry, leases, runner, incident/recovery lifecycle, switch, weekly count, UI,
   and deterministic fake probes. This establishes the contract without touching other apps.
2. **Build and notification checks:** held callback, closed-PR cleanup, restart loop, and Codex worker identity.
3. **Browser and data-integrity checks:** service worker, Now/navigation, to-do completion, soft-delete audit, and
   recent error classes.
4. **Strava canary and live validation:** synthetic account helper, callback-to-workout check, crash cleanup, then
   run all ten checks live and verify incident deduplication and recovery with one deliberately failing fake probe.

Phases 2–4 reuse the common probe result and canary helpers rather than adding check-specific schedulers. Another
app adds a check by registering a read-only probe or a marked canary that follows the same contract; Studio handles
timing, display, incidents, and recovery.

## Tests and live checks

Tests are named for the protected behavior, following #117's regression convention. At minimum they prove:

- the hourly runner leases atomically, skips fresh/disabled checks, does not replay missed hours, and isolates an
  exception or timeout to one result;
- first failure opens and links one regression report, repeated failures reuse it, recovery notes and closes it
  once, and a later failure creates a new report;
- disabling and re-enabling preserve incident state and make the check due immediately;
- Now renders every state and weekly count, and a failed health read never hides the rest of Now;
- canaries reject a real user, never call push delivery, clean only their marked rows, and expire crash leftovers;
- each of the ten probes has a passing fixture and a fixture reproducing the named historical failure;
- report deletion is soft and audited, error-class baselines are stable, GitHub unavailability is explicit, and
  service-worker/navigation contracts survive harmless formatting changes;
- the full `python -m unittest discover -s tests` suite passes in every phase.

After the final deploy, check the live Health section, timestamps, and enable switch; run all checks once; induce a
failure only through the dedicated diagnostic fake probe; confirm one linked regression report is opened, not
duplicated on a second run, then recovered and closed. Confirm `studio_recent_errors` has no new deployment error.

## Decisions recorded

Use Studio as the single owner, the existing hourly tick, and per-check leases. Prefer read-only invariants; use a
strictly isolated canary only where exercising the write path is the point. Health incidents are ordinary Studio
regression reports with a durable check link, and recovery closes only untouched system-owned incidents. No cloud
scheduler, paid service, AI call, phone push, or real-user mutation is needed.
