# Build system redesign plan

Approved by Curtis on Dec 13, 2026 ("File them"; "Add the important parts"). Steps 1-9 are Studio reports #213, #215-#222;
the merge-safety additions are #223 and #224.

**Goal.** Duet credit ends about Jan 9, 2027 and Codex drops a tier about Jan 9. Adding, ending or swapping a runner
(including Gemini/Antigravity) must be a settings change, not code. Steps 3-5 should land before Jan 9.
Until step 4 ships, no new lane features; bug fixes go ahead.

**Source of truth.** A build's pull request, whether it is open, merged or closed, and its merge commit come from the
GitHub API. Text in notes, progress lines or the commit log is only a hint. (Added Dec 13; part of #215, not yet built.)

## Steps

1. **#213** Pause Claude until its reset, stop repeat builds, and don't let stale usage readings open the gate.
2. **#215** Record the real runner and model. The lane is fixed when a runner claims or starts a build, not when work is
   offered; every runner reports its model (or "not reported"); `executive_decisions` records the runner that ran it.
3. **#216** Allowance and provider records (data, no behaviour change), plus an alert when a usage meter goes silent.
4. **#217** The scheduler reads those records: one admission and ranking rule replaces `claude_capacity`, the Codex
   allowance policy, the Duet spill rule and the Codex/Claude preference.
5. **#218** One claim / renew / finish path for every runner. Duet tools become aliases; the Codex worker and the
   Claude Code workflow use it.
6. **#219** Waiting becomes a state: waiting work is never restarted; one picker for reports and project steps.
7. **#220** Agent coordination that gets answered: acknowledgement, owner and backup, per-agent windows, a push to Curtis.
8. **#221** Split `core/chat/builds.py` into modules, no change in behaviour.
9. **#222** Prove it: on preview, end Duet early and drop Codex's allowance and check work keeps flowing; then onboard
   Gemini/Antigravity (#208) as the first new provider, using records and one adapter.

## Merge safety (added Dec 13)

- **#223** Test `main` after every merge, before it deploys.
- **#224** Merge rules that match the risk of the change.
