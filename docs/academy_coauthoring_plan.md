# Shared Academy classes (Studio #497)

This is the Academy part of [Development Partner access](development_partner_plan.md).
Phase 1 shipped in #1076. Studio project membership alone grants no class access.
Academy owns the content, permissions and grading rules. Another app can reuse
Members for partner identity and check its own resource grants on each request.

## Where authors work (decision before implementation)

Recommend a separate Shared classes workspace in Academy. Link it from Classes
and the partner home. Show owned and explicitly shared classes there, with the
draft, collaborators, revision history and publish controls together. Leave
the ordinary lesson view focused on learning. Alternatively, put an Author tab
on each eligible class and a Create action on Classes. That saves a navigation
step but puts draft controls alongside learner work. Both designs require
the same server checks. Neither opens general Academy access to partners.

## Implementation and acceptance

1. **Class access.** Keep the packaged catalog read-only. In Academy's store
   add private classes with immutable creator IDs, separate draft and published
   revision pointers and unique class/account grants. A partner can create
   their own class. Only its creator can grant or revoke access for a named
   active account. Learn reads the published version, edit reads and revises
   drafts, publish inspects the candidate and releases an approved revision.
   Check each independently. No grant permits resharing. Allow only the needed
   signed-in routes through the partner restriction in api.py. Recheck membership,
   class and operation at read and write time, including direct links, stale
   forms and nested IDs. Keep partner connector access closed. Revocation
   invalidates access immediately and rejoining must not restore old grants.

2. **Credited drafts.** Add tables on first use and save via db._commit().
   Each save records the authenticated author, time, parent revision and
   immutable content with stable lesson, assignment and rubric IDs. Show who
   changed each item, including removals. Atomically advance the draft only
   from the submitted base revision. On a stale save, preserve the submitted
   text and show it beside the latest saved text with author credit. Let the
   editor reconcile and resubmit against that version. Check again on retry.
   Never overwrite a newer draft or change the published copy on save.

3. **Review and release.** Follow [Academy review rules](academy_plan.md).
   Record independent review of the exact candidate, including technical
   claims and rubrics, with verified reviewer identity, decision and reason.
   Exclude contributors to the changes since the previous release. Give the
   reviewer only the candidate and relevant changes. Review grants no right
   to publish. A new edit requires fresh review. In one transaction verify
   publisher authority, current head and matching approval before switching
   the published pointer. Preserve the previous release on any failure.

4. **Private learning and verification.** Bind attempts to the learner and
   published assignment and rubric versions. Keep historical grades tied to
   those versions. Only that learner and the authorized grader can read their
   evidence and results. Never include progress in shared revisions, history,
   conflict views or review payloads. Reuse [grading](academy_grading_plan.md)
   safeguards against self-assessment and self-awarded mastery. Checklist
   completion cannot confer mastery.

Use synthetic accounts and fixtures throughout. Add tests in tests/ with two
coauthors and an outsider, plus an independent reviewer and grader. Exercise
each isolated grant, forged identities, cross-class IDs, revocation, two
simultaneous saves, stale retry, rejected and obsolete approvals, self-review,
publication races and attempts to read or grade another learner's work.
Check both rendered responses and stored state after denial. Run focused
Academy and partner tests, tests/test_design_rules.py and
python scripts/check_public_files.py. Check the conflict view on phone and
desktop with synthetic data. Preserve all security review gates. Do not
send invitations, grant live access or publish existing classes during rollout.
