# Studio #394 — Show lanes by computer and offer one optional laptop job

Studio owns the Now view in apps/issues. Keep the history timeline and controls.
Use core/chat/builds.py for a single per-user availability snapshot so another
app can show the same counts without interpreting worker names.

## Plan (plan)

Agree on the window for **Take one job** before implementing the view and
reservation. Recommend checking the queue once while the person is present.
If nothing qualifies, explain why and immediately return to standby. The other
choice is to keep the request open only during the active laptop session,
with a visible cancel action. Neither choice allows unattended polling after
that session or a second job. The choice determines what state must persist.

## Identify computers (identity)

Use private, server-side assignments for primary and laptop roles and display
aliases. Never commit actual machine identifiers or names. Resolve each check-in
from its authenticated principal, owner, service type and allowed slot. A
shared credential, reported hostname, slot_identity suffix or matching label
alone cannot establish the machine. Keep existing credentials and claim paths
intact. Show unknown or conflicting workers under Unmapped with their work,
without crediting a target slot. Leave unverified targets planned. If no
trusted binding exists, leave overflow unavailable pending separate provisioning.

Coordinate with #393 on the authenticated Ask identity. Separate service and
build heartbeats even on the same computer. Test spoofed names, duplicate or
out-of-order heartbeats, cross-user isolation and Ask-only check-ins.

## Show actual capacity (now)

Propose a compact group per computer above the Build timeline. On phones,
stack the groups. Give each lane a text status, last check-in age (or Never),
current report link when authorized and an idle reason when free or blocked.
Use the private aliases from the report with these target roles.

| Computer | Build targets | Other services, excluded from totals |
| --- | --- | --- |
| Primary | Codex 1, Codex 2, Claude 1 | Ask, GPU Research |
| Laptop | Overflow 1 (Codex) | Ask only if configured |

Show busy for an owned active job even if new work is disabled. Flag stale
check-ins separately and keep jobs visible through expiry or recovery. Otherwise
distinguish planned (no binding), disabled (configured off), offline (missing
or stale heartbeat), standby (no laptop request), blocked (give the reason)
and ready (can accept work now). Never infer a local Claude slot from cloud runs.

Intersect verified fresh slots with existing free-slot and provider gates.
Deduplicate by physical slot, subtract all active reservations, cap by remaining
machine and shared quota limits and exclude services and unmapped slots.
An empty queue can leave a ready slot idle. Explain capability mismatches.
Do not change routing to match this display. Test counts against mixed states,
pauses, stale leases, duplicate slots and shared limits. Extend test_now_screen,
run design rules and check narrow and wide previews.

## Take one job (overflow)

Expose the action only to the authorized owner in a verified laptop session.
Bind a single-use request to that session and computer with server-side expiry
and replay protection. Never register the laptop as a general polling worker.
Keep opt-in separate from normal check-ins and automatic dispatch. Reuse
existing Codex eligibility, ordering, file claims, quota, capability and pause
checks. Do not bypass routing or add slots.

At _reserve_codex_build, recheck session validity and all gates under the
reservation lock. In one database transaction conditionally consume the
request and reserve a still-queued build, enforcing one active laptop build
across providers and sessions. Roll back both on a lost race. Fence retries
with the existing attempt token. Reject another tap while pending or busy.
Cancel unused permission on expiry, disconnect or sign-out. Let an accepted
job finish. Completion, release, failure and lease recovery never rearm it.

Race two tabs, two workers and a primary claim in tests. Cover no match,
expiry before and during work, replay, quota exhaustion, restart and a running
legacy job. Run focused tests and the full shared-core suite. Verify deploy
and recent errors with read-only checks. Use fixtures for laptop and GPU tests.

No installation, activation, job migration, slot changes, credential changes,
paid fallback or GPU launches. Preserve all existing review and rollout gates.
