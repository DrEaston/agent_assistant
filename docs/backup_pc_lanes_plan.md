# Backup PC builds with Antigravity and Claude Code (Studio #504)

Give Studio one Antigravity slot and one Claude Code slot on the primary PC,
beside the two Codex slots. Start with Antigravity. Target January 9, 2027.
This plan changes no settings. Keep the DeepSeek trial and protected workflows
untouched. Preserve all merge gates, including human approval for held worker changes.

[Daily caps and overflow](build_caps_plan.md) (#503) owns **when** a job moves.
This work supplies **where** it can run. Until a PC worker is verified, keep the
Codex-only rule for PC jobs. Coordinate claims on `build-scheduler` and
`core/chat/builds.py` with #503. Build and test the workers independently.
Enable automatic overflow only through #503's approved routing and budgets.
Start now never bypasses subscription limits, permissions or resource checks.

## 1. Check the installation and subscription rules (preflight)

Distinguish the desktop app, CLI, installed worker, scheduled task and recent
check-in. Check the active worker home and installer default privately. An old
successful build or a missing heartbeat cannot establish installation history.
Repeat the task and CLI checks as the signed-in PC user before installing anything.
Repair an existing task in place if present. Keep machine details in Studio.

The providers document these uses as of December 31, 2026. Recheck before enabling.

* Google permits [headless use of the official CLI](https://antigravity.google/docs/faq/).
  Use [agy login and agy usage](https://antigravity.google/docs/cli/reference/)
  with a personal plan. Force the session override `useG1Credits: false`.
* Anthropic says [claude -p uses subscription limits when signed in with a plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).
  Follow its [authentication rules](https://code.claude.com/docs/en/legal-and-compliance).
  Use the owner's unmodified CLI for the owner's jobs only. Never collect or
  forward provider tokens, share subscriptions, or proxy raw model requests.

Stop the affected lane and record the reason if terms, the installed CLI or the
available evidence cannot support unattended subscription-only work. Never buy
credits, change account settings or fall back to a billable service.

## 2. Prepare the Antigravity worker (antigravity)

* Reuse `scripts/antigravity_build_worker.py` and its Windows installer. Resolve
  the actual worker home, reuse the existing credential helpers and install the
  official CLI if absent. Test sign-in status without a model turn. For a missing
  login send one Studio action linking [Google sign-in instructions](https://antigravity.google/docs/install/?tab=cli)
  with `agy login`. Suppress repeats until the state changes. Verify sign-in automatically.
* Remove the paid-credit escape path for this worker, including inherited opt-ins.
  Exclude API keys and alternate billing routes from probes and runs. Verify the
  effective settings. Read both five-hour and weekly windows before each claim.
  Keep the 35% Gemini reserve and 15% fallback floor. Reject missing, malformed
  or stale readings. Wait for reset and recheck. Keep sending idle status without
  claiming while blocked. On a mid-run limit release through #503 exactly once.
* Verify available models locally. Distinguish requested and actual models on each
  attempt using CLI evidence. Keep the Antigravity lane and PR attribution even
  on fallback. For required independent review exclude the lane and every actual
  builder company, including Anthropic for Claude fallback. When identity cannot
  be verified, withhold clearance. Recheck the exact head after pushes.
* Test quota boundaries, partial windows, resets, inherited billing options,
  sign-in deduplication, unknown model, fallback and reviewer exclusions.

### Sign-in reminders

The running worker reports a confirmed missing login through its authenticated
idle heartbeat. Studio sends the owner one **For you** item with the Google
instructions and `agy login`. Dismissal, restarts and uncertain checks leave
the same reminder suppressed. A successful login check clears it, even when
quota or model availability still keeps the worker idle. Only a new sign-out
can trigger another push. Installer probes, dry runs and the standalone model
check never send reminders. Test this with simulated heartbeats in
`tests/test_studio_249.py` to avoid signing out of a real account.

### Checking model evidence before enabling a PC slot

Run `python scripts/antigravity_model_check.py --one-turn` once as the signed-in
worker account after the installer checks pass, with the worker stopped. A
sandbox account has its own sign-in state. A failure there does not establish
that the worker account needs to sign in again.

The check uses the worker's sign-in, model selection, quota floors and paid
credit lock. It asks for one short response in a temporary folder with tool
calls denied. It makes no Studio claim and installs no global hooks.
Google's [headless result](https://antigravity.google/docs/cli/headless/)
can omit the model. One user turn can involve several model calls. The temporary
[invocation hooks](https://antigravity.google/docs/hooks/) request a stop before
a second call, even if the CLI repeats the first call number. The check requires
one matching pair of before and after records for call zero. They contain only
the event type, model and conversation ID. Missing hooks, extra records or a
disagreement with the CLI result leave the model unverified. The check reports
the requested and observed models separately and removes the temporary folder.

Record the outcome in Studio. Leave the slot off on missing or conflicting
evidence. A pass only verifies this CLI check. Each real build still needs
its own evidence and the independent review rules still apply.

## 3. Connect the PC slot to Studio and prove isolation (pc_claims)

Until a PC slot is verified, Studio treats Antigravity as a repository-only
runner. A worker name, reported capabilities and previously saved check-ins
cannot grant PC, GPU, connector or local repository access. The same restriction
applies when a worker polls again for a lease after a project changes its home.
A successful model check alone does not lift it. Replace this restriction only
with per-slot verification and the checks below.

* Extend the shared runner and `machine_lanes.py` snapshot. Today the snapshot
  counts Codex workers and the Antigravity capability setting is provider-wide.
  Track fresh check-ins by owner, provider, trusted machine and slot. Each new
  slot shows its own pause switch, last contact, blocker or running build in Now.
  Separate heartbeat from claim. Ignore duplicate and stale capacity. A cloud
  session cannot gain PC access by sending a worker name or capability flag.
* Under the queue reservation lock and database transaction, recheck the exact
  worker, pins, pauses, exclusions, area and file claims, authorization, limits,
  repo, connector and GPU requirements. Fail closed on mismatch. Fence renewals,
  writes and replies by worker and attempt. Stop a child on lost ownership.
  Another app can request these capabilities through the shared build queue.
* Keep the existing local slug allowlist. Validate the configured origin against
  approved personal repositories before access. Reject all other organizations
  and untrusted paths. Use worker-owned clones and per-attempt worktrees. Confine
  tools to approved inputs and the worktree, replacing blanket permission bypass.
  Keep private inputs, recordings and raw output out of prompts, logs, replies
  and GitHub. Return only a safe result for a local-only job.
* Share one exclusive GPU reservation per machine across Lab and all build slots.
  Require fresh availability, acquire before launch, recheck locally, hold until
  the child exits and release on failure. After a crash verify the device is idle
  before reuse. Unknown or busy means wait. CPU jobs can proceed.
* Test forged cloud claims, stale and simultaneous workers, forbidden repos,
  overlapping GPU requests in both orders, lost leases and privacy using fixtures.
  Prove one small PC job on Antigravity before moving on to Claude.

## 4. Add Claude Code on the same plan as GitHub (claude)

* Add a single-slot Windows pull worker using the same isolation, heartbeat,
  update and claim helpers. Use [claude auth status and claude auth login](https://code.claude.com/docs/en/cli-reference)
  with the same one-message flow. Strip `ANTHROPIC_API_KEY`, external auth,
  key helpers, gateway and cloud billing overrides. Verify subscription sign-in
  and [usage credits](https://code.claude.com/docs/en/costs) off before starting.
* The current `claude_capacity` only checks pauses. Apply the saved personal
  reserve and require room in both windows before admission. [Status line
  readings](https://code.claude.com/docs/en/statusline) can be missing until
  after a response. Never spend a turn to probe. If a supported preflight cannot
  establish headroom and no overages, keep the PC worker idle and report the gap.
* Keep GitHub's capabilities cloud-only. Both dispatch and PC claims must atomically
  reserve the same Claude slot and #503 daily allowance, including starting jobs.
  Keep local holds distinct from shared plan exhaustion. Release failed dispatches,
  reject late starts and replies, and never run one build twice.
  Test a PC versus GitHub race on the same and different jobs, last daily start,
  low reserve, missing readings, resets and independent pause switches.

## 5. Verify restart, updates and handoff (verify)

Apply these checks to each worker as it lands. Start at Windows sign-in after
restart, with a single-instance guard. Follow Codex's idle-only update from
merged main, dry-run claim probe and rollback on repeated check-in failure.
Test interrupted updates and recovery without disrupting an active build.

With Codex paused in a test queue, complete one harmless PC-only job per worker
and check the actual worker ID, model, single attempt and result or attributed PR.
Never pause production for the test. Check both live heartbeats, pause isolation,
recovery after sign-in and version after a merge. Record sanitized evidence,
deployment and recent errors in Studio. Disable just the affected PC worker if
a check fails. Leave the job queued for an eligible worker.
