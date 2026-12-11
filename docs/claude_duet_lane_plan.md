# Claude Duet build lane

Studio report #159 (Dec 11, 2026). This extends the shared scheduler from #151 and the runner eligibility work from
Studio #119. Claude Duet is a separate, externally polled lane: it runs in Anthropic's cloud, has the Dieter connector and
GitHub access, but has no resident worker that Dieter can dispatch directly.

## Outcome

- A report can be assigned to **Claude Duet**, and that assignment is visible in Studio and in its build history.
- Assigned work is reserved for Duet. Claude, Codex, Start now, chaining, and Always on skip it instead of racing to
  build the same report.
- Duet polls one connector entry point when Curtis messages it or its routine runs (no more than hourly). The entry
  point applies the same report status, prerequisites, approval, attempt-limit, execution-requirement, and active
  file-claim gates as the existing scheduler, then atomically leases one eligible report to that Duet identity.
- Duet renews the lease while working and reports the branch, pull request, result, and final Studio status through
  the connector. Its work is attributed to `claude_duet`, not folded into the existing Claude lane.
- A stale lease becomes eligible for Duet again; it never silently falls back to Claude or Codex. Curtis can reassign
  it explicitly if Duet cannot finish it.
- The lane abstraction uses stable machine keys (`claude`, `codex`, `claude_duet`) and display labels, so a future
  Gemini lane can reuse the reservation and lease contract without Duet-specific scheduler branches.

## Ownership and lifecycle

Lane assignment belongs to the work item, while a lease belongs to one build attempt. Assignment is durable and
answers “who may take this?”; a short renewable lease answers “is that lane already taking it?” This keeps an hourly
cloud routine safe without pretending it is an always-connected worker.

1. Curtis assigns a ready Studio report to Claude Duet. Existing unassigned reports keep today's Claude/Codex
   preference behavior.
2. Duet calls a connector claim tool. In one transaction Dieter scans Duet-assigned reports, skips every hard or
   temporary gate, creates a normal build attempt with `builder_lane=claude_duet`, and returns the report, its plan
   progress, claims, and repository instructions.
3. Duet posts progress/lease renewals and then a structured completion. The normal reply application records its PR,
   status note, question, execution requirements, and plan phases; it does not invent a second status path.
4. A completed or explicitly released attempt clears the lease. An expired attempt is retained in history and may
   be retried by Duet under the existing attempt limits.

File claims remain authoritative across every lane. Assignment does not pre-claim files: Duet declares the expected
paths before editing, and the shared collision check can block its attempt just as it blocks Claude or Codex.

## Connector contract

Add narrow Duet-facing tools on top of shared scheduler/store methods:

- `studio_duet_claim`: identify the Duet runner, atomically lease the next eligible assigned report, and return the
  same build packet used by a Dieter build.
- `studio_duet_progress`: renew the lease and append a short progress event.
- `studio_duet_complete`: validate and apply the standard structured reply, including PR and report/plan progress.
- `studio_duet_release`: release before code changes when the packet is not buildable, preserving the reason.

The tools authenticate the connector user and accept no arbitrary user or lane override. Claim and completion are
idempotent so a routine retry cannot create two attempts or apply the same result twice.

## Repository and merge boundary

Duet follows the repository's normal branch, test, pull-request, CI, merge, and deploy rules. It may merge ordinary
green pull requests, but the existing safety-workflow hold rule still applies. Because Duet cannot delete GitHub
branches, GitHub's **Automatically delete head branches** repository setting is an operational prerequisite; Curtis
must enable it outside this code change. Dieter records a merged PR as complete even if branch cleanup is delayed.

No phase changes account credit settings, schedules a paid routine, raises concurrency or daily attempt limits, or
changes the deploy, undo, or automerge workflows.

## Phases

1. **Reserve and attribute the lane.** Add additive lane assignment and builder attribution storage, shared lane
   constants, Studio/Now read models, and scheduler exclusion so Claude and Codex skip Duet-reserved work.
2. **Lease work through the connector.** Add the atomic claim, renewal, release, and standard-completion connector
   flow, reusing prerequisites, limits, plan progress, execution requirements, and file claims.
3. **Show and operate the lane.** Add the small Studio assignment control and builder/lease state, plus written Duet
   routine instructions and the repository auto-delete prerequisite. Do not create or pay for a routine in code.
4. **Prove isolation and recovery.** Add Studio #159 regression tests for single-winner claims, Claude/Codex
   exclusion, shared gates and claims, attribution, idempotent completion, lease expiry, reassignment, and the safety
   workflow hold rule.

Each phase remains reusable: another cloud model registers a lane, receives an assignment, and uses the same lease
and completion protocol; only its connector-facing label and external routine instructions differ.
