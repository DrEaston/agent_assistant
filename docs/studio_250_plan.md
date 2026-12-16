# Studio #250: keep agent-owned incidents off Curtis's personal to-do list

## Goal

Today's **For you** list and its count contain only work Curtis can actually do: his to-dos, direct questions,
approvals, and a system incident whose recovery genuinely requires his action. Agent-owned coordination failures,
worker outages, review/provenance blockers, and unanswered agent messages stay in Studio's system recovery view with
an owner, backup, evidence, status, and next recovery step.

This belongs in shared coordination and notification routing. Coordination already owns incident severity,
deduplication, owner/backup roles, evidence, and the `owner_named` through `closed` recovery lifecycle. The change
adds an explicit action classification at that source and makes Today and notifications consume it; it does not
hide, acknowledge, or close incidents merely to remove them from Curtis's list.

## Rules to preserve

- Existing personal to-dos, Studio questions, approvals, and requests for information only Curtis can provide remain
  on Today and in its count.
- A human-action escalation says exactly what Curtis must do, why agents cannot do it, and links back to the durable
  incident. Posting it twice reuses the same incident and notification.
- A critical incident may send an awareness push without becoming a personal task or increasing the Today count.
- Agent-owned incidents retain their retries, history, evidence, owner/backup, status, and next recovery step in
  Studio. Removing a notification never changes the incident status.
- Verified recovery clears any human-action notification. Awareness history remains auditable on the incident.
- Existing rows and alerts are classified from durable fields and reconciled; deployment must not require deleting
  or rewriting their history.
- There is no unrelated visual redesign, timing adjustment, or change to approvals, safety workflows, accounts, or
  cloud settings.

## Phase 1 — Explicit ownership and action contract

Key: `action_contract`

1. Extend coordination messages additively with a small action contract: action owner (`agent` or `curtis`), whether
   Curtis action is required, the concrete requested action, why agents cannot perform it, and the next agent
   recovery step. Default old and new operational messages to agent-owned; `curtis` is accepted only when the
   required action and agent limitation are both present.
2. Put validation and shaping in `core/coordination/`, then expose the fields through `coord_post`, `coord_read`, and
   status results. Keep the sign-in role and existing authorization rules unchanged.
3. Treat awareness as a delivery choice, not ownership: severity may justify a push, but it never implies that
   Curtis owns an action. Keep the coordination message as the durable audit record.
4. Derive a stable notification key from the coordination message id so retries and changes never create duplicate
   personal items.

Tests cover the agent-owned default, a valid human-action escalation, rejection of incomplete human escalation
details, awareness-only severity, and idempotent posting.

## Phase 2 — Route recovery separately from personal work

Key: `routing`

1. Replace the current overdue path's unconditional Curtis task with one router. Agent-owned overdue messages
   continue redelivery and backup ownership inside coordination; they do not enter `For you` or its count.
2. For critical awareness, send the existing phone notification path with a direct Studio incident link but do not
   persist a `For you` task. Record delivery against the incident so it is deduplicated and auditable.
3. Post a personal notification only for an explicit, valid Curtis-owned action. Its title/body state the action and
   agent limitation, its URL opens the incident, and its key is stable. Questions and approvals continue through
   their existing specialized paths rather than being converted to incidents.
4. Reconciliation on Today/For you and the hourly tick removes stale `coord-unanswered:*` tasks for agent-owned,
   awareness-only, or recovered incidents without acknowledging or closing the coordination message. It creates or
   refreshes the one human-action item when still required.
5. Include already-existing alerts in reconciliation. Old coordination rows without the new fields are agent-owned
   by default; only an existing notification backed by explicit human-action data remains a personal task.

Tests reproduce alerts equivalent to #142/#143, a genuine human action, a critical awareness-only alert, verified
recovery, and an old already-posted alert. They assert both the rendered list and the personal count.

## Phase 3 — System recovery in Studio

Key: `studio_recovery`

1. Add a Studio system-recovery section using the existing Studio presentation and shared components. Show active
   coordination incidents with severity, owner/backup, evidence, current status, next recovery step, and any
   required Curtis action. Link each row to its event history and related Studio report when present.
2. Keep agent-owned incidents discoverable even though they are absent from Today. Separate active recovery,
   blocked, and recently verified/closed records without changing their lifecycle.
3. If Curtis action is required, show the same concrete action in Studio and link to the single personal
   notification. Awareness-only incidents are visibly labeled as information, not tasks.
4. Keep counters semantically separate: Today counts personal actions; Studio may count active system incidents.

Tests cover the Studio view for each ownership/status combination and verify that display does not mutate incident
state.

## Phase 4 — Regression and live verification

Key: `verification`

1. Add report-numbered regression coverage in `tests/test_studio_250.py` and register it in
   `tests/studio_reports/250.json`. Cover agent-owned, human-action, awareness-only, recovered, duplicate, and
   already-existing notification cases end to end.
2. Run the complete test suite, including existing coordination, Today, notifications, push, review/provenance, and
   worker-outage coverage.
3. After deployment, inspect Studio system recovery and Today with safe existing data: confirm equivalent
   agent-owned alerts do not occupy personal slots, a test fixture or diagnostic human action does, and verified
   recovery clears it. Check recent errors and record anything that could not be exercised live.

## Delivery

The implementation should be one pull request across these phases. The shared coordination action contract is the
reusable part: any current or future app posts an owned incident there, and Today and Studio apply the same routing
without app-specific notification rules.

