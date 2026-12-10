# Private history cleanup plan (Studio #150)

The preventive gate is already live. This plan covers the separate recovery job for private artifacts that were
committed before that gate existed. The detailed artifact paths, object IDs, affected refs, and inventory counts
stay in the private Studio report; this public plan deliberately does not repeat them.

Rewriting a public repository reduces casual access but cannot recall copies that someone already downloaded or
forked. Completion therefore means that Dieter's GitHub repository and its advertised refs no longer serve the
known objects, GitHub has been asked to clear cached and pull-request views, and every maintained clone has moved
to the cleaned history. It cannot mean that no copy exists anywhere.

## Boundaries

- Remove only the two privately inventoried artifact groups: the historical database snapshots and the private
  research-result bundle. Do not broaden the filter from a path without a new inventory and approval.
- Never put their contents, paths, commit IDs, counts, or other identifying details in a commit, pull request,
  issue, workflow log, or terminal transcript kept with the public repository.
- Do not rewrite anything during the planning or preparation phases. The rewrite is one scheduled operation after
  Curtis explicitly approves the final private manifest and maintenance window.
- Do not delete live Dieter data, change repository visibility, rotate credentials, or modify cloud settings as
  part of this work. The inventory found no account or sign-in material; if a later content review finds a secret,
  revoke it immediately through a separately approved credential response rather than waiting for Git cleanup.
- Preserve release tags and active branches by rewriting their tips. Retire stale branches only through the normal
  branch-review process; history cleanup is not permission to delete unrelated work.

## Phase 1: prepare and approve

1. Keep the authoritative manifest in Studio, not Git. For each artifact group it records the exact path set,
   first and last affected revisions, every GitHub branch/tag/pull-request ref that can reach it, and a content
   classification. Inventory commands examine names and object reachability without printing file contents.
2. Record a before-state bundle of ref names and old tip IDs in a private, access-controlled recovery location.
   A full mirror backup may contain the exposed objects and must never be placed in this repository, an artifact
   uploaded by public CI, or ordinary cloud logs. Record its owner and destruction date in Studio.
3. Enumerate all GitHub branches, tags, open pull requests, protected-branch rules, deployments that pin revisions,
   and known maintained clones. Check the repository's fork/network state with GitHub immediately before execution.
4. Prepare a fresh private mirror and a pinned version of `git-filter-repo`. Run a dry rewrite there using exact
   path removal, then generate only non-content evidence: old-to-new ref mapping, removed-object reachability,
   commit count, and tree checks. A second person or agent compares the filter paths with the private manifest.
5. Agree on a short push freeze. Pause Dieter's build dispatch and merging, let current work finish or park it, and
   announce that old branches and clones must not push after the cutoff. This is an operational pause, not a code
   or workflow change.
6. Present Curtis one final execution approval containing the private manifest summary, affected-ref count, dry-run
   checks, maintenance timing, rollback boundary, and clone-recovery instructions. Approval of this plan alone does
   not authorize the force-push.

Exit check: the dry-run repository passes the public-file gate and full unit suite; all intended refs exist at new
tips; the known objects are unreachable from every rewritten branch and tag; and Curtis approves the execution.

## Phase 2: rewrite and replace refs

1. Re-fetch the remote into a new private mirror after the freeze and fail closed if any ref differs from the
   approved inventory. Repeat the exact-path filter from the tested script/config; do not hand-edit rewritten
   commits.
2. Verify the cleaned mirror before publishing: scan every rewritten ref with the public-file checker, search the
   full object graph for the private manifest's object IDs, run `git fsck`, compare the complete ref list, and run
   the full unit suite from rewritten `main`.
3. Replace every approved branch and tag atomically where GitHub permits, using force-with-lease semantics against
   the frozen tips. If any lease fails, stop without deleting refs, restore the already replaced tips from the
   private mapping if necessary, investigate the new push, and repeat the dry run.
4. Keep the push freeze in place. Disable any stale automation checkout or local worker before it can push an old
   tip back. Do not resume builds merely because `main` looks clean.
5. Give GitHub Support the private object IDs and affected pull-request/cache locations and request removal of
   cached views and unreachable sensitive data. Do not paste file contents. Follow GitHub's current sensitive-data
   removal procedure at execution time rather than relying on a hard-coded support path in this plan.

Exit check: the advertised branches and tags point only to verified rewritten tips; no known object is reachable
from them; GitHub has accepted the cache/pull-request cleanup request; and no old clone or automation can push.

## Phase 3: recover clones and verify containment

1. Treat existing clones as contaminated. For maintained machines, prefer a new clone after GitHub cleanup. If a
   clone must be retained, expire reflogs and prune only after saving any legitimate unpushed work as patches that
   have passed the public-file checker. Never push an old branch to recover it.
2. Rebase or recreate legitimate open work onto cleaned `main`, one branch at a time. Scan each resulting tree and
   confirm its history does not reintroduce a pre-rewrite ancestor before pushing it.
3. Re-enable Dieter's workers, merge queue, previews, and deploys only after their worktrees use the new history.
   Run the full suite, push a harmless synthetic branch through the preventive gate, and confirm a normal deploy
   can start from cleaned `main`.
4. Re-enumerate GitHub branches, tags, pull-request refs available through the UI/API, releases, and deployments.
   Search reachability for the known object IDs without opening their contents. Record results and any GitHub
   Support case privately in Studio.
5. Keep the private recovery mirror only until the verification/rollback window closes, then securely remove it
   with Curtis's explicit approval. This is deletion of a containment backup, so it is a separate recorded action.

Exit check: maintained clones and automation are on cleaned history, prevention still blocks synthetic private
artifacts, CI and deployment work, GitHub no longer exposes the known objects through checked locations, and the
Studio note states the unavoidable limitation that previously downloaded copies cannot be recalled.

## Rollback and failure rules

- Before the force-push, rollback is simply abandoning the private dry run.
- After any ref is replaced, rollback means restoring only the privately recorded old tips while the push freeze
  remains active. That restores service but also restores exposure, so use it only when the repository cannot be
  repaired forward safely.
- A new push, an unaccounted ref, a filter mismatch, a failed reachability check, or a failing test stops the
  operation. Do not improvise broader deletion or continue with a partial cleanup.
- GitHub Support delay does not justify declaring completion. Keep the report in progress, with builds safely
  resumed only if the public refs are clean and stale clones cannot push.

## Evidence retained

The public repository retains only this generic plan and the synthetic prevention tests. Studio retains the exact
inventory, approvals, timestamps, ref counts, support case, verification results, known limitations, and the date
the private recovery mirror is destroyed. This gives the next agent enough state without redistributing the data
the cleanup is meant to contain.
