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

### Integration checkpoint for simulated restart recovery

The local journal asks a trusted fixture for the launch token, PID, creation
tick and exit evidence. It checks the paired owner and device around that
lookup. A restart can recover the same attempt even before its first update.
Missing evidence, a reused PID or a different token keeps the lane reserved.
A confirmed exit still requires an outcome for that attempt before release.
Process details and tokens stay out of Studio summaries.

No live process lookup or control is connected. The live adapter must prove
ownership independently of job reports and retain exit evidence across
restarts. Checkpoint contents and recipe provenance still need verification
before real work can resume. The GPU idle check remains a separate prerequisite.

### Integration checkpoint for synthetic inputs and outputs

The fixture approval now pins SHA-256 digests for each fixed stage recipe
and the preparation input. At reservation and launch, a trusted local lookup
supplies the clean revision, stage and bytes. A second lookup verifies the
output against the build, launch attempt, process identity, fixed output kind
and outcome after exit. The journal records the digest and producer in the
same transaction as the stage change. Resuming training checks both the
prepared dataset and the latest saved checkpoint. Evaluation accepts only
the final training output. Missing evidence blocks progress.

Fixture content is limited to one MiB per item. No event supplies a path,
command or file contents. Only synthetic bytes are inspected. Before live
use, the companion still needs to verify an allowlisted checkout, confine
files to approved locations, and keep verified inputs immutable through
launch. Large artifacts require bounded verification outside the journal
lock. The approval, device, GPU and recovery requirements above still apply.

### Integration checkpoint for local output verification

The Windows companion can use verify_output with a trusted, canonical
private directory and explicit byte and time limits. The only filename is
derived locally from the build, attempt and fixed output kind. The verifier
checks a single regular file, denies writers and deletion, and streams its
digest in chunks of at most one MiB. The deadline is checked between reads.
It cannot interrupt an individual stalled operating system read.

Open the context **before** entering the journal transaction. Supply its
result as the content of an independently verified local artifact and keep
the handle open through handoff. Never reopen a path to pass to a child.
Closing the handle invalidates the result. After restart, reopen and verify
against the saved digest and producer. No file, handle or path goes to Studio.

This adapter is tested with temporary files only. Live use still requires
an approved directory and budgets, trusted exit and producer evidence,
verified checkout, authenticated clearance, an immutable handoff to the
fixed recipe and the separate GPU coverage check. No dispatcher is attached.

### Integration checkpoint for simulated input handoff

After committing launch intent, begin_launch returns the attempt and the
exact recipe and inputs checked during launch. Preparation receives the
approved source bytes. Training receives the verified dataset and, on
resume, the latest verified checkpoint. Evaluation receives the final
training output. The local consumer reads locked outputs through chunks()
inside the original verification context, outside the journal transaction.
If the handle closes during consumption, stop and reconcile the launch.
Never look up a replacement or retry an uncertain start.

The simulation uses disposable files. A real process still needs a private
handoff and trusted exit evidence. No process is started here. The live
authorization, checkout, resource checks and rollout gates still apply.

### Integration checkpoint for stopping a simulated job

Before launch, cancel the reservation. After launch, a trusted local request
names the build and exact attempt. The journal remembers the request across
restarts, even before the first process update. Stopping remains possible
after launch approval is revoked. The original owner and device must still
match. The summary reports “cancellation requested” while the lane is held.

If the stop wins the transaction, a later verified output is recorded but
cannot start another stage or resume training. If the stage finishes first,
a late stop for that attempt cannot affect the next one. A missing process
or an exit without a verified outcome still holds the lane.

The simulated target requires fresh proof of a live process with the same
launch token, PID and creation time. No process is signalled. A live adapter
must bind the authenticated request to the attempt and verify ownership on
the same process handle it uses to stop the job. Never act on a saved PID.

### Integration checkpoint for expiring local clearance

The simulation checks a trusted local clearance before measurement and
again after input verification. It must cover the same directive and stage
throughout. Reservation uses an empty token. Launch requires the exact
reservation token, including after restart. A changed or expired clearance
blocks launch and releases the reservation. Stopping remains independent.

The local validity window uses the measurement clock and lasts at most
15 seconds. A future authenticated adapter must account for time in transit,
discard cached grants on restart, and withhold clearance on revocation,
unmet dependencies or uncertainty. Never renew a grant by reading it.
No network call runs under the journal lock. Live dispatch remains disabled.

### Checking Windows GPU coverage

On the paired machine, run `python scripts/check_research_gpu.py` once per
observation in a fresh process. Compare a separately confirmed idle interval
with normal desktop activity and known compute activity. Check the Lab and
imaging run state independently. Never pause work to manufacture an idle
reading. Lack of keyboard or mouse input cannot establish GPU idleness.

