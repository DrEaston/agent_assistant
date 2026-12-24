# Standalone Studio readiness and phased MVP (Studio #311)

This is a plan only. It does not launch another service, change production UI, invite anyone, accept provider
credentials, spend money, or give another person access to Dieter's data or deployment pipeline. The report asks for
a product that `docs/mission.md` explicitly places in "not now", so implementation starts only after Curtis reviews
this boundary and approves the first code phase. External access, hosting spend, real credentials, and a pilot each
remain separate later gates.

## Recommendation

Keep the orchestration engine in this monorepo and add a **Studio deployment profile** with a thin, separately
launchable entrypoint. First run it locally with a fresh SQLite database and synthetic fixtures. Extract focused
modules from the current app only when the profile needs them; do not copy Studio into a second codebase or rewrite
the scheduler.

This is the smallest reversible seam. `apps/issues/` already owns Studio's routes, store, connector tools, and
templates; `core/chat/` owns queueing, claims, runner lifecycle, and merge gates; and the local workers already resolve
repository configuration outside the web process. A profile can compose those pieces without importing the household
route tree in `api.py`. A reusable package extraction now would force broad changes before the boundary is proved.

Another app could reuse the same engine by supplying a workspace repository adapter, runner/provider policy, and
app-owned routes to the shared Studio service; it would not import Dieter's household apps.

## Repo-grounded readiness assessment

### Reusable now

