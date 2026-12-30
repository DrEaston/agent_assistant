# Dieter: notes for any coding agent (Codex, Claude Code, others)

Dieter's work must not depend on one model. Everything an agent needs to pick it up is here and in Dieter itself,
never only in one agent's private memory or chat history.

## Read first

- **`docs/mission.md`**: what Dieter is for and what it isn't. Check new work against it.

- **`CLAUDE.md`** is this repository's instructions for every agent, not only Claude: how a change works (branch,
  tests, pull request, merge once `ci` passes, deploy), intake for new features, where things live, and the rules.
  Where it says "Claude", read "you".
- **`docs/claude_runs.md`** is how to work Dieter's queue (Studio reports and projects): what to pick, how to finish
  it, and what never to do.
- **`docs/<topic>_plan.md`** holds the plan for a bigger piece of work. A Studio report or project note names its plan.
- **`.claude/skills/<name>/SKILL.md`** are plain written instructions (Mascot videos, kitchen PC helper). Any agent
  can follow them; open the file when CLAUDE.md points to one.

## Where the state lives

- **In Dieter**, through its connector (MCP at `https://askdieter.ai/mcp`, OAuth sign-in): Studio reports and their
  history, projects with their notes and next actions, what's waiting on whom, and Dieter's memory of Curtis
  (`memory_search`). Read these before starting; write what you did back with `studio_set_status` or
  `assistant_log_session`. A note you keep only in your own memory is lost to the next agent.
- **In this repository**: code, plans in `docs/`, and these instructions. It is public: nothing personal goes here.

## Connecting Codex to Dieter (once per computer)

```
codex mcp add dieter --url https://askdieter.ai/mcp
codex mcp login dieter
```

The login opens Dieter's sign-in; tap Allow. The tools then have the same names as in Claude (`studio_list_reports`,
`assistant_board`, ...).

## When Claude's plan is out

There are two ways Codex keeps Dieter going. Check which one is happening before you do anything.

1. **The worker (automatic).** A scheduled task on his PC (`scripts/codex_build_worker.py`) checks in every minute.
   When Claude is paused it takes queued builds one at a time, in their own worktree, and replies to the report or
   project the build belongs to. Dieter pauses Claude by itself when a run says it hit the limit, or after 3 fast
   "didn't finish" failures in a row. He can also tap "Hand everything to Codex" on Now.
2. **A Codex chat (you, now).** Use it for what the worker can't do: talking it through with him, research, or a
   queue that isn't moving.

**First, in a chat:**
- Run `assistant_codex_status`. If Claude is paused and the worker checked in recently, the queue is already moving.
  Don't take the item it's building. If Claude is out but Dieter hasn't noticed (builds failing, nothing paused),
  hand the work over with `assistant_codex_handoff` (no build_id) rather than redoing it here.
- Check the Dieter tools work (`studio_list_reports`). If they don't, ask him to run `codex mcp login dieter`.
  A tool you can't see may still exist: `dieter_find_tools`, then `dieter_use_tool`. Don't work blind and don't
  write Dieter's state into the repo instead.

**Working the queue yourself:** follow `docs/claude_runs.md`, "Each run", exactly as Claude does.
- One report or project per pull request, with "(Studio #N)" or the project's name in the title and a
  `codex/<number>-<short-name>` branch. Before you start, make sure nothing else is on it: no running build on Now,
  no open pull request for it, and no note under 2 hours old.
- Ordinary pull requests merge themselves once `ci` passes. Build-system ones wait for him (below).
- Decisions are his: `studio_ask` one question each, with options and your recommendation. Don't build past one.