The diagnostic brackets two Windows counter samples with NVIDIA readings.
It resolves the single NVIDIA PCI address to a Windows adapter identifier
after sampling because loading the CUDA driver can add a memory user.
It compares users of dedicated or shared GPU memory with NVIDIA's compute
list in both directions and counts distinct engines whose running time
increased. It also counts distinct active processes missing from NVIDIA's
compute list, including those without a visible memory allocation.
The memory totals come from different counters at different
instants and may differ. Only aggregate numbers appear in the output.

An unknown result without counts means the check could not compare the
samples. Even stable, matching counts cannot prove that Windows listed every
process or engine. This diagnostic never reports clearance, runs on a timer,
or sends observations to Studio. The companion and Lab gates are unchanged.

### Local measurements for the restricted journal

Supply `scripts.research_admission.measure` as the journal's measurement
callback to exercise admission on Windows. The journal chooses CPU or GPU
from the approved stage and samples again at launch. Both check recent
idle CPU percentage and available physical RAM in MiB against the stage
budget plus headroom. Invalid readings block the stage. CPU stages skip
the GPU and process queries entirely.

For training, the adapter also samples free VRAM and the compute process
count, and looks for the known #403 Python module invocation. Only a match
leaves the local process query. A different invocation, inaccessible command
line, or absent match cannot exclude imaging. A positive match supplies a
fixed reason for blocking. The adapter always leaves graphics and engine
coverage unknown, so even an empty compute list cannot admit training.

This is an opt-in local check with no dispatcher. The running companion
still sends only advisory readings. Live execution still requires verified
coverage, authenticated clearance, a trusted checkout, and process and
output verification as described above.

### Verifying a small local recipe tree

For a Windows simulation, pass `scripts.research_inputs.LocalInputs` as
the journal's `inspect_checkout` callback. Trusted local configuration pins
one build, an allowlisted repository slug and its fixed root, a revision,
three recipe names in stage order and the preparation input name. Names are
relative to the root with forward slashes. No event can supply a path.

Reservation and launch each inspect a fresh tree. The adapter compares the
Git index and current revision before and after reading the tracked files.
Windows holds the files against writes and deletion through the final
checks. The journal verifies the approved SHA-256 digests on the captured
bytes. The simulated launcher consumes only those bytes, even after restart.

This is for disposable, trusted Git fixtures with a real .git directory.
The conservative test limits are 256 regular files, one MiB per file,
16 MiB total and five seconds per inspection. Links, untracked or ignored
extras, line-ending conversions and incomplete checks block admission.
The deadline cannot interrupt a stalled file read. Git metadata is trusted
and the directory scan is not an atomic filesystem snapshot. Never run
from this directory or load imports from it. Production bindings, large
inputs, authenticated clearance and live process control remain separate
work. This adapter neither starts work nor changes the companion's polling.

### Paired research clearance check

The restricted simulation can now pass a `ClearanceCheck` to the existing
companion wait call. Another app can use the same check for its approved
Studio directive. The request contains a build number, a fresh random value
and a fingerprint of the exact directive, stage and reservation reference.
The raw reservation, revision, device, recipes and inputs stay local to
their respective stores. The fingerprint compares two independent records.
Only the authenticated companion connection can carry the answer.

The wait and heartbeat routes consult an optional server lookup under the
Studio reservation lock. It must read current approval, revocation,
dependencies, stage and reservation from trusted state. The paired device
must match before and after lookup. Only a match returns the random value.
Production config supplies no lookup and cannot grant clearance.

The simulation consumes the reply in one `admission()` context, passing its
lookup to the journal for both checks in a claim or launch. The 15 seconds
start before the request leaves the machine. A timeout, competing chat or
Lab instruction, changed scope, restart or expired reply requires a fresh
check. The local journal never waits on the network.

A reply is a short-lived snapshot. A revocation after the server answers
cannot be seen from that reply. Before live use, bind the server lookup to
durable Studio reservations, serialize revocation with launch commitment
and reconcile lost acknowledgements. The test supplies the reservation
reference independently after the simulated claim. No live dispatcher,
process control, polling loop or new approval storage is enabled.

### Committing a simulated launch once

Wrap the trusted decision lookup in `Reservations` with a shared, disposable
SQLite file for the server simulation. A plain lookup can check a claim only.
After a local claim the fixture supplies the reservation reference to
`bind` independently. The stored fingerprint binds the device, directive,
stage and reference. Another app can use the same wrapper around its Studio
decision source. No raw token, input, path or recipe is stored here.

