# Dieter: notes for any coding agent (Codex, Claude Code, others)

Dieter's work must not depend on one model. Everything an agent needs to pick it up is here and in Dieter itself,
never only in one agent's private memory or chat history.

## Read first

- **`CLAUDE.md`** is this repository's instructions for every agent, not only Claude: how a change works (branch,
  tests, pull request, merge once `ci` passes, deploy), intake for new features, where things live, and the rules.
  Where it says "Claude", read "you".
- **`docs/claude_runs.md`** is how to work Dieter's queue (Studio reports and projects): what to pick, how to finish
  it, and what never to do.
- **`docs/<topic>_plan.md`** holds the plan for a bigger piece of work. A Studio report or project note names its plan.
- **`.claude/skills/<name>/SKILL.md`** are plain written instructions (Mascot videos, kitchen PC helper). Any agent
  can follow them; open the file when CLAUDE.md points to one.

## When you're standing in for Claude

- If Claude is out of usage, the queue carries on through the Codex worker on his PC: `assistant_codex_handoff` (no
  build_id) or "Hand everything to Codex" on Now pauses Claude and queues what it couldn't finish. Prefer that to
  starting the same work again in a chat, so nothing is done twice and each build keeps its report or project.
- A pull request that changes the build system (`.github/`, `core/chat/builds.py`, `scripts/codex_build_worker.py`,
  `scripts/install_codex_worker.ps1`, `docs/build_prompt*.md`) waits for him with the `hold` label. Don't merge one
  yourself, even when `gh pr merge` works for you, unless he says "merge <number>".
- When you stop, leave where you got to on the report (`studio_set_status`) or project (`assistant_log_session`).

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

Builds started from Dieter (Chat, Start now, Always on) run Claude Code in the `claude-chat` GitHub workflow, and pause
until the Claude plan resets. To keep going meanwhile, open Codex in this repository on the PC and say, for example:
"Work Dieter's queue the way docs/claude_runs.md says: one item." It follows the same steps and rules, opens a pull
request, and merges it once `ci` passes.

## Working habits (from Curtis)

- Build a feature as a shared piece other apps can reuse (`core/`, a helper, a per-app `connector.py` or `nav.py`),
  keep the app-specific part small, and say in one line how another app would use it.
- Push a branch after committing; don't leave work only on one computer.
- Agree on the plan for anything big before building it. Approving one phase doesn't approve the next.
