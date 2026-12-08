# Plan: keep Dieter up to date from ChatGPT and Claude chats outside Dieter (Studio #82)

Goal: when Curtis talks to ChatGPT or Claude outside Dieter and something worth keeping comes up (a changed
training load, a race decision, a March sub-16 5K goal, a project decision), Dieter ends up knowing it without
him repeating it, and puts it where it belongs.

## What can and can't be done (limits, stated plainly)

- Dieter can't read ChatGPT or Claude chat histories, and nothing here assumes it can.
- Capture is therefore **the assistant submits a short update through the connector**, in two ways:
  1. When he says "update Dieter" (or the assistant sees a durable decision and he agrees), it calls one new tool.
  2. The connector instructions (`core/connector/server.py`) tell both assistants when to offer it: after a chat that
     changed a goal, plan, decision or constraint. They offer; they don't save silently. Whether an assistant
     can do this on its own with no prompt depends on the platform, so it's documented as "ask once, then it's saved".
- Nothing is uploaded as a transcript. Only a few short lines.

## Reuse, not new infrastructure

- **Storage**: `core/memory/` (notes, levels standard/private/restricted, tombstones, access log, `/memory` page).
- **Connector**: a new `chat_update_submit` tool next to `memory_remember`, same signed-in person only.
- **Routing**: by app, using each app's existing connector tools, not new code inside other apps' folders.

## One new idea: an update is a small bundle of "items"

`chat_update_submit(source, date, summary, items[])`. Each item has:

| field | meaning |
|---|---|
| `text` | one short line |
| `speaker` | `user` (he said it) or `assistant` (a recommendation; stored as a suggestion, never as his fact) |
| `type` | `goal`, `decision`, `preference` (durable), `plan_change`, `constraint` (temporary), `question` (open) |
| `expires` | date for temporary items (e.g. "this week's load"); blank for durable ones |
| `certainty` | `sure` or `unsure` (unsure waits in "Check these", as imports do) |
| `area` | `trainer`, `kitchen`, `project:<name>`, `general` |
| `level` | standard / private / restricted (sensitive health or money defaults to restricted, as imports do) |

Stored in two additive tables in `core/memory/` (new `updates` store): the update (source, date, summary, status) and
its items (the fields above, plus what it was routed to and any conflict). Memory notes stay as they are; an
accepted durable item becomes a normal note, tagged with where it came from.

## Reconcile, don't overwrite

1. **Duplicates**: same words as an existing note or item (the store already fingerprints text) are dropped and
   counted ("already known").
2. **Conflicts**: an item that disagrees with a confirmed goal, a note he kept, or a scheduled workout / meal
   is stored as `conflict` and shown to him with both sides. **Nothing confirmed or scheduled is changed by an update.**
3. **Temporary vs durable**: `plan_change` and `constraint` need an `expires`; after it they stop being given to chats
   and show as "expired". `goal`, `decision` and `preference` last until he changes them.
4. **Assistant recommendations** are kept as "suggested", shown apart, and never fed to chats as his statements.

## Routing (first version)

- **Trainer**: a goal or plan change is a *proposal* on the update ("March sub-16 5K goal; keep this week light"). It
  appears in the Trainer connector tools so a Dieter or assistant chat can offer it; accepting is what writes to Trainer.
  Scheduled workouts are never edited by an update.
- **Projects**: a decision becomes a project note (`assistant_add_project_note`) once he approves it.
- **Everything else**: a memory note.

## Inspect, correct, delete

A new section on `/memory` ("Updates from other chats"): each update with its source, date, summary and items, what
each was routed to, conflicts to resolve, and buttons to edit, keep, or delete an item or the whole update. Deleting
leaves only a keyed fingerprint (same as notes) so it isn't re-submitted. The access log covers private/restricted
items. Restricted items are encrypted with the same key, and the tool refuses them without it.

## Consent and privacy

- Standard items are saved at once only if he told the assistant to ("update Dieter"); otherwise the assistant
  asks first. Private and restricted need him to say so in the chat.
- The Memory page keeps its warning that notes shown to a chat go to that chat's AI company.
- No passwords, keys or card numbers (existing filter applies to every item).

## Demonstration (after the build)

Two made-up examples, run on the preview and then live: a training chat (this week lighter, race decision,
March sub-16 5K goal) and a project decision. Tests use made-up data only.

## Steps (each its own pull request)

1. Update tables, `chat_update_submit`, dedupe, expiry, speaker, conflicts with notes; instructions for both assistants.
2. "Updates from other chats" on `/memory`: inspect, edit, keep, delete.
3. Trainer proposals (goal and this-week changes), conflicts with scheduled workouts.
4. Project decisions to project notes.
5. Docs: how to save from ChatGPT and Claude, and what each platform can't do.

## Decisions for Curtis

1. **Step 2's page**: a new section on `/memory` (recommended), or its own page?
2. **Saved how**: ask once per chat then save (recommended), or save straight away?
3. **Trainer**: proposals he accepts (recommended), or write goals straight into Trainer?
