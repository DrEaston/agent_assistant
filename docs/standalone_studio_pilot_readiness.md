# Standalone Studio pilot readiness package (Studio #311)

This package is evidence for a future go/no-go review. It does **not** authorize or perform a pilot. No user is
invited, no environment is provisioned, no credential is accepted, and no paid or external operation is enabled.

## Current boundary

The repository proves the local boundary in four layers:

| Layer | Evidence | What it proves | What it does not prove |
|---|---|---|---|
| Composition | `apps/studio_demo/app.py`, `tests/test_studio_311_demo.py` | Only the local Studio route allowlist is mounted; household and operational routes are absent. | Internet-facing authentication, rate limiting, or production hardening. |
| Workspace policy | `apps/studio_demo/policy.py`, `tests/test_studio_311_workspace_kernel.py` | Actor/workspace roles, limits, emergency stop, revocation, export/removal, and append-only audit rules fail closed. | Multi-process or hostile-host isolation. |
| Repository runner | `apps/studio_demo/local_runner.py`, `tests/test_studio_311_byo_repo_runner.py` | A signed, one-time local job is constrained to one canonical disposable checkout and returns a reviewable diff. | Arbitrary agent execution, remote runners, GitHub access, or host sandboxing. |
| Provider and budget | `apps/studio_demo/provider.py`, `tests/test_studio_311_provider_adapters.py` | Deterministic fake-provider usage is workspace-scoped and atomically budgeted. | Real-provider terms, secret storage, billing, or model behavior. |

The optional local pilot profile now has a single-owner password boundary, short signed sessions, failed-login
throttling, emergency-stop enforcement, and a separately authenticated, concealed operator health route. Verifiers
and operator tokens are supplied at composition time; plaintext credentials are not stored in the repository or
database. This is local security evidence, not permission to expose the service or invite a user.
The current build is ready for security review, not for an external user.

## Threat model and required controls

| Threat | Required control before access | Required evidence |
|---|---|---|
| Household or production data becomes reachable | A separate service identity, database, backup target, domain, logs, secret namespace, and route allowlist; no Dieter production network path | Route inventory plus probes for household URLs, database identifiers, backups, and service credentials all return absent/denied |
| One workspace reads or acts on another | Mandatory actor/workspace predicates below every web, connector, queue, worker, callback, export, and audit path | Two-workspace negative matrix using foreign and guessed IDs, with no side effect or audit-content leak |
| A runner escapes its repository | Disposable worktree, OS/process sandbox, canonical root, protected paths, command allowlist, default-deny egress, short lease, signed callback, and revocation | Traversal, symlink, sibling-repository, protected-file, forged/replayed callback, egress, lease, and revoke probes |
| Credentials leak through storage or output | Opaque secret references backed by an isolated secret store; token-pattern redaction; never include secrets in prompts, fixtures, database exports, logs, diffs, or backups | Fixture/export/log/diff scan plus rotation and revocation exercise |
| An agent spends, merges, or deploys without approval | Zero default budget; hard workspace ceilings; separate owner grants for provider spend, draft PR, merge, deploy, and egress; emergency stop | Race tests and denial audit events for every gate; provider billing remains disabled for the first pilot |
| Compromise persists or cannot be investigated | Append-only scoped audit, retention policy, backup/restore drill, incident owner, emergency stop, runner/token revocation, export and removal | Timed tabletop showing stop, preserve evidence, revoke, restore, export, and remove |

## Independent review packet

Before provisioning, a reviewer who did not build the boundary receives:

1. This package and `docs/standalone_studio_plan.md`.
2. The exact commit and a machine-readable list of mounted routes, outbound destinations, service identities, secret
   references, database/backup locations, runner capabilities, and policy defaults.
3. Focused test output for all `test_studio_311_*` modules and the full repository CI result.
4. A negative-test transcript for every threat above, including denial and proof of no side effect.
5. The proposed hosting/data-flow diagram, provider and GitHub terms check, retention schedule, incident contacts,
   support expectation, estimated ceiling, and teardown procedure.

The reviewer records each finding as blocking, accepted with an owner and deadline, or verified. The builder cannot
waive a blocking isolation, credential, spending, merge, deploy, or audit finding.

Generate the machine-readable inventory from the exact checkout being reviewed:

```powershell
python -m apps.studio_demo.review_evidence --output studio-review-evidence.json
python -m unittest discover -s tests -p "test_studio_311_*.py"
```

The generated JSON is a transient review artifact, not a repository file. A review request must attach it together
with the focused test output and CI link, and must name the same 40-character commit. Any later code change requires
a new inventory, test run, and independent review of the new commit.

## Provisioning gate

Provisioning may start only after Curtis separately chooses the hosting boundary and maximum spend. The environment
must be new and isolated; reusing Dieter's database, backup, service account, domain session, secrets, OAuth client,
GitHub installation, provider account, deploy workflow, or production logging sink is a stop condition.

Before an invitation, record evidence for all of these:

- [ ] Independent review has no unresolved blocking finding.
- [ ] Environment inventory contains only pilot-owned resources and a tested teardown owner.
- [ ] Authentication, workspace membership, session expiry, rate limits, and owner recovery are exercised.
- [ ] Default policy is one workspace, one disposable repository, one revoked-and-reissued runner, zero provider
      spend, no merge, no deploy, and default-deny egress.
- [ ] Emergency stop blocks admission, claim renewal, callbacks, external actions, and new sessions.
- [ ] Backup/restore, audit export, workspace export/removal, runner revocation, and token revocation are rehearsed.
- [ ] Logs, exports, backups, diffs, fixtures, and error responses pass the credential and household-data scan.
- [ ] The pilot owner, incident owner, retention window, support window, cost ceiling, and stop criteria are named.

Any unchecked item is a no-go. A note, agent message, runner claim, or completed checklist is evidence, never approval.

## Pilot script (after a separate invitation approval)

Use exactly one newly created workspace and one disposable repository containing no personal or production data.

1. The owner signs in, registers only that repository, and registers a dedicated runner.
2. The owner submits a harmless one-line documentation edit with fake-provider mode and zero external spend.
3. The runner claims only that job, returns a diff, and loses access after revocation.
4. A reviewer checks the diff and audit trail. Merge and deploy remain disabled.
5. Negative probes attempt foreign IDs, sibling paths, replay, egress, spend, merge, deploy, household routes, and
   production identifiers. Every attempt must fail without a side effect.
6. The owner exports then removes the workspace; the operator verifies retention behavior and revokes every identity.

Stop immediately on unexpected visibility, an unredacted credential, an unexplained external request, a policy race,
an incomplete audit event, a budget admission, or inability to revoke. Preserve evidence, activate emergency stop,
revoke runner and integration identities, and do not resume until an independent reviewer verifies the fix.

## Go/no-go record

The eventual record must name the reviewed commit, reviewer, environment inventory, test evidence, open findings,
chosen retention/support/incident owners, approved cost ceiling, and Curtis's separate approvals for provisioning and
invitation. Passing this package does not approve public signup, additional users, real providers, paid operations,
merge, deploy, or production launch; each remains a later explicit gate.

