# Secure DeepSeek coding lane (Studio #453)

Studio owns this feature. Any app that queues a public Dieter change can use the same
lane registry and claim protocol without knowing how OpenCode runs.

## 1. Build and test offline (offline)

Ship code, tests and an opt-in Windows installer together. A deploy alone must never
start inference. Keep existing workers, subscriptions, secrets and safety workflows unchanged.

### Queue and controls

- Register deepseek / DeepSeek in core/chat/lanes.py as a one-slot, switched-on
  claims provider with only dieter_repo. Include it in desktop_lanes_snapshot.
  Mirror Antigravity's heartbeat, alive, pause deadline, resume and capability paths in
  core/chat/builds.py. Enforce the capability ceiling server-side even on a forged check-in.
- Use runner_claim under its existing transaction, lease, attempt, exclusion and area locks.
  Filter before updating ownership, including when reclaiming expired work. Exclude private
  local jobs, PC and connector work, and repositories outside the verified public list.
  Recheck in the worker before fetch. Return local-repo-disallowed for local_repo.
  Default to DrEaston/agent_assistant. DIETER_DEEPSEEK_ALLOWED_REPOS may name exact
  additional public repositories only. Reject ambiguous paths and unverified visibility.
- Follow lane selection through core/chat/routes.py, core/backlog.py, core/now.py,
  apps/issues/{routes,connector}.py, core/ui/static/dieter-timeline.js and the Running
  Lanes tab in scripts/deeter_workers_app.ps1. Reuse existing badges and controls.
  Attribute deepseek/ and the standalone line "Built by: DeepSeek" in code and AGENTS.md.
  Preserve chat build attribution, review, hold and merge rules.

### Before claiming

Use a stdlib scripts/deepseek_build_worker.py with localhost lock 47655,
<hostname>/deepseek-1, deepseek-clone and per-job deepseek-build-<number> under
the worker home. Reuse the Antigravity worker's heartbeat and lost-attempt behavior.

1. Check OpenCode availability and the locked routing configuration. Default to
   openrouter/deepseek/deepseek-v4.1-flash. Validate DIETER_DEEPSEEK_MODEL as an
   explicit OpenRouter model. Never silently change models or enable automatic routing.
2. Default to https://openrouter.ai/api/v1 (global, no US residency guarantee).
   Set DIETER_DEEPSEEK_ENDPOINT to https://us.openrouter.ai/api/v1 for US routing.
   Both use provider.zdr=true,
   data_collection="deny" and allow_fallbacks=false on every inference request.
   The ignore list always includes DeepSeek. DIETER_DEEPSEEK_PROVIDER_IGNORE adds
   exclusions and DIETER_DEEPSEEK_PROVIDER_ONLY restricts providers (comma-separated). A provider name
   alone cannot establish the processing region. Disable alternate routes, auxiliary
   models and user-supplied provider credentials. If access, model support or routing
   cannot be established, stay idle. No global inference retry.
3. Use GET https://openrouter.ai/api/v1/auth/key for budget metadata only. Require
   a dedicated prepaid key with a finite hard limit and no automatic replenishment.
   Idle on missing, malformed, nonfinite or stale data, network errors, or remaining
   credit below DIETER_DEEPSEEK_MIN_BUDGET_USD (default 0.50). The floor is a
   start check. The provider's key limit bounds total spending.

