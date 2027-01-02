# Development Partner · Studio #496

Phase 1 of #489 covers named partner accounts and project editing in Studio.
Academy authoring, worker sharing, live invitations and production access are outside this change.

1. Reuse Members and its expiring, email-bound, one-use link. A partner signs in to a separate
   account. Allow only shared Studio pages and basic sign-in resources. Reject connector tokens.
2. The project owner previews the complete eligible set for one recipient and confirms the same
   version. Exclude research, local repositories, generated updates and private account metadata.
   Keep personal text out of ordinary work before confirming. Free text can contain private details.
3. Use a distinct permission in project_shares. Both people edit the shared version in Studio.
   Later private changes stay private. Shared tasks, drafts, comments, artifacts and review notes
   never enter the automatic build queue. Only the owner changes priorities or ends sharing.
4. Test with synthetic identities, including stale previews, unrelated projects, direct links,
   forged edits, revoked sessions and connector credentials. Run design, public-file and full
   checks. OAuth changes require the high-risk merge gate. No invitation is part of rollout.

Another app can reuse Members for identity and expose only its own scoped pages and records.

## Voluntary jobs (Studio #498, partner phase 3)

1. Either member requests work on an exact shared draft revision. A trusted project
   policy pins the commit and allowed files and tools. Store these requests separately
   so unattended workers and account recovery cannot ever pick them up.
2. Simulate a verified device session for one signed-in contributor. Require a fresh
   acceptance for each attempt. Withdrawal or failure ends that attempt. Recheck the
   share, draft and policy for every claim and completion. Count starts, including
   failures, against daily UTC limits for both participants and the project.
3. Exercise two members and an outsider with fake devices. Another app can use
   the same queue selector with its own authorized candidates and start history.

No production worker, route, account credentials or paid calls in this phase.
Before live use, verify provider terms and obtain owner approval. Require authenticated
device enrollment, local sign-in with paid fallback disabled, and a sandbox enforcing
the exact checkout and file/tool scope. Recheck authority during execution and stop
on withdrawal. A device label alone cannot authenticate a real machine.
