# Studio #405 – Local research jobs

Studio owns this feature. Another app can attach its approved project action to
the same Studio directive and read the resulting stage summaries.

## Audit and boundaries

* #404 apps/assistant/routes.py project_start_now and core/chat/builds.py
  start_project queue an interactive build. Keep private starts manual. Use
  _report_dependencies and file claims for code preparation. A finished code
  build is neither experiment authorization nor proof a process exited.
* _worker_can_run checks repo and GPU capability. scripts/codex_build_worker.py
  local_repos intersects configured paths with LOCAL_REPO_ALLOWLIST. Its
  cached nvidia-smi -L probe or override only reports hardware presence.
  Neither measures available memory or other processes.
* _reserve_codex_build and fence use conditional updates and attempt tokens.
  Their slot accounting and lease recovery are unsafe for hours-long runs.
  Keep one Studio queue. Mark research work separately, exclude it from
  ordinary dispatch, timeout and retry scans. Bind one local journal to the
  primary companion, never one per build slot. It records ownership for a
  supplied directive and cannot pick work from the queue.
* #394 core/chat/machine_lanes.py snapshot excludes services from build
  counts. apps/issues/templates/studio_now.html currently prints only names.
  Worker names and a shared build key alone cannot establish device ownership.
* No paid services or downloads. Local costs are measured CPU, memory, GPU,
  electricity and disk for private artifacts. No reliable run duration or
  storage estimate before private recipe inspection and profiling.

## 1. Plan and restricted lifecycle (fixture)

Use synthetic inputs only. Test one immutable approval bound to Studio IDs,
revision and exact stage budgets. Drive CPU preparation, simulated GPU training
and evaluation from supplied events, with a redacted reporting projection.
Race claims across connections, replay after restart, fence old attempts,
hold unknown owners, validate checkpoints, reject stale resources and prove
external GPU work blocks training. No shell, live dispatch or production data.

## 2. Companion and Now (integration)

After independent review of the exact head and tests, extend existing
authenticated check-in and heartbeat routes (core/chat/routes.py) with
device-bound research events. Recheck approval, owner, revocation and
dependencies under the reservation lock. Require the same attempt on every
update. Persist a launch intent before starting a fixed local recipe. Verify
clean checkout, input digests, bounded output paths and checkpoint provenance.
Reconcile PID plus creation time and local job token on reconnect before
allowing resume or targeted cancellation. Never retry an uncertain launch.
Sample free RAM, CPU and GPU processes and free VRAM locally at admission,
including read-only discovery of #403. Incomplete visibility reserves GPU.
Keep process details local. Use existing check-ins only, bounded progress
and opaque artifact IDs. Render CPU and GPU state, dependencies and authorized
project/report links in Now. Test owner isolation, cancellation races,
restart, ordinary two-slot dispatch during training and phone layout.

## 3. Scoped rollout (rollout)

After review, green CI, deployment and live checks, reconcile existing runs
and outputs in the allowlisted checkout before binding P29/#351, then #123.
Require an owner-approved immutable sequence, measured budgets and applicable
license and size approvals. Reuse verified completed stages. Never adopt or
interrupt external work. Test one authorization through project history with
no repeated starts, duplicate launch, private uploads or model deployment.

### Integration checkpoint: observation only

The paired companion requests a short-lived probe on its existing wait call.
Studio checks the authenticated owner and the unique pinned device on issue,
receipt and display. The probe lease is single-use and expires 15 seconds
after issue. Measurements are process-local and advisory. Restart, missing
readings or routing to another instance can leave Now showing unknown.
Only aggregate availability goes over the wire. The updated companion files
must be installed together after review. No credentials go to build slots.

This does not authorize execution. The durable Studio reservation, approved
recipe and dependency checks, local remeasurement at launch, process recovery,
cancellation and owner-scoped result links remain integration work. Do not
infer that an empty compute list excludes graphics workloads.

### Integration checkpoint for local admission

The synthetic journal binds the approved directive to an owner and device.
A trusted fixture supplies the authenticated identity and unique pin before
and after a bounded local measurement inside the reservation transaction.
Each GPU claim requires a fresh challenge and complete evidence for the
same adapter. Desktop graphics, compute processes, active engines, imaging
or an unknown reading block it. Display messages cannot supply that evidence.

No live adapter is connected. Before connecting one, verify the adapter
mapping and coverage on Windows, including a known idle interval and desktop
activity. Leave missing or ambiguous counts unknown, even when all listed
PIDs match. Recheck live authorization and revocation at launch. Never hold
the journal transaction open for a network round trip.

### Integration checkpoint for launch and cancellation

In the synthetic journal, a claim reserves the lane. Only this pre-launch
reservation can be recovered for launch or cancelled without proving exit.
The trusted local clearance lookup must return the exact current approval
for the requested build and stage, withholding it on revocation, a missing
dependency or any uncertainty. Both reservation and launch check clearance
and device binding around separate resource measurements.

Launch consumes the reservation under the same lock as cancellation. It
commits a new attempt token before returning it to the simulated launcher.
A failed check releases the lane and preserves the last checkpoint. Once
launch intent is committed, a crash requires reconciliation even if no
process was recorded. No automatic retry or process control is connected.

Still required before live execution are verified idle coverage, an
authenticated local source for clearance with revocation and expiry,
recipe and input verification, and reconciliation of process identity and
checkpoint provenance. The simulation alone cannot prove any of these.

### Integration checkpoint for recovery

The synthetic journal now asks a trusted fixture for a fresh local process
record by build and stage. The lookup must independently recover the job
token. A running observation pins the PID and creation time. Only a matching
exit record can release the lane. A missing observation, a reused PID, or an
exit before the first verified running observation leaves the job unknown.
There is no process control or retry. Recovery must still work after approval
is withdrawn so that an owned exit can be accounted for. New work always
requires fresh clearance.

A separate trusted fixture supplies the verified digest of an output for
the precise directive, stage, attempt and output kind. The journal checks
the saved digest again at reservation and launch, including both the dataset
and any training checkpoint. Prior journals without this evidence stay
blocked. Process records and digests remain local.

Before use on a PC the companion needs an authenticated clearance source,
verified GPU coverage, a fixed recipe with bounded paths and immutable inputs,
and durable local process and artifact records. Local lookups under the lock
must be bounded, with no network calls or large file scans. A trusted launcher
must bind ownership before work starts and retain proof of exit across
restarts. These fixtures do not implement those live guarantees.