A write transaction covers the current lookup, scope and final device check
and the single launch commitment. A stage revocation through `revoke` wins
even before binding, or reports that a commitment already exists and the
process may need reconciliation. An existing commitment never proves a
process started. Lost replies, expired grants, competing work and failed
local checks after commitment leave the stage blocked across restarts.
There is deliberately no automatic release or second attempt.

This fixture does not coordinate multiple cloud instances. Production still
needs authoritative shared storage, authenticated claim registration,
stage transitions and reconciliation with the local journal before any
retry. No production lookup or dispatcher is configured.

### Registering a pending claim over the paired channel

In the simulation, a trusted decision can explicitly allow registration
and leave its reservation reference empty. Pass `ClaimRegistration(journal,
spec)` as the clearance argument to the existing companion wait call after
the journal commits a claim. Another app using the same journal can register
its approved directive this way. No separate polling loop is needed.

The paired device sends a hash of the local reservation token alongside
the scope fingerprint. Studio verifies the current directive, stage, owner,
device, approval and dependencies under the reservation lock and records
the hash with the scope. The journal keeps the token. Only the same pending
claim can repeat registration after a lost reply or restart. A competing
claim, revocation or existing commitment prevents registration.

The companion checks the acknowledgement against the same pending local
claim within 15 seconds. It cannot use the acknowledgement for admission.
A separate `ClearanceCheck` with the local token must still pass the current
checks and commit once before the journal can begin a simulated launch.
If the local claim disappears after registration, leave the server record
blocked for reconciliation. Shared storage across instances, authoritative
decisions and stage transitions, reconciliation, GPU coverage and live
dispatch remain unconnected.

### Sharing a simulated sequence and reconciling exits

Another app can supply its approved directive and current stage decision
lookup to `SharedSequence` through Studio's existing research check. The
simulation uses a disposable stand-in for a Cloud Storage bucket. One
pre-existing object per owner and build holds the directive fingerprint,
revocation flag and at most three reservation references with their states.
Only the current object generation can commit a launch or change a stage.
Missing state, conflicts and uncertain writes grant no permission. Never
recreate a lost record or restore an earlier generation over a commitment.
Revocation must update the same object. An error leaves it unconfirmed.

The local journal binds the reservation reference to one launch attempt,
then saves its verified outcome in the same transaction as the local stage
change. Pass `StageReceipt(journal, spec, stage)` on the paired check-in.
Studio checks the outcome fingerprint against the committed reservation
and current authority. The same receipt can be acknowledged after restart
without another write. Only completion allows the following stage to seek
its own clearance. Failed, cancelled, checkpointed and uncertain launches
remain fenced. The journal keeps process identities, tokens and files local.

No bucket, real approval source, dispatcher or process control is connected.
Before live use, test storage and access isolation, prevent record rollback,
coordinate approval and dependency changes with the same generation, and
keep storage latency outside the ordinary build reservation lock. Recovery
for checkpoints and uncertain launches, signed-in status and result links,
and the existing GPU coverage and rollout checks are still required.

### Integration checkpoint for shared approval and dependency changes

In the simulation, a new sequence denies all work. A trusted Studio writer
reads authority_snapshot before checking an existing owner approval for the
exact directive. It records that approval once, then independently checks
and records the sequence's prerequisites. The companion cannot set either
field. An independent current decision and the paired device are still
required. Older records without both fields fail closed. Never replace
an unreadable record with an empty sequence.

Commit a dependency block or permanent revocation to this same object before
acknowledging a withdrawal. A stale launch then loses its conditional write.
On conflict or lost reply, reread and recheck the source. Never retry a
positive decision with a fresh generation alone. If commitment won first,
treat the job as potentially running until reconciled. Restoring prerequisites
cannot clear a commitment or undo revocation.

This is a storage contract only. Connecting authenticated owner decisions
and dependency edits to these writes, enforcing storage access and rollback
protection, and proving recovery remain prerequisites for live use.

### Closing a stopped attempt after revocation

After permanent withdrawal, a committed stage can still be marked cancelled
or failed in the simulation. The trusted lookup must also confirm revocation
and explicitly allow reporting that exit with `allow_revoked_exit=True`.
Another app can supply this decision for the original owner and paired
device without granting registration or launch permission. The journal
must have a verified outcome for the same directive, stage and reservation.

The conditional write keeps revocation permanent. A lost acknowledgement
can be repeated for that outcome only. Completion, checkpoints and missing
exit evidence leave the revoked commitment unresolved. No live decision
source, process signal or launch is enabled.

### Owner decisions in the paired simulation

Another app can pass its server-selected directive, Studio store and test
bucket to `StudioAuthority`. The project and linked report must belong to
the same active admin. The simulation uses one Studio question per job.
Only the signed-in owner's direct answer through this adapter can authorize
the exact sequence. Ordinary question answers, assistant messages and
project starts cannot do that. A crash between saving an answer and
recording its authority leaves the sequence blocked.

