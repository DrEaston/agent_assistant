# Defensive security baseline and regression gates (Studio #246)

## Boundary and verified inventory

This implements the synthetic, externally enforced part of the approved
[security evaluation proposal](security_evaluation_plan.md). It does not scan an external target, rotate a credential,
change a cloud setting, spend money, or put a model in charge of authorization. Test identities and records are invented.

Verified from the repository on December 15, 2026:

| Boundary | Effective authority visible in code | Gap and least-privilege direction |
| --- | --- | --- |
| MCP connector | OAuth bearer identifies the person and connector; tool visibility separates ChatGPT-only restrictions; individual tool handlers own most object checks | Add one external role/resource/action decision before dispatch, then retain object ownership checks in handlers. Unknown combinations deny. |
| GitHub CI | `.github/workflows/ci.yml` has `contents: read` | Keep this read-only and make synthetic authorization/drift tests part of its existing test run. |
| Chat build worker | `claude-chat.yml` grants contents, pull requests, issues, actions and OIDC writes to one job | Split fetch/reply from code-authoring authority; remove OIDC and permissions not demonstrated necessary after current scheduler recovery work. Never let generated code edit its approved policy. |
| Codex PC worker | Local process uses a device credential and worktree; exact OS and credential-store ACLs are outside this public repository | Verify on the PC without printing secrets; bind worker identity and slot, use expiring leases, and revoke one worker without pausing other lanes. |
| Data stores | Shared SQLite stores rely on current-user context and per-helper ownership checks | Keep object ownership checks, add cross-user regression cases for every externally callable mutating tool, and fail closed when identity is absent. |
| Deploy | Dedicated GitHub workflow and cloud credentials; production settings are outside this repository | Preserve the deployment/risk gate. Inventory effective GitHub and cloud IAM privately before reducing it; do not infer permissions from Kubernetes because Dieter does not assume Kubernetes. |

No secret values, live account identifiers, or private IAM output belong in this inventory. A redacted PC check on
December 15, 2026 verified that the worker directory has no broad writable Windows ACL, the required worker and
connector credentials are configured, and the GitHub and cloud CLIs have active authentication. It did not expose
credential values or identities, query private IAM records, or change an account. Credential lifetime and the exact
GitHub/cloud grants remain unverified because reducing them requires an account change outside this report's authority.

## Shared enforcement contract

`core.security.permissions` provides a reusable deterministic broker. Its input is a stable worker identity, subject,
role, resource and action. It denies unknown combinations, permission-management actions, cross-worker use of an
exception, expired exceptions, and all actions by a revoked worker. Every decision emits a structured audit event.
Temporary exceptions require an owner, reason, subject, worker, independent approver and timezone-aware expiry.

The checked-in approved policy remains separate from the candidate policy. CI calls `permission_drift()` and fails on
any added rule. A worker cannot approve its own exception or use natural-language/model output to modify the policy.
Another app reuses this by defining its resource/action vocabulary and calling the broker before its existing handler.

## Phases and gates

1. **inventory** (complete here): record actual repository-visible trust boundaries, verified facts, gaps and deferred
   private checks without exposing credentials.
2. **policy-core** (complete here): shared default-deny role/resource/action broker, owned expiring exceptions,
   immutable baseline comparison and append-only-in-process audit events.
3. **regression-gates** (complete here): synthetic cross-user/object/tool/worker denial, agent-authored widening denial,
   exception expiry, drift detection and compromised-worker containment while an unrelated worker continues.
4. **connector-rollout** (complete): the production policy is derived from each signed-in client's existing filtered
   tool list. Every call records an allow/deny comparison; non-Studio families remain audit-only so a mismatch cannot
   interrupt them, while the Studio family enforces the same visibility contract for direct and meta-tool calls.
   Unknown or hidden Studio calls deny before dispatch. Synthetic tests reconcile the expected mismatches: visible
   Studio calls allow, hidden/unknown Studio calls deny, and an unknown non-Studio call is observed only.
5. **worker-and-identity-rollout** (complete to the approved read-only boundary): `scripts/security_identity_audit.py`
   repeats the redacted PC/authentication check and a synthetic drill that revokes one invented worker while another
   lane continues. The output is limited to booleans, counts and fixed statuses. No live credential is revoked and no
   GitHub/cloud setting is changed. Exact grants, credential lifetime and any real reduction stay deferred until an
   independently approved account-change task can inspect and alter those private controls.

Production rollout must preserve current scheduler recovery work and deployment gates. A mismatch in audit-only mode
is evidence to investigate, not permission to widen the baseline. A verified critical exposure is reported privately
and promptly, never described in a public fixture or Studio note.

## Reproduction and remaining risk

Run `python -m unittest tests.test_studio_246_defensive_security`. The tests use a fixed UTC clock and invented users,
objects and workers. They prove policy decisions and isolation, not Cloud IAM, Windows ACLs, network egress isolation,
credential lifetime, exact private GitHub/cloud grants, or complete connector coverage. Run
`python scripts/security_identity_audit.py` on the worker PC for the sanitized phase-5 evidence. Any later live grant
reduction or credential rotation requires its own approval and independent risk review.