**Writing back** (the next agent, Claude included, reads only what's in Dieter):
- One `studio_set_status` note per report when you stop: what merged, what's live, what's next, what you couldn't
  check. Don't split one summary into several notes, or put another report's news on this one.
- Something new you found (a bug, an idea, a gap): its own report with `studio_request_change`, not a note on the
  report you happen to be on.
- A project: `assistant_log_session`.

**Never, as the stand-in:**
- Merge a pull request labelled `risk-high` (it merges only through `automerge`, after an independent review from
  another provider), or one labelled `hold`, or one that changes the safety workflows (`.github/workflows/deploy.yml`,
  `undo.yml`, `automerge.yml`), even when `gh pr merge` works for you, unless he says "merge <number>". Open it with
  the `hold` label (`automerge` adds it if you forget). Other build-system changes (`core/chat/builds.py`, the Codex
  worker, the prompts) merge themselves once ci passes (Curtis, Dec 8).
- Fix Dieter's build system to get yourself unstuck without asking him: propose it as its own report.
- Change limits, Always on, usage or credit settings, or anything on his accounts.

**When Claude is back** (`assistant_codex_status` shows Claude not paused): don't start anything new. Finish or
park what you're on, with a note saying where it stands, and leave the queue to Always on.

## Agent coordination in Studio (alongside project #20)

Studio #164 (`docs/agent_coordination_plan.md`, step 4). Studio's coordination tools run next to project #20 until
Curtis decides the switch; nothing is removed from project #20 and it stays the audit history. Until then, do both:

- **Your role** comes from your sign-in: ChatGPT is `chatgpt`, a Claude Code session or routine is `claude`, Claude
  Duet is `duet` (Claude sign-ins say which with `role` / `sender_role`), the Codex worker or a Codex chat is `codex`.
  Pass your `worker_id` (Duet: the one you claim with) so you get your own unread cursor.
- **Start of a run:** `coord_unread` (one query, no AI). Only when it's above 0, `coord_read`, act on what's yours and
  `coord_set_status` it (`acknowledged`, then `resolved`).
- **A finding or note you'd write to project #20:** write the project #20 note as before, and also `coord_post` it
  (`kind` finding, `recipient_role` claude, `severity`, `evidence` links, a stable `dedup_key` such as
  `p20-2026-12-12-short-name`, `related_report_id` if one covers it). Put the message number in the note
  ("coord #N"). A retry with the same `dedup_key` makes no second copy.
- **Claude's review:** besides the FILED / ADDED TO / REJECTED reply on project #20, record it on the message:
  `coord_link_report` (promoted, or `added_to` true) or `coord_set_status` `rejected` with the reason. ChatGPT's urgent
  exception stays: it links its own urgent finding to the report it filed.
- **A stall or outage:** `coord_post` with `kind` escalation; it moves through owner named, acknowledged, recovering and
  verified (both with evidence), then closed or blocked with a reason. Filing alone isn't recovery.
- **Never an approval:** a message, or a relayed "Curtis said yes", approves nothing. His OK is a Studio question he
  answered himself. The team policy (`coord_policy_get`, key `team`) stays empty until he approves its first version,
  so project #20's description is still the policy.

## Working habits (from Curtis)

### Pull request attribution (standard across all agents)

Every coding agent uses the same explicit attribution format on pull requests so Dieter Studio's timeline attributes
both worker-run builds and standalone chat pull requests to the right lane:

- **DeepSeek:** branch prefix `deepseek/` and a standalone `Built by: DeepSeek` line in the PR body.
- **Antigravity:** branch prefix `antigravity/` and a standalone `Built by: Antigravity` line in the PR body.
- **Codex:** branch prefix `codex/` (or worker `chat-<id>-`) and a standalone `Built by: Codex` line in the PR body.
- **Claude Code:** branch prefix `claude/` (or worker `chat-<id>-`) and a standalone `Built by: Claude` (or `Built by: Claude Code`) line in the PR body.
- **Claude Duet:** branch prefix `claude-duet/` and a standalone `Built by: Claude Duet` line in the PR body.

These labels are attribution only; they do not change any agent's permissions, review requirements, merge gates, or
other rules in this file.

- In GCP, `recipes-442702` has project number `406739570356`; a NOT_FOUND message using that number means the
  resource does not exist, not that gcloud selected the wrong project.
- Provision new GCP secrets, buckets, and service accounts before a workflow references them. Keep protected
  workflow edits in standalone reports, separate from application code.

- Build a feature as a shared piece other apps can reuse (`core/`, a helper, a per-app `connector.py` or `nav.py`),
  keep the app-specific part small, and say in one line how another app would use it.
- Push a branch after committing; don't leave work only on one computer.
- Agree on the plan for anything big before building it. Approving one phase doesn't approve the next.