| Capability | Current authority | What carries forward |
|---|---|---|
| Studio reports, questions, status, priorities, approvals, pictures, and health records | `apps/issues/store.py`, `apps/issues/routes.py`, `apps/issues/connector.py` | App-owned route/store/tool boundaries are already visible. Keep the workflow vocabulary and UI, but put every row behind a workspace context. |
| Queue admission, build records, runner claim/renew/finish, progress, and PR evidence | `core/chat/builds.py` | Reuse the state machine and exact-head/merge evidence. Split it along the already planned #221 seams rather than introduce a competing queue. |
| Collision protection | `core/chat/claims.py` plus build claim records | Reuse lease and conflict behavior, scoped by workspace and canonical repository. |
| Multi-runner policy | `docs/build_system_redesign_plan.md` (#215-#222) | Build on recorded runner/provider capabilities and the unified claim path from #218. Do not add a Studio-only scheduler. |
| Repository routing | `apps/pipeline.py`, worker repository resolution in `scripts/codex_build_worker.py` and `scripts/antigravity_build_worker.py` | Replace area/environment-variable routing at the boundary with an explicit workspace repository record and a checked-out path supplied by an authorized runner. |
| Review and merge safety | Studio approval records, `apps/issues/merges.py`, and the PR risk/exact-head checks used by `core/chat/builds.py` | Preserve explicit approval, risk labels, independent review, and observed GitHub state. Default standalone work to no merge and no deploy. |
| Existing UI | `apps/issues/templates/studio_now.html`, `studio_report.html`, `studio_questions.html`, and related templates | Reuse the real Now lanes, blocked reasons, questions, history, and review flow. Phase 1 changes only shell/onboarding needed for the isolated profile. |
| User context and connector auth | request user context in `api.py`; `core/connector/authorization.py` and `core/connector/oauth.py` | Reuse authentication mechanics, but workspace membership must be an additional mandatory predicate. User identity alone is not a tenant boundary. |
| Synthetic multi-user regression pattern | `tests/test_studio_142_multi_user_readiness.py`, #170 pilot tests, and build/claim tests | Extend the existing two-user negative-test style to two workspaces, repositories, runners, claims, credentials, logs, and budgets. |

### Couplings that block an isolated launch today

1. **Composition:** production starts from the broad `api.py`, which includes household routes, shared navigation,
   session middleware, connector toolsets, and production-specific startup behavior. There is no Studio-only app
   factory or allowlist proving household routes were never mounted.
2. **Persistence:** Studio's app-owned tables coexist with legacy report, chat-build, account, notification, and
   project tables in the single database managed through `database.py`. Several relationships are report/user based,
   not workspace based. A separate database file helps operational isolation but does not fix missing ownership
   predicates.
3. **Authorization:** Studio web routes require Dieter's administrator in places, and connector calls inherit the
   signed-in user. There is no workspace membership/role model covering every report, question, build, worker, claim,
   repository, approval, audit event, and credential reference.
4. **Repository trust:** current external-repo routing is operator configuration. It is not onboarding for an
   untrusted developer, and a local worker's filesystem access is broader than a workspace capability.
5. **Runner trust:** workers authenticate to Dieter and execute locally, but standalone Studio needs registration,
   capability attestation, workspace binding, lease expiry, revocation, and a sandbox policy. A worker must never
   receive another workspace's job or secrets.
6. **Provider and secret handling:** current model/provider configuration is process-level. There is no per-workspace
   secret reference, consented provider mode, redacted display, rotation/revocation record, or proof that credentials
   stay out of prompts, logs, fixtures, exports, and the database backup.
7. **Spend and autonomy:** existing allowance and scheduling work controls Dieter's lanes. It is not yet a tenant
   budget. Standalone admission needs per-workspace hard limits for concurrency, daily jobs, model/tool cost, merges,
   deploys, and network access, with fail-closed defaults and an emergency stop.
8. **Side effects:** notifications, GitHub operations, preview/deploy workflows, Cloud Run persistence, and backup are
   composed for Dieter. The isolated profile must use explicit adapters; demo mode uses recording/no-op adapters and
   cannot address production services.
9. **Observability and lifecycle:** logs and audit history are not yet specified as workspace-scoped exports with
   redaction and retention/removal. Queue history alone is not sufficient proof of who authorized a side effect.

## Proposed boundary

The standalone entrypoint should call a small app factory with explicit dependencies, conceptually:

```text
studio_app(profile, identity, workspace_store, queue, repo_adapter,
           runner_registry, provider_adapter, side_effect_policy,
           notifier, audit_sink)
```

The factory mounts only Studio health, onboarding, Now, report/review, and narrowly selected connector endpoints.
Household apps, Assistant projects/memory, Kitchen, Trainer, production notifications, and Dieter's deploy adapter are
absent by construction. Tests inspect the mounted route list and dependency graph, not merely hidden navigation.

Every operation begins with `(actor_id, workspace_id)` and resolves resources through that context. Raw report, job,
claim, worker, repository, secret, or audit IDs are never sufficient authority. Storage methods own these predicates
so web routes, connector tools, background jobs, and workers cannot diverge.

The first implementation may keep SQLite because each local instance is isolated and single-process. Schema changes
are additive. A managed database is not needed for the local MVP; multi-instance hosting is a later architecture and
spend decision.

## Safety defaults

- A new workspace starts with synthetic demo data, no repository, no provider secret, zero external spend, one local
  job, no merge, no deploy, and no outbound network except an explicitly enabled integration.
- Repository authorization is least privilege: one canonical repository identity, an allowlisted checkout root, a
  disposable worktree per job, protected-path rules, and no access to sibling repositories or host credentials.
- GitHub uses a scoped app/token installation chosen by the workspace owner. Demo mode uses a fake adapter. Tokens are
  stored only through an encrypted/OS-backed secret interface; records hold opaque references and last-used/revoked
  metadata, never plaintext.
- Provider support is an adapter capability (`local`, direct API, or an explicitly supported runner integration).
  Never request consumer web-login credentials or imply that a personal subscription permits automation or resale.
- Runner registration produces a revocable workspace-bound identity. Claims have short leases and repository/job
  scope. Revocation blocks renewals immediately; emergency stop cancels admission and prevents merge/deploy/spend.
- Merge, deploy, network expansion, and spend are separate explicit grants with ceilings. A model message, Studio note,
  or runner claim is never approval.
- Logs redact token-like values and user content by default. Audit events record actor, workspace, action, resource,
  policy decision, timestamps, and immutable evidence references. Exports and removal are workspace scoped and tested.
- Egress and process isolation are enforced by the runner, not promised by prompts. The pilot requires a disposable
  repository and sandbox; local demo mode clearly labels when host-level containment is not present.

## Phases and acceptance gates

### Phase 0 — readiness plan (`readiness_plan`)

This document is the deliverable. It inventories the actual seams, recommends a profile rather than a fork, names the
gaps and safety invariants, and sequences tests and implementation. Approval of this plan permits only phase 1.

### Phase 1 — isolated local Studio demo (`local_demo`)

Implementation command (local only):

```powershell
python -m apps.studio_demo --seed --database .local/studio-demo.db
```

Open `http://127.0.0.1:8765`. The `--seed` flag replaces only the demo tables in that file with public synthetic
fixtures. The entrypoint binds to loopback by default and composes no household, connector, GitHub, provider,
notification, merge, deploy, spend, or production-storage adapter. Omit `--seed` to see the clean onboarding state.

- Add the Studio-only app factory and local entrypoint with a fresh database path and synthetic seed command.
- Add a standalone shell/onboarding screen that creates a local demo workspace; reuse Now lanes, report detail,
  questions, blocked reasons, approvals, and history.
- Introduce workspace context and ownership fields for the minimum demo records. Do not connect GitHub, a real runner,
  a provider, notifications, preview, merge, deploy, or production storage.
- Add recording/no-op adapters for repository, provider, notifications, merge, deploy, and spend.
- Tests: route allowlist proves household endpoints are absent; a second synthetic workspace cannot enumerate or fetch
  the first workspace's reports, jobs, claims, questions, approvals, history, metrics, or audit events; demo startup
  works without secrets or network access.

Acceptance: one documented local command opens a clean Studio-only site containing useful synthetic queue/lane/review
data, and the negative route/data tests pass. Any visible design beyond the minimal standalone shell is a new Curtis
decision.

### Phase 2 — workspace and policy kernel (`workspace_kernel`)

Implementation status: complete in the isolated profile. Actor/workspace context is mandatory below routes; roles,
hard job/cost/egress limits, emergency stop, revocable workspace runners and claims, scoped export/removal, and
append-only audit events are enforced by the store. External repository/provider integration remains absent.

- Put mandatory workspace predicates in shared storage/service methods for every Studio resource and background path.
- Add roles (owner/reviewer/runner), append-only audit events, export/removal workflow, emergency stop, and hard limits
  for concurrency, daily jobs, cost, merge, deploy, and egress.
- Surface queued/blocked reasons, approvals, history, allowance/cost, autonomy level, and audit evidence using the
  existing UI patterns and #310 notification rules. Notifications remain local/recorded until separately enabled.
- Tests: a cross-product negative suite submits foreign IDs through web, connector, job, worker, claim, approval,
  secret, export, and audit paths; restart/race tests prove leases, revocation, limits, and emergency stop fail closed.

Acceptance: all isolation and policy checks live below the route layer, and no background or connector path can act
without an active workspace context.

### Phase 3 — BYO repository and authorized runner (`byo_repo_runner`)

Implementation status: complete for the approved local-only boundary. Workspaces can register one canonical
disposable Git checkout, queue a signed one-time text-edit job, and let only their active local runner create a
detached per-job worktree and return a reviewable diff. Traversal, symlink escape, sibling repositories, protected
paths, egress, forged/replayed payloads, cross-workspace claims, and revoked runners fail closed. GitHub, providers,
arbitrary commands, merge, deploy, spend, and external credentials remain disabled.

- Add workspace-owned repository records and a provider-neutral runner registry using the #218 claim lifecycle.
- Start with a local runner and disposable repository. Enforce canonical paths, per-job worktrees, command/tool
  allowlists, sandbox and egress policy, protected branches/files, signed job payloads, revocation, and cleanup.
- Add a scoped GitHub adapter only after the local fake/disposable path passes. It may create a branch and draft pull
  request; merge and deploy remain disabled.
- Tests: path traversal, symlink escape, sibling-repository access, stale/replayed claims, wrong-workspace runner,
  revoked runner, forged callback, protected-path edit, unexpected egress, and credential/log leakage all fail.

Acceptance: an isolated workspace can queue a harmless edit in its disposable repository, an authorized runner can
claim only that job, and the owner can review the resulting diff and audit trail without any Dieter repository or
credential being reachable.

### Phase 4 — provider adapters and measured autonomy (`provider_adapters`)

- Add one supported provider path at a time behind capability/configuration records. Local or owner-supplied direct API
  access is preferred for the first test; terms are rechecked before enabling it.
- Add per-workspace usage accounting, hard budget/concurrency admission, allowance display, redacted logs, and explicit
  approval transitions for draft PR, merge, deploy, and spend.
- Tests use fake providers and deterministic accounting first. A real-provider smoke test needs Curtis's approval,
  owner-supplied credentials, a maximum spend, and a disposable repository.

Acceptance: synthetic tests prove cost ceilings and approval gates cannot be bypassed; actual provider use remains off
until its separate credential/spend decision.

### Phase 5 — invite-only isolated pilot (`gated_pilot`)

Current status: the local boundary has reproducible exact-commit review evidence. Provisioning and invitation remain
blocked until an independent reviewer verifies that exact commit with no unresolved blocking finding, followed by
Curtis's separate approvals for provisioning and invitation.

Readiness status: the approved non-operational security package is complete in
`docs/standalone_studio_pilot_readiness.md`. It inventories current evidence, the threat model, independent-review
inputs, provisioning and invitation gates, the disposable pilot script, stop conditions, and the go/no-go record.
It does not provision hosting, invite anyone, add credentials, enable spending, or complete this phase.

Hosting-design status: `docs/standalone_studio_hosting_design.md` proposes a separately approved, single-VM pilot
boundary with a seven-day window, $10 operating target, and $25 calendar-month ceiling. It excludes provisioning and
invitation, and treats an unenforceable resource or cost path as a no-go rather than relying on a billing alert.

Provisioning-package status: `docs/standalone_studio_provisioning_package.md` fixes the no-apply resource/SKU
allowlist, identity and permission matrix, network and data flow, deterministic plan review, internal verification,
and zero-inventory teardown proof. It contains no executable provisioning and changes no cloud setting. A human apply
and an invitation remain separate gates.

Pilot-authentication status: the optional local profile now requires the configured pilot owner for application
routes, issues short-lived signed cookies, throttles failed logins, blocks new and existing sessions during emergency
stop, and keeps operator authentication separate from owner sessions. No hosting or invitation is enabled.

- Before access, independently review the isolation threat model and negative-test evidence; recheck provider and GitHub
  terms; choose hosting, retention, support, and incident-response ownership.
- Provision a new environment with its own database, secret boundary, service identity, domain/access policy, logs,
  backups, emergency stop, and no route or credential to Dieter production.
- Invite one new user/workspace only. Use their scoped repo/runner and a disposable harmless change. Require human review
  and explicit approval; keep deploy and paid operations disabled unless separately approved.
- Verify export and removal, runner/token revocation, audit completeness, cost ceiling, isolation probes, and zero
  household visibility before considering another user.

Acceptance: the pilot user can complete the harmless change and can see only their workspace; negative probes and
audit evidence show no Dieter data, credentials, subscriptions, repositories, or production pipeline were exposed.
External invitation, hosting spend, or a production launch each still needs Curtis's explicit approval.

## Test and delivery strategy

Each phase is one or more small pull requests with app-owned files and narrow claims. Phase 1 should begin with the app
factory, route allowlist, synthetic fixtures, and isolation tests before adapting the UI. Shared `core/` extraction
happens only when two entrypoints use the seam, and then runs the full local suite. Template/CSS changes also run
`tests/test_design_rules.py`. No phase weakens Dieter's existing build, risk-review, or deployment checks.

Security acceptance is evidence based: enumerate protected resources, exercise the same unauthorized operation through
web, connector, queued job, and runner callback paths, and assert both denial and absence of side effects/audit leaks.
Race tests cover claim/renew/revoke and budget admission. Fixture scans ensure no real repository URL, account data,
secret, or household content enters the public repository.

## Effort, dependencies, and sequencing

| Phase | Rough effort | Important dependency |
|---|---:|---|
| 0. Readiness plan | 1 small docs PR | Curtis reviews the mission boundary and phase 1 scope. |
| 1. Local demo | 3-5 small PRs, roughly 1-2 weeks | Avoid shared-file collisions; use current Studio UI and synthetic data only. |
| 2. Workspace kernel | 4-7 PRs, roughly 2-4 weeks | Coordinate with #221's `core/chat/builds.py` split and preserve #218's one runner lifecycle. |
| 3. BYO repo/runner | 4-6 PRs, roughly 2-4 weeks | A defensible local sandbox and disposable repo; GitHub integration is gated. |
| 4. Provider/autonomy | 3-5 PRs, roughly 2-3 weeks | Provider terms, secret storage choice, usage accounting, and approved spend ceiling. |
| 5. Pilot | 2-4 weeks after technical gates | New isolated infrastructure, security review, support/retention decisions, explicit invite and spend approval. |

These are engineering estimates, not a launch promise. Work stays behind Kitchen #292/#309 and Trainer #300/#251,
respects file claims and capacity gates, and pauses when overlapping build-system work owns the same files.

## Decisions and stop gates

The only decision needed now is whether phase 1 may implement the isolated local synthetic demo under the boundaries
above. That approval does **not** approve a real repository, runner/provider credential, hosting, invitation, spend,
visible production change, or mission-wide public launch. Each appears as its own later Studio question with evidence
from the preceding phase.

