# Build collision prevention

Studio report #111 (Dec 8, 2026). Dieter can run Claude and Codex builds concurrently, but the current scheduler
only keeps two builds in the same Studio Area apart. That does not protect shared files, stale branches, or a held
pull request after `main` moves. This plan makes the files a build expects to change the scheduling boundary, then
keeps every open pull request current until it can merge.

**Intake:** this is part of Assistant's existing build system. The reusable scheduling and claim data belongs in
`core/chat/`; the Claude workflow and PC worker remain small clients of it. It does not add an app or a page.

## Outcome

- Before work starts, every build records a conservative claim: exact files when known, plus directory or shared
  resource claims when the exact files are not yet knowable.
- Dieter never dispatches two builds whose active claims overlap. A blocked build stays queued and Now says which
  running build and claim it is waiting for.
- A claim is visible on Now and can be widened while the build works. Widening that conflicts with another active
  build pauses the newer build before its next edit.
- Every open Dieter pull request is refreshed after `main` moves. Dieter updates the branch, reruns CI, and leaves
  a clear failure for an agent when Git cannot resolve the conflict automatically.
- A build cannot become mergeable on stale CI: the final merge gate requires its branch to contain current
  `main`, its claims to cover its changed files, and CI to have passed for that refreshed head.
- The claim, waits, refreshes, conflicts, and final result are retained with the build. This provides the useful
  audit trail requested by the report without coupling scheduling to the separate executive-decision model.

## Claims

Add two additive tables, made on first use with the rest of the chat build schema:

- `dieter_build_claims`: build, normalized claim, kind (`file`, `directory`, or `resource`), state, source, and
  timestamps.
- `dieter_build_events`: build, event kind, short machine-readable detail, and timestamp. Events include claim,
  wait, widen, refresh, conflict, release, and merge.

Claims use repository-relative POSIX paths. A file overlaps the same file or a claimed parent directory; two
directories overlap when either contains the other. Resource claims cover shared behavior that spans generated or
indirect files. The first protected resources are `navigation`, `notifications`, `build-scheduler`, and
`service-worker`, each mapped in one tested registry to its current files. Unknown or invalid paths are rejected,
not silently treated as safe.

The initial claim comes from the report's approved plan or next-step note when present. Otherwise the picker makes
a conservative claim from the Area's ownership map and the prompt tells the agent to narrow it after inspection.
Before its first edit, the agent writes `.dieter-claims.json` and posts it with `dieter_chat.py claim`; the Claude
workflow and Codex worker use the same endpoint and format. Claims may widen, but never shrink during a run.

If a widened claim overlaps work that started earlier, the newer build becomes `claim_waiting`. Claude receives a
stop signal between tool calls; the PC worker receives the same signal through its existing poll. Its branch and
notes remain available, and Always on resumes it after the older claim is released. This makes ordering
deterministic instead of relying on which agent notices the overlap first.

Claims stay active while a build is running and while its pull request is open. They release when the pull request
merges or closes, or when work ends without a branch or pull request. A failed or stopped build with saved work
keeps its claim so a different build cannot overwrite the unfinished branch; abandoning that work explicitly
releases it.

## Dispatch and Now

Replace the one-build-per-Area test with one shared `claim_conflicts()` check used by Start now, Always on, Claude
dispatch, and the Codex check-in. Area remains a fallback claim for older queued work, so deployment is backward
compatible and does not suddenly run existing same-Area items together.

Now shows each running build's short claim summary (for example, “navigation + 2 files”). A waiting item says
“Waiting for build 312: navigation” rather than merely naming an Area. The API returns normalized summaries, not
private report text or diffs.

## Keeping pull requests current

A repository-level reconciler runs in three places:

1. after any Dieter pull request merges;
2. before the picker dispatches more work;
3. on the existing scheduled queue pass, so held and manually opened pull requests are not missed.

For every open Dieter work item whose head is behind `main`, it asks GitHub to update the branch. An ordinary
behind branch is updated immediately. A branch GitHub reports as conflicted is queued for an agent refresh: merge
current `origin/main` into the work branch, resolve only files inside its claims, run the full test suite, push,
and record the new head. The refresh is build-system work tied to the original report; it does not create a second
pull request.

The reconciler is idempotent, uses a per-pull-request lease, and rate-limits retries. A held pull request is still
refreshed; `hold` prevents merging, not maintenance. A fork pull request or a repository outside Dieter's approved
build destinations is reported but never modified.

Automerge's final gate checks three facts from GitHub and Dieter: the pull request is not held, its head contains
the latest `main`, and CI succeeded for that exact head. It also compares the pull request's changed paths with its
claims. An uncovered path blocks merging and sends the work back to the agent to widen the claim; this is a clear
mistake signal, not an attempt to guess whether individual deleted lines restored old behavior.

This deliberately does **not** add a heuristic “reverted recent lines” detector. Git cannot reliably distinguish
an intentional rollback from stale code, while current-main ancestry plus file claims directly prevents both
failures in the report and is testable without false confidence.

## Delivery

This should be built before parallel Codex runs, in three pull requests after Curtis approves this plan:

1. **Claims and scheduling.** Add the schema, normalization and overlap rules, claim API/helper, fallback Area
   claims, picker enforcement, event log, and Now data. Both Claude and Codex use the same server-side gate.
2. **Pull-request reconciler** (built: `refresh-prs` workflow, drafted in docs/workflow_drafts/ until it can be added to .github/workflows/, and `.github/scripts/refresh_prs.py`; it updates only when a `REFRESH_TOKEN` secret exists, because a branch updated with the workflow's own token gets no CI run; otherwise it labels `needs-refresh`). Detect behind/conflicted open work, update clean branches automatically, queue
   agent conflict resolution, keep held pull requests fresh, and show refresh state on Now.
3. **Final merge gate** (built: `.github/scripts/merge_gate.py`; the automerge change is drafted in docs/workflow_drafts/automerge.yml for Curtis to copy, since the app cannot push workflow files; claim coverage is not checked there yet). Require latest-main ancestry, exact-head CI, and claim coverage immediately before merge.
   Update the automerge workflow only in this phase; because it changes a safety workflow, that pull request gets
   `hold` and is merged only when Curtis explicitly says `merge <number>`.

Each phase is useful on its own and keeps its schema additive. Phase 1 must be live before any setting permits
parallel Codex workers. Phase 3 must not weaken GitHub branch protection or bypass an existing hold.

## Tests and checks

- path normalization rejects absolute paths, traversal, backslashes, empty claims, and repository metadata;
- file/file, file/directory, directory/directory, and resource overlaps are symmetric and deterministic;
- two different Areas that claim the same shared file never dispatch together;
- widening a claim pauses the newer build and preserves its work; release resumes it once;
- all dispatch paths and the Codex check-in use the same atomic claim transaction under concurrent starts;
- Now names claims and blockers without exposing report contents;
- a clean behind pull request updates once and reruns CI; a conflict queues one refresh and does not loop;
- held pull requests refresh but never merge;
- a moved `main`, stale CI head, or changed path outside the claim blocks merge;
- the full unit suite passes in every phase, followed by a live check with two synthetic overlapping reports and a
  deliberately behind held pull request before parallel builds are enabled.

## Decision recorded by this plan

Use claims plus current-main refresh and a strict final gate. Do not use line-history heuristics, and do not write
these operational events into `executive_decisions`: the build event table has the right lifecycle and avoids
mixing system telemetry with decisions made for Curtis. The implementation still waits for his approval of this
plan, one phase at a time; approving one phase does not approve the next.