Pass `authority.sequence` to the paired check. Studio checks the owner,
question, report, project, pending approvals and prerequisite reports again
at admission. Changing the prerequisite list blocks the original approval.
After a prerequisite changes, call `sync()` to update the shared fence.
Repeat it after a lost reply. Withdrawal is permanent. A failed shared
write leaves withdrawal unconfirmed until the fence is verified.

The adapter runs in disposable tests only. No production owner route, cloud
storage or live training is configured. Before enabling it, bind the owner
actions to the protected Studio UI, coordinate all prerequisite edits with the
shared fence before acknowledging them, and protect against stale storage
and restored copies. A local database read cannot serialize cloud writers.
Recovery, Now links and GPU coverage still need verification.

### Protected simulation actions

Another app can mount `owner_router(authority, origin)` behind Studio's
signed-in session middleware for one server-selected simulation. Use a fixed
trusted HTTPS origin from configuration. Never infer it from request headers.
POST to `/apps/issues/research/{question_id}/{action}` with the exact
`X-Research-Binding` from the displayed question and browser Origin.
Use `approve` or `decline` for the pending question and `withdraw` to
revoke permission. Withdrawal fences future launches even if the question
is still open. It does not prove an existing process exited. Check
`launch_pending_exit` and reconcile that attempt separately.

Retry the identical action after an uncertain reply. A recorded answer
confirms the decision only. Admission still checks prerequisites. A retry
can synchronize a durable direct decision but cannot promote a generic
answer or undo withdrawal. A conflict requires checking Studio again.

### Owner status and decisions in Now

In a disposable Studio app with the existing Now route and session checks,
call `install_simulation(app, authority, origin)` once for the server-selected
directive. Another app can supply its linked project and report through
that same directive. No production app installs it.

The signed-in owner sees one simulation with its project, report, visible
prerequisites and CPU or GPU stage outcomes. The card reads a single
validated sequence snapshot. Reserved means the claim was registered.
A launch commitment cannot prove a process is running. Only a verified
exit receipt can show completion. No process details, files or reservation
references are included. Refreshing Now never confirms an approval or
retries a launch.

The buttons use the protected actions above. A lost response allows only
the same decision to be retried from that screen. Changed or inaccessible
prerequisites prevent approval. A pending prerequisite can still be part
of a single approval, but blocks admission until it is satisfied and
synchronized. These checks do not serialize prerequisite edits with
launch commitment across instances. Shared storage protection, recovery,
live status and result history, GPU coverage and rollout remain gated.

### Shared prerequisite changes in the simulation

Another app can call the trusted adapter's
`set_prerequisite_status(number, status, peers=other_authorities)`.
Omit peers for a single job. Use the same Studio database and bucket objects
for all jobs. Studio reserves the prerequisite before checking the complete
set of dependent decisions, including pending and revoked ones. A new job
cannot reserve a decision referencing it during the edit. Every listed job
must be approved and accessible to the same owner.

The adapter blocks admission in build order before changing the report.
A launch that committed first blocks the edit until its exit is known.
If acquisition fails, previously acquired tokens can be released with
readiness still false. The writer verifies the saved status before clearing
the tokens after a mutation.
Only a fresh authority check can then reopen admission.

An interrupted or deferred edit can leave a durable block. Never clear it
on a timer or replay the mutation automatically. Withdrawal remains available.
This assumes one current Studio database and intact shared storage.

### Ordinary prerequisite edits in the simulation

`install_simulation` connects the simulation's Studio store to the same
status writer. For several jobs sharing a store, call
`authority.bind_status_writer(*peers)` with the other trusted authorities.
An ordinary status edit uses the matching jobs, verifies membership again
under the reservation and keeps the usual Studio note and deferral behavior.
Other apps can use that store's existing `set_status` method.

Once a decision leaves pending, SQLite rejects direct status updates to its
prerequisites, including legacy writers and edits that raced approval. The
coordinated writer presents the reservation token after closing admission.
One SQLite statement checks the token, updates the report and removes the
temporary permission. A reservation left behind by a crash cannot by itself
allow another ordinary status write. The database also rejects removal or
reassignment of a protected prerequisite and changes to the approved list,
including duplicate merges that would rewrite it. A caller handling a
rejected SQL statement must roll back its transaction.

These guards are installed only in the disposable simulation database.
They assume trusted server code and do not protect against a restored
database or bucket. Revoked decisions remain protected until safe retirement
is implemented. Interrupted edits, retired jobs, other approval and owner
changes, recovery, results and GPU coverage still need work before rollout.
