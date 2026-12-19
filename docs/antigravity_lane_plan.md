# Antigravity cloud build lane

Status: **Implemented** in the lean Deeter Queue (`core/chat/lanes.py`, `core/chat/builds.py`,
`apps/issues/connector.py`, `apps/issues/routes.py`, `apps/issues/templates/studio_now.html`).

## How it works

Antigravity cloud sessions have `DrEaston/agent_assistant` attached through the **Antigravity for GitHub** app and
connect to Deeter via its shared MCP connector (`studio_runner_claim`, `studio_runner_renew`, `studio_runner_finish`,
`studio_runner_release`).

- **Lane key:** `antigravity` (`lanes.ANTIGRAVITY`, label `Antigravity`, up to 2 parallel slots).
- **Queue claiming (Curtis, Dec 18):** Antigravity is **not** restricted to explicit assignment. Calling
  `studio_runner_claim(provider="antigravity", worker_id=...)` atomically claims:
  1. First, any eligible queued build or ready Studio report explicitly pinned to `antigravity`.
  2. Otherwise, the highest-priority eligible unassigned (`""` / `"any"`) queued build or ready Studio report not
     pinned to another lane.
- **Safety boundaries:**
  - Respects explicit lane pins (`pinned_lane`), area locks (never runs two builds on the same app area at once),
    `needs_you` questions, and the 2-attempt/day cap (`REPORT_PER_DAY = 2`).
  - Independent pause switch (`antigravity_paused_until` / 1-click Pause & Resume on `/apps/issues/now` or via
    `assistant_runner_pause`).
  - Never auto-dispatched when idle (pull-only lane); normal PRs merge on green CI and safety/auth/billing PRs stop
    with `hold` for Curtis.
