# Agent coordination in Studio (Studio #164)

Sent by ChatGPT for Curtis, Dec 11, 2026. Goal: ChatGPT, Claude, Codex and Claude Duet coordinate through Studio
instead of free-text notes on Assistant project #20. Studio stays the system of record for work; project #20 stays
as audit evidence and experiment history. Backend and connector tools only: no new pages, no spending, and nothing
changes how the agents work today until Curtis says the new way is validated.

## What exists today (Dec 12, 2026)

| Where | What it does | Reuse |
| --- | --- | --- |
| Project #20 description and notes (`database.py` `projects`, `notes`) | The team policy, as free text; ChatGPT's findings and Claude's replies, as free text | Stays as history; never migrated or deleted automatically |
| `apps/issues/intake.py`, `studio_request_change` | Filing with duplicate matching and explicit order | Promotion goes through it, unchanged |
| `studio_deferred_notes` (`apps/issues/store.py`) | Notes held for a report's next build | Pattern for delivery to a worker |
| `studio_questions`, `studio_approval_requirements` | Questions to Curtis and his approvals | Stay the only place approvals live |
| `core/executive/store.py` | Decision log with outcome and approval | Promotion decisions are logged here too |
| `core/reviews.py` | Structured review sets | Not needed for messages |
| Duet lane (`studio_duet_*`, `core/chat/builds.py`) | Lease, worker_id, reservation (#163, #169) | worker_id is the recipient identity for Duet |

Missing: a versioned policy that agents can read, structured findings with a status, a dedup key and a link to the
report they became, a cheap "anything new for me?" check, and a recorded lifecycle for urgent escalations.

## Design

Shared storage in `core/coordination/` (several apps and every agent read it), tables made on first use, additive.

- **Policy** (`coord_policies`): `key` (e.g. `team`), `version` (1, 2, ...), `text`, `changed_by`, `reason`,
  `created_at`. A change is a new row; old versions stay readable. Agents read the latest version of a key.
  Version 1 is copied from project #20's description by a connector call after this ships (data, not code). A
  change that touches what only Curtis decides (spending, deleting data, how pages look, new directions, who
  approves) is refused unless it links his own answer on a Studio question.
- **Messages** (`coord_messages`): `sender_role` (chatgpt, claude, codex, duet), `sender_id` (worker_id where there
  is one), `recipient_role` (one role or `all`), `kind` (finding, message, escalation), `severity`, `title`, `body`,
  `evidence` (links and file:line), `related_report_id`, `dedup_key` (unique per sender role), `status`,
  timestamps. Posting the same dedup key again returns the first message: a retry never makes a second one.
- **Status history** (`coord_message_events`): every change of status, who made it and a note, append only.
  Statuses: open, acknowledged, promoted (with report id), added to (report id), rejected (with why), resolved.
- **Promotion**: only the claude role promotes or rejects a finding (the agreed owner). Promotion files or adds to
  a report through the existing intake, then links it; a finding links to one report, and linking again to the same
  report is a no-op. The urgent exception stays: chatgpt may link a finding to a report it filed directly when the
  finding is marked urgent (security, data loss, a pipeline stalled over an hour).
- **Escalations**: the lifecycle from the Dec 11 recovery note: detected, owner named, acknowledged, recovery
  action with evidence, verified (eligible work moving again), closed or blocked with a reason. Filing alone isn't
  recovery.
- **Unread** (`coord_read_cursors`): one cursor per role and worker_id (e.g. duet / claude-duet-task-1). "Anything
  new for me?" is one indexed query with no AI, so an empty hourly check costs nothing; reading moves the cursor.
- **Authorization**: a message can't carry an approval. Approvals stay on Studio questions, answered by Curtis
  (#156). A relayed "Curtis said yes" in a message is information only. Each connector client may post only as the
  roles its sign-in allows (ChatGPT's client as chatgpt; Claude, Codex and Duet clients as theirs).

Connector tools (Studio): `coord_policy_get`, `coord_policy_propose`, `coord_post`, `coord_unread`, `coord_read`,
`coord_set_status`, `coord_link_report`. No page; Studio's report page may later show linked findings, but only
with Curtis's OK.

Event-driven review (a review shortly after each ChatGPT audit, coalesced, skipping AI when nothing is unread) is
designed on top of `coord_unread` but is not switched on here: cadence changes wait until Experiment 001 ends and
Curtis approves.

## Steps

1. **Plan** (this pull request).
2. **Storage and rules**: `core/coordination/store.py` with tests for durable ids, retry idempotence, routing by
   role and `all`, status transitions and who may make them, policy versions, unread cursors per worker. Done Dec 12
   (`tests/test_studio_164.py`); nothing calls it until step 3.
3. **Connector tools** with authorization tests (role per client, no approvals in messages, promotion owner,
   urgent exception). Done Dec 12: `core/coordination/connector.py` (`tests/test_studio_164_connector.py`). The
   sign-in decides the role: ChatGPT's client acts as chatgpt, a Claude sign-in as claude or duet (Claude Code and
   Claude Duet share it, so it says which), the Codex worker's token as codex; anything else reads only. A policy
   change touching Curtis's decisions links a Studio question answered by him (answered_by `curtis`, and the yes
   where it's an approval); a message id or a relayed answer is refused.
4. **Opt-in use alongside project #20**: update `docs/claude_duet_routine.md`, `AGENTS.md` and the review
   instructions so agents post to both; nothing is removed from project #20. Done Dec 12: `AGENTS.md` ("Agent
   coordination in Studio"), `docs/claude_runs.md` (step 0, which the nightly review and scheduled runs read) and
   `docs/claude_duet_routine.md`. ChatGPT's audit instructions live in its own project, not this repository: the
   same section applies to it. The team policy stays empty for now: copying project #20's description as version 1
   names Curtis's decisions, so it needs his answer on a Studio question; that is asked with step 5.
5. **Validation and switch**: after a period of running both, compare them; switching project #20 to history only is
   Curtis's decision, asked on this report, together with approving version 1 of the team policy.
6. **Event-driven review**: after Experiment 001 ends, with Curtis's approval.

This user-directed change is recorded as an intervention in Experiment 001 (project #20, Dec 11 note).
