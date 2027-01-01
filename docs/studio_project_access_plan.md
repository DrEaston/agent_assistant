# Studio project access (Studio #489)

## 1. Membership and isolation

Use Studio's existing store. As in #311, bind a workspace to one actor, check active
membership at the storage boundary on every operation and deny unknown capabilities.
A private project stays with its account. Only an explicit Development Partner share
can identify a collaboration space. Its unique share ID scopes the copy for that
recipient. Either account can own the project. A site administrator who receives
a share is an editor there. Administrator status alone never opens another space.

Reuse #170's named membership and the project owner's existing project_shares record.
The additive migration creates no accounts or grants. No legacy view or edit share
becomes a Studio workspace. Shared items are separate from private project data,
reports, builds and notifications. Revocation closes the old space even if a new
invitation is accepted later. Retain attribution on previously shared work.

Test both directions with synthetic accounts, another partner and an outsider.
Exercise stale contexts, membership removal, ownership changes, forged project
and item IDs, revocation and existing sessions. No production access in this phase.

## 2. Shared Studio development

Coordinate with #496. Its account and legacy query restrictions must land before
creating any partner shares. On main, ordinary project queries can expose the entire
project for any share. Never use the generic share endpoint for partner access.
Confirm the exact preview and recipient before making a fresh share. Exclude local
repositories, private research, automatic notes and private metadata. Copy only
the reviewed content. Route edits through the scoped store. Keep proposal and
review separate from queue admission, priority, release and spending. Test web,
connector, worker, background and admin boundaries before enabling access.

## 3. Academy

Use the same pattern of checking active membership for every operation with
separate course grants. Project access gives no course, publishing, learner,
grading or mastery privileges. Keep drafts private until deliberately shared.

## 4. Voluntary jobs

Keep cross-account jobs disabled pending provider terms and authorization checks.
Require contributor opt-in, attribution, local credentials, individual limits and
revocation. Never switch accounts automatically. Invitations, real access, spend,
external provisioning and release changes require separate approval.
