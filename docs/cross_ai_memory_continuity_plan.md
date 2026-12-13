# Cross-AI memory continuity: ChatGPT, Claude and Claude Duet (Studio #207)

Sent by ChatGPT for Curtis, Dec 12, 2026. Goal: what one assistant learns in a chat outside Dieter reaches the
others through Dieter, with its source, model and date, his words kept apart from an assistant's suggestions, and
nothing private leaking. Reuses #53 (import), #54 (levels), #82 (chat updates), #83 and #84 (decision log). No new
memory store.

## Intake

Part of something that exists: Dieter's memory (`core/memory/`). Shared core, no new page.

## Audit (Dec 13, 2026, live, through the connector)

What could be checked:

- **Notes** (`memory_list`, standard notes only): 15 notes. 12 were learned by Dieter from Ask Dieter chats, 2 were
  saved by Claude with `memory_remember`, 1 by ChatGPT with `memory_remember`. **None came from a ChatGPT export**:
  the #53 importer has not been used with a standard note on the live site (private, restricted or waiting notes
  can't be listed through the connector, so an import of only those can't be ruled out from here).
- **Chat updates** (#82, `chat_update_submit`): **write-only before this change.** ChatGPT or Claude could save an
  update, but no tool, chat context or page read it back, so nothing saved that way reached another assistant. This
  is the main reason cross-AI continuity didn't work outside plain memory notes.
- **Sources**: Claude Duet wasn't a source anywhere; an import from a Claude summary would have been labelled
  "ChatGPT (imported)"; the model that wrote an update wasn't recorded (only "chatgpt" or "claude").

What couldn't be checked from here: the counts of private, restricted and waiting notes, the chat-update tables
(no read tool until this change, and `data_query` can't read memory tables), and the decision log (#83), which has
no connector tool. Provider chat histories are not readable by Dieter and nothing here assumes they are.

## Phase 1: read back, correct, delete, Duet (this pull request)

- `chat_update_list`: what other chats saved, newest first, filtered by area, words or source. Each item says who
  said it (Curtis, or an assistant's suggestion), its status (saved, unconfirmed, conflict, suggested), source,
  model, date and any item it corrects. Standard items only: private and restricted items never come back through
  the connector (the answer counts how many were held back). Expired temporary items are left out unless asked for.
- Corrections: an item can name the `item_id` it `corrects`; the old one is marked superseded and no longer listed.
- `chat_update_forget`: deletes an item's words and keeps only its fingerprint, so the same words aren't saved again
  from another chat (`deleted_before`).
- Claude Duet (`duet`) is a source for `chat_update_submit` and `memory_remember`; both take an optional `model`,
  recorded in the decision log (#83) and on the update.
- Imported notes say which assistant they came from ("Claude (imported)", "Claude Duet (imported)"), from the
  export's own source line; exports without one stay "ChatGPT (imported)".
- The connector instructions tell every assistant to check `chat_update_list` before advising on a project or plan.
- Tests: `tests/test_studio_207.py`, made-up facts only: ChatGPT to Claude, a Claude correction back to ChatGPT, Duet
  with its model, suggestions kept as suggestions, private and restricted kept out, deletion and no re-save, a
  Claude export imported once with its label, and one person never seeing another's items.

## Phase 2: live trial with synthetic facts (needs his OK)

With his OK, on the live site, one clearly made-up fact on a test area (`project:continuity test`):

1. Claude Duet saves it with `chat_update_submit` (source `duet`, model recorded).
2. ChatGPT, in its next audit, reads it with `chat_update_list` and saves a correction (`corrects`).
3. Claude Duet reads the correction back, then deletes both items with `chat_update_forget` and checks that
   resubmitting is refused as `deleted_before`.
4. The results (what each side saw, with item ids and times) go on Project #20 and this report.

This writes to and deletes from his live update tables only (not his notes), and only made-up text. The ChatGPT
side is asked through the coordination channel (#164); once #206 is live, through an information request.

## Phase 3: curated imports from Claude and Duet (needs his OK, later)

A short, curated summary of durable facts Claude or Duet already know about him, sent with `chat_update_submit`
(items marked `user` only for what he said), never a transcript or a bulk copy of a provider's memory. He approves
it in the chat first; anything health or money related goes as private or restricted, as with imports.

## Standing workflow for every assistant

1. Before advising on a project, plan or goal: `memory_search` and `chat_update_list`.
2. After a chat changes a goal, decision, preference, plan, constraint or open question: offer once, then
   `chat_update_submit` with source, model, date, and `speaker` set honestly.
3. To fix an item: submit the new one with `corrects`. To remove one when he asks: `chat_update_forget`.

## Remaining blockers

- No page shows chat updates yet (#82's step 2); he can't see or delete them himself without asking an assistant.
- Private chat-update items have no read path at all; restricted ones are encrypted and unread, as intended.
- The decision log (#83) has no read tool, so provenance there can't be audited from a chat.
- Accepting an update into a memory note, Trainer or a project (#82's steps 3 and 4) is still manual.
- #206 (information requests) isn't on main yet, so the ChatGPT side of phase 2 goes through coordination messages.

## Decision for Curtis

1. **Phase 2**: run the live trial with one made-up fact on his live update tables, deleted afterwards (recommended),
   or keep it to tests only?