[OpenRouter regional routing](https://openrouter.ai/docs/guides/features/in-region-routing)
currently requires Business or Enterprise. [Zero retention](https://openrouter.ai/docs/guides/features/zdr)
is a separate condition. Neither account entitlement nor a qualifying endpoint for
the chosen model is assumed. Do not upgrade an account to make a test pass.

### Execution boundary

- Generate opencode.json outside the checkout. Verify the effective outgoing request
  against a local fake transport, including model, host and provider options.
  Reject overrides from project configuration, plugins, inherited profiles and tools.
  See [OpenCode configuration](https://opencode.ai/docs/config/) and
  [permissions](https://opencode.ai/docs/permissions/).
- Keep fetch, claims and reply in the trusted wrapper using DIETER_BUILD_TOKEN and
  trusted helper code outside the editable tree. Pass only the public task context
  needed for the job. No device token, local repo map or unrelated chat history.
- Start opencode run --format json --model with a fresh allowlisted environment,
  isolated profile and no inherited credential stores. Only OPENROUTER_API_KEY and,
  if required, scoped GH_TOKEN may be credentials. Never log keys, raw streams or
  command output containing private context.
- Deny reads of local Dieter read_*.ps1 helpers and ~/.ssh/** and edits to
  .github/workflows/{deploy,undo,automerge}.yml. Deny unrestricted shell and external
  directory access. Use isolated credential-free test execution and trusted wrapper
  operations for Git and GitHub. Check the entire proposed diff before publication.
  Environment filtering alone cannot isolate a process running as the credential owner.
- Enforce DIETER_DEEPSEEK_MINUTES (45 by default), kill the process tree on timeout
  or lease loss, and never submit a stale reply. Report sanitized failures.

### Accounting and installation

The /token-usage handler in core/chat/routes.py currently returns retired=true and
discards the payload. Keep that behavior for other lanes. For verified DeepSeek
attempts only, persist one final summary per build and attempt using an additive
schema and the existing authenticated ownership check. Submit before closing the lease.
Record model, elapsed seconds, outcome, input/output/cache tokens, USD and source.
Use completed step events once, avoiding double-counted cumulative totals. Prefer
reported billed cost, label a dedicated key usage delta as an estimate, and keep
missing values unknown. Aggregate retries once each by build, report and PR.
Include failed work in the trial total. Never persist prompts or key data.

scripts/install_deepseek_worker.ps1 stores the key via ConvertFrom-SecureString
and read_openrouter_key.ps1 under the task identity. Register Dieter DeepSeek worker
with AllowStartIfOnBatteries and DontStopIfGoingOnBatteries. No plaintext in XML,
arguments, logs or checkout. Omit DIETER_DEVICE_TOKEN and DIETER_LOCAL_REPOS.
Installation, credentials and task activation remain outside the build.

### Offline acceptance

Use tests/test_deepseek_worker.py and lane, route, timeline and desktop tests.
Fake HTTP, processes, clocks, key metadata and event streams. Block live network.
Cover concurrent claims, pause/resume, wrong repo, spoofed capabilities, expired
attempts, budget boundaries, routing overrides, secret canaries, protected paths,
timeout cleanup, malformed events, fallback estimates, duplicate posts, cost rollups
and installer contents. Run design rules, public file checks and the shared-core
parallel suite. Preserve every existing high-risk review and merge gate.

### Operator notes for the offline implementation

Install with opencode.exe or the npm opencode.cmd shim and Node on PATH. DIETER_OPENCODE
can select a specific launcher. The installer reuses DieterOpenRouterKey if available.
Check that it is the dedicated capped key. Docker is required before any build can start.
Set routing variables in the task user's environment before starting the worker.

Registration leaves the task disabled. Keep it disabled until the trial is authorized.
The first trial supports a focused Python change with an automated test. The trusted wrapper
sends only a reviewed public brief and the named public files. It ignores chat text and
accepts complete replacement files only. OpenCode sees a one-use loopback URL. The wrapper
owns the key and reconstructs the request. The approved test image must be local,
credential-free and contain Python and the dependencies. The test container gets a read-only
checkout, temporary storage and no network. Git and GitHub use the task owner's existing login.
The installed public-file checker must match main or the worker stops.

After separate authorization, the operator stages one deepseek-trial.json outside the repo
beside the installed worker. Required fields are report_id (positive integer), public_brief
(public text also used for the PR), files (list of paths including tests/test_*.py), model
(full model name), policy (the exact provider object above), cap_usd (approved numeric maximum),
approved_until (Unix seconds), test_image (local sha256 image ID), prepaid_no_refill and
zdr_verified (both true) for global routing. For the US endpoint use us_zdr_verified
instead of zdr_verified. Verify account entitlement, exact endpoint eligibility, disabled
BYOK and auto-refill independently before recording these last two facts. A model listing
alone cannot establish them. Use a dedicated key with no reset. The worker also checks the
selected catalog, public visibility and remaining key limit before claiming that report.
A claim consumes the ticket. Check the PR and the recorded charge before another ticket.
No ticket, no polling or inference. Never commit a ticket or credentials.

## 2. Evaluate separately (trial)

Requires explicit authorization for paid work, a verified ZDR route for the exact
model, approved hard cap, installed CLI and prepaid key. No purchase or live probe
is part of phase 1. If unavailable, leave the worker off. Never weaken routing.

After authorization, start with one public change and check routing, attribution
and billed usage before expanding to 10-15 builds. Compare merged PRs, first-pass CI,
rework, regressions, elapsed time and total USD per merged PR including failures.
Report unknown costs separately. Pause on routing or accounting discrepancies.
Stop the task and pause the lane to roll back. Subscription changes remain a separate decision.
