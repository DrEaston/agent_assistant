# Antigravity cloud build lane

An externally claimed cloud build lane for Google Antigravity, parallel to Claude Duet (Studio #159) and built on the
record-driven scheduler and unified runner contract (Studio #216–#218, `docs/build_system_redesign_plan.md` step 9 /
#222).

Antigravity cloud sessions have `DrEaston/agent_assistant` attached through the **Antigravity for GitHub** app and
reach Dieter through its MCP connector (`https://askdieter.ai/mcp`), with no resident PC worker that Dieter can
dispatch directly. This lane is separate from the local PC `agy -p` worker plan (Studio #208,
`docs/gemini_worker_plan.md`), which stays independent.

## Fit with Dieter's mission and shared core

- **Mission (`docs/mission.md`):** advances "Any model" (a third independent provider able to build as well as review)
  and "He stays in charge" (explicit assignment only until proven; no automatic dispatch, spending, or workflow-safety
  changes).
- **Shared piece, small lane-specific part:** rather than duplicating Duet-only code paths, this plan generalizes the
  few remaining hardcoded `claude_duet` assumptions in `core/chat/` and `apps/issues/` so any externally claimed cloud
  provider onboards through its provider record in `usage_providers`, a lane constant, and a short runbook.

## Prerequisites and sequencing

- **Depends on Studio #271 (PR #632):** PR #632 establishes Antigravity's OAuth client identity as canonical role
  `gemini` and provider `google` (`Antigravity (Gemini)`) and touches `apps/issues/connector.py`,
  `apps/issues/store.py`, and `core/coordination/pr_reviews.py`. Implementation begins after PR #632 merges so both
  changes stay conflict-free and share one identity contract.
- **Operational prerequisites (outside code):**
  1. `DrEaston/agent_assistant` attached to the Antigravity project with **Antigravity for GitHub** app access (done).
  2. Dieter MCP connector (`https://askdieter.ai/mcp`) signed in from Antigravity.
  3. GitHub's **Automatically delete head branches** enabled on `DrEaston/agent_assistant` (same prerequisite as
     Claude Duet).

## Identity, provider, and PR-review boundary

- **Lane / runner key:** `antigravity` (display label `Antigravity`). Keeping the cloud lane key distinct from a future
  local PC `agy -p` runner (`gemini` / `antigravity_local`, #208) prevents local-PC and cloud capabilities from
  colliding.
- **Role and company mapping:** in `core/coordination/pr_reviews.py`, map `LANE_ROLE["antigravity"] = "gemini"` and
  `PROVIDERS["antigravity"] = "google"`. This plugs directly into Studio #271's identity contract.
- **Authenticated claim fencing:** `studio_runner_claim`, `studio_runner_renew`, `studio_runner_finish`, and
  `studio_runner_release` continue to require admin auth, and once #271 is merged, verify that an authenticated agent
  client may only act on its own provider lane (an Antigravity OAuth sign-in may claim `antigravity`, never
  `claude_duet` or `codex`, and vice versa).
- **Independent PR-review provenance:** commits pushed through the Antigravity for GitHub app carry Curtis's GitHub
  author (`DrEaston`), not a Google bot login. Every Antigravity build that opens a pull request must record exact-head
  builder provenance as `gemini` / `google` (via `pr_review_register_builder` and/or authenticated `runner_finish`), so
  `risk-high` pull requests built by Antigravity are eligible for Anthropic or OpenAI review and blocked from Google
  self-review.

## Explicit-assignment policy (initial scope)

Until the lane is proven in live use, work reaches Antigravity **only when Curtis assigns a Studio report to
Antigravity explicitly**:

- Add an additive `assignment_only` flag (default `False`) to provider records in `core/usage_monitor/records.py`, and
  seed `antigravity` with:
  - `key: "antigravity"`, `label: "Antigravity"`, `gets_work: "claims"`
  - `capabilities: ["dieter_repo", "dieter_connector"]`
  - `slots: 1`, `draws_on: []`, `assignment_only: True`, `switch: "on"`
- `Builds.provider_options()` rejects an `assignment_only` provider with `"explicit assignment only"` unless the
  build or report is explicitly assigned to that provider. As a result, `preferred_provider()`, `idle_room()`, Always
  on, chaining, and fallback handoffs never send unassigned work to Antigravity.
- Claude Code, Codex, and Claude Duet skip any report whose `builder_lane` is `antigravity`.
- An expired `antigravity` lease stays assigned to `antigravity` (retryable by Antigravity under existing attempt
  limits) and never silently falls back to Claude or Codex. Curtis can reassign the report at any time.
- Later, once the lane is proven and Google usage tracking is added, enabling automatic scheduling is a provider-record
  change (`assignment_only: False` plus its allowance link), not a scheduler rewrite.

## Codebase changes (Phase 2)

1. **Shared lane registry (`core/chat/lanes.py`, `core/usage_monitor/records.py`):**
   - Add `ANTIGRAVITY = "antigravity"` and label `"Antigravity"`.
   - Add a shared `EXTERNAL_CLOUD_LANES` set (or derive claiming cloud lanes from `UsageRecords`) so scheduler and
     timeline code stops hardcoding `== "claude_duet"`.
   - Seed the `antigravity` provider record with `assignment_only: True`.
2. **Generalize claiming cloud lanes in the scheduler (`core/chat/builds.py`):**
   - `can_run()`: evaluate capabilities from the provider record for any configured claiming cloud provider (instead of
     falling through to Codex PC workers for lanes other than `claude` and `claude_duet`).
   - `provider_options()`: enforce `assignment_only` for unassigned/automatic builds.
   - `start()`: queue builds for any claiming lane (`assigned_lane != lanes.CLAUDE`), never dispatch them to Claude
     Code, and return a clear lane-specific `say` message.
   - `handoff_all()` and `_ordinary_running()`: exclude all externally claimed cloud lanes (not only `claude_duet`) so
     Antigravity builds keep their own single-slot lease capacity while area and file claims continue to serialize
     overlapping work across every lane.
   - `latest()` and `timeline()`: report `lease_active` and real `builder` / `lane_key` / `lane_name` for any claiming
     cloud lane instead of defaulting unknown lanes to `claude_code`.
3. **Unified connector claiming (`apps/issues/connector.py`):**
   - Generalize `runner_claim()` so that, matching `duet_claim()`, if no queued build exists yet for the claiming
     provider, it scans `ready_reports()` for the highest-priority eligible report assigned to that provider, queues it
     with `start_report()`, and leases it atomically.
   - Enforce OAuth role-to-provider matching using `core/connector/identity.py` (from PR #632).
4. **PR review attribution (`core/coordination/pr_reviews.py`):**
   - Add `antigravity` to `LANE_ROLE` (`"gemini"`) and `PROVIDERS` (`"google"`).
5. **Studio lane picker (`apps/issues/templates/studio_report.html`):**
   - Add an **Antigravity** button beside **Claude or Codex** and **Claude Duet** using existing shared classes only
     (no `<style>`, `style=`, or hex colors), with lane-accurate helper copy when `report.builder_lane == 'antigravity'`.

## Tests and verification

Add `tests/test_antigravity_lane.py` covering:

1. Assigning a Studio report to `antigravity` reserves it durably; Claude, Codex, Claude Duet, `idle_room()`,
   `preferred_provider()`, and `handoff_all()` all skip it and never route unassigned work to `antigravity`.
2. `studio_runner_claim(provider="antigravity", worker_id=...)` auto-starts and atomically leases an eligible assigned
   ready report, respects prerequisites, approvals, area locks, declared file claims, and the single-slot limit, and
   prevents a second worker from double-claiming.
3. `can_run()` accepts `dieter_repo` / `dieter_connector` work for `antigravity` and rejects laptop-only requirements
   (`on_pc`, `local_repos`, `needs_gpu`).
4. `studio_runner_renew`, `studio_runner_finish`, and `studio_runner_release` enforce exact `(provider, worker_id,
   lease_token)` fencing, idempotent completion, and capability-exclusion release; an expired lease stays assigned to
   `antigravity` rather than falling back to Claude or Codex.
5. OAuth role fencing refuses a cross-provider claim (e.g. an Antigravity sign-in claiming `claude_duet` or a Duet
   sign-in claiming `antigravity`).
6. `timeline()` and `latest()` attribute the build to `Antigravity` with active lease state, and `PRReviews` maps
   `antigravity` to `(role="gemini", provider="google")` so Google reviewers cannot approve Antigravity-built
   `risk-high` PRs while Anthropic and OpenAI reviewers can.

## Non-goals and safety boundaries

- No automatic scheduling, overflow dispatch, or background polling routine in this plan.
- No changes to `.github/workflows/deploy.yml`, `undo.yml`, or `automerge.yml`.
- No paid API calls, credit/account setting changes, or higher concurrency/daily limits.
- Does not modify or fold into the local PC `agy -p` worker plan (`docs/gemini_worker_plan.md`, Studio #208).

## Phases

1. **Plan (`plan`, this document):** merge the contract (`risk-low`) while PR #632 (Studio #271) finishes review and
   deploys.
2. **Cloud-lane plumbing and Studio control (`lane-plumbing`):** after PR #632 merges, implement the shared changes and
   regression suite in one PR. Because this touches `core/chat/`, `apps/issues/connector.py`, and
   `core/coordination/pr_reviews.py`, it is `risk-high`, waits for an independent Anthropic or OpenAI review of its
   exact head commit, and merges only through `automerge`.
3. **Runbook and live trial (`runbook-trial`):** add `docs/antigravity_lane_routine.md` (and a short pointer in
   `AGENTS.md`), connect Dieter MCP in Antigravity, assign one small `risk-low` Studio report to Antigravity, and verify
   one complete claim → PR → CI → merge → finish cycle on the live site.
