# Studio regression coverage plan (Studio #117)

## Outcome

Every completed Studio report that fixed a bug or promised observable behavior has one auditable disposition:

- one or more automated regression tests named for the report; or
- a short, specific reason that automation is not possible, plus the check that replaces it.

The existing `ci` workflow already runs every `tests/test_*.py` file on pull requests and `main`. This work will
put the inventory verifier and all new regression tests in that suite, so a protected behavior failing also fails
the required `ci` check. It will not change app behavior merely to make an old report easier to test. If a new test
finds a live defect, that defect becomes its own Studio report.

## Source of truth

Update (Dec 13, 2026, Studio #194): the shared manifest was split into one file per report,
`tests/studio_reports/NNN.json`, so parallel builds stop clashing; the table is printed by
`scripts/studio_regression_coverage.py` instead of committed. The fields below are unchanged.

Add a public, reviewable manifest at `tests/studio_regressions.json`. Each entry has:

- `report`: the Studio report number;
- `kind`: `test`, `not_testable`, or `not_behavior`;
- `tests`: fully qualified unittest names for `test` entries;
- `reason`: required for the other two dispositions;
- `replacement_check`: required for `not_testable` entries.

The manifest contains no report text, history, or personal data. Report history stays in Dieter. A generated
Markdown table at `docs/studio_regression_coverage.md` gives the readable report-to-test view from the same data,
so the two views cannot drift.

A verifier in `tests/test_studio_regression_coverage.py` will fail when:

- a manifest row is malformed, duplicated, or out of report-number order;
- a named test cannot be imported and found by unittest;
- a `not_testable` or `not_behavior` entry lacks its required explanation;
- the generated coverage page differs from the manifest; or
- a report in the checked-in completed-report inventory has no disposition.

The completed-report inventory must be exported through Dieter's connector during each audit batch. The export
keeps only report number and completion state; the agent reads the private report and history through the connector
to decide its disposition, but does not copy private content into the repository.

## Test shape

Prefer testing the smallest stable boundary that expresses the promise: stores for saved data, connector or route
functions for actions, and rendered or parsed output only when visibility is itself the promise. General rules get
parameterized/property-style cases rather than one example. Test methods start with `test_studio_NNN_`, and their
docstrings briefly state the protected promise. One test may protect several related reports, but every report has
its own manifest row.

Examples from the report become the first acceptance set:

- #94: Studio navigation exposes Now and the retired URL redirects;
- #95/#99: to-do notification links persist and completion clears every notification for that to-do;
- #101/#106: notification clicks resolve relative URLs and recover from focus rejection or timeout;
- #102: posting sends high-urgency push notifications within the request;
- #103: Codex callbacks refresh the heartbeat and start the next ready build;
- #114: held-pull-request merge work is created by the build callback;
- #96: capstone labels come from Strava without a labeling prompt.

Existing tests count when they really assert the promise. Rename or wrap them with a report-numbered method so a
failure tells Curtis which report regressed, without duplicating coverage.

## Phases

Each implementation phase is one pull request and leaves the manifest complete for the reports audited in that
phase. Later phases begin automatically after the prior one merges.

1. **Harness and current high-risk behavior.** Add the manifest, verifier, coverage-page generator/check, and the
   explicitly named #94/#95/#96/#99/#101/#102/#103/#106/#114 tests. Update the build prompts and
   `docs/claude_runs.md` so a fix cannot be reported done unless its report-numbered test or justified disposition
   is included. Do not change the three protected safety workflows.
2. **Studio, notifications, and builds.** Use the connector to audit every completed report in these areas, newest
   first. Reuse existing tests, fill behavioral gaps, and record justified exceptions.
3. **Assistant and shared core.** Audit completed reports for projects, to-dos, scheduler, memory, navigation,
   authentication, and shared services.
4. **Trainer.** Audit completed Trainer and Strava reports, using store/connector boundaries where external APIs
   cannot be called in CI.
5. **Kitchen and remaining apps.** Audit Kitchen without touching `apps/kitchen/thanksgiving/` unless a completed
   Thanksgiving report specifically requires it, then cover Music and uncategorized reports.
6. **Reconcile and lock the gate.** Re-export all completed reports, resolve every missing disposition, verify the
   generated coverage page, and add the completion guard to every Studio completion path. The guard accepts a
   report-numbered test/disposition included in the deployed manifest; administrative closures that promise no
   behavior use `not_behavior`. Tests cover the guard itself and ensure agent/build instructions cannot bypass it.

## Completion rule going forward

Every bug fix pull request adds or updates a `test_studio_NNN_...` test and its manifest row. If automation is truly
impossible, the same pull request records `not_testable` and its replacement check. The build prompt, Codex worker
prompt, and scheduled-run instructions state this rule. The final completion guard prevents `done` while a report
has no deployed disposition and explains what is missing; it does not infer coverage from a pull request title or
an agent's note.

## Checks for each phase

- Run `python -m unittest discover -s tests` locally.
- Confirm the pull request's required `ci` check passes before merge.
- Confirm deployment succeeds.
- For an audit phase, compare the connector's completed reports in that area with the manifest and coverage page.
- File any behavior failure exposed by the audit as a separate Studio report; do not silently expand this work into
  an app fix.

## Deliberate limits

- The repository will not contain private Studio report text or history.
- This plan does not change CI workflow structure: unittest discovery already supplies the merge-blocking gate.
- A line-coverage percentage is not evidence that a promised behavior is protected, so percentage targets are not
  used as the completion measure.
- Historical exceptions are explicit and reviewable; they are not silently omitted.
