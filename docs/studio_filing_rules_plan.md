# Studio filing rules enforced by Dieter

Studio report #139, Dec 10, 2026.

Dieter currently tells assistants how to avoid duplicate reports, order overlapping work, preserve notes for a
running build, continue a multi-phase plan, and ask Curtis before sensitive work. Those instructions are useful,
but they are not a reliable boundary: every caller has to remember and interpret them. This plan moves the rules
into the Studio connector and the build dispatcher, so Claude, ChatGPT, Codex, and laptop sessions get the same
result.

**Intake:** this is shared build-system behavior used by every assistant. It belongs in the existing Studio store
and connector (`apps/issues/`) plus the shared build dispatcher (`core/chat/`), with the connector layers kept thin.
It needs a plan because it changes both how work is filed and whether a build may start. It does not change a page's
appearance.

## Invariants

- Existing reports and notes remain readable; database changes are additive.
- A connector result explains what Dieter decided, including matches, ordering, deferral, or required approval.
- Dieter enforces the rule before changing state or dispatching a build. Prompt text remains guidance, not the
  enforcement point.
- A relayed request from an assistant is never treated as Curtis's approval.
- Existing running work is not cancelled, restarted, or reordered by a note.
- Manual reports Curtis files in Studio continue to be accepted. Duplicate enforcement applies to assistant-facing
  `studio_request_change`, where accidental duplication has occurred.

## 1. One intake service for assistant-filed work

Add an `apps/issues/intake.py` service used by `studio_request_change`, rather than putting policy in the connector
argument handler. It receives the proposed title, detail, area, source, and the explicit override fields below, then
performs one transaction that either adds to an existing report or creates a fully classified new report.

### Duplicate decision

Before creating a report, compare its normalized title and detail with all active reports. Reuse the matcher built
for Studio #130 if it is still the production matcher; expose it as a shared store/service function rather than
copying its scoring rules.

- No likely match: continue creating the report.
- Likely match: create nothing and return the candidate reports with id, title, area, status, and a short reason for
  the match.
- `add_to=<report id>`: verify that the id is one of the active candidates, append the proposed request as one note,
  and return that it was merged into the existing report.
- `new_anyway=<one-line reason>`: create the report and store the reason as structured intake metadata and in its
  history. Empty or whitespace-only reasons are rejected.

The response must make the next valid calls unambiguous; a model should not have to infer argument names from an
error string. Keep matching conservative enough that a possible false positive asks for the explicit override
rather than silently merging two reports.

### Order (changed by Studio #167)

The first version set every new report's `after` to all active reports in its area. On Dec 11 that made each new
Assistant request wait for every unfinished Assistant report, including work blocked on a GPU or on Curtis, so
nothing could reach an idle worker. Being in the same area is not a dependency: the dispatcher already refuses to run
two builds in one area (its area check and file claims), and that is where collision safety stays.

Now a new report goes after another only when the filer names a concrete prerequisite with `after`. The response
lists the active reports in the same area as `same_area`, for information. `parallel_ok` is still accepted and stored
as an explanation; it bypasses nothing.

Matching (also #167) compares what each request asks for: it drops the request template (the "Sent by" line and
section headings), leaves out a templated request's Details section (where assistants repeat the same constraints on
every request), and ignores common English words. Titles are still compared in full.

### Approval class

`needs_ok` accepts `money`, `delete`, or `looks` (one or more values). Store these as pending approval requirements
on the report; do not dispatch a build while any remain pending. Dieter creates one standalone Studio question for
each requirement, with the report context and explicit choices. Only Curtis's recorded answer can satisfy it.
Connector calls, report notes, ChatGPT messages, and Claude messages cannot set the approval timestamp or approver.

Update both the normal Studio connector and any ChatGPT/Claude wrapper schemas from the same tool definition so the
arguments and result shape cannot drift.

Tests include: Studio #139 duplicate rejection; `add_to`; reason-required `new_anyway`; automatic `after` ordering;
reason-required `parallel_ok`; collision safety still winning; all three approval classes; and a relayed message
failing to approve.

## 2. Notes are append-only input to the next build

Put the rule in the report status/note service used by `studio_set_status` and every other note path.

When a report has a build in `starting` or `working`:

- save the note with the current build id and a `deliver_after_build` marker;
- do not change the report to a dispatchable status;
- do not invoke the restart, continuation, or handoff path;
- return `saved_for_next_build: true` and the plain-language result “saved for the next build.”

The current build keeps the immutable input snapshot it started with. The next build's report payload includes the
deferred notes in order and marks them delivered when that build is created. A build that fails or is stopped still
does not cause the note itself to start another build; the ordinary scheduler decides what runs next.

Route UI notes, connector notes, question answers, and internal status updates through the same service, with an
explicit internal transition API for the worker so its own lifecycle writes are not mistaken for user notes.

Tests cover a note during `starting`, a note during `working`, multiple ordered notes, a stopped current build, and
the next build receiving each note exactly once without a restart call.

## 3. Approval becomes a dispatcher gate

All starts—Always on, Start now, Chat builds, answered questions, Claude cloud runs, and the Codex laptop worker—use
one eligibility result. Add `pending_approval` to that result beside existing question, dependency, capability, and
collision blockers. A direct runner entry point must re-check eligibility immediately before claiming the work, so
a caller cannot bypass the picker.

When approval is pending, create or reuse (never duplicate) the Studio question and return the blocker. When Curtis
answers yes, record requirement, answer, question id, approver, and timestamp; a no answer keeps the report blocked
and records why. The report becomes eligible automatically only after every required class is approved.

Tests exercise every dispatch entry point against the same pending report, then prove a recorded Curtis approval
unblocks it and an assistant-authored equivalent does not.

## 4. A build can complete several plan phases

Replace text-only “next phase” detection with structured build continuation.

- Add a report plan-progress record: ordered phase keys/titles, current state, and the build id that started and
  completed each phase. Plans without structured phase metadata still work through a conservative fallback, but new
  plans record their phases when merged or when the first implementation build reads them.
- Include remaining phases in the build input and require `.dieter-reply.json` to return `phases_completed` and
  `next_phase` for plan-backed work. Validate phase keys against the report's stored plan.
- After each completed phase, the runner records it immediately. If the same session has capacity and no real
  decision, approval, dependency, collision, failing test, or usage limit blocks it, its prompt says to continue
  into the next phase on the same branch and pull request.
- Finishing a phase is progress, not a terminal reply. The session ends only when the report is complete or a real
  blocker is present. The hard caps that protect subscription usage still win.
- Now reads the phase records and can state, for example, “2 of 4 phases completed in this build.” This plan adds
  the data and existing-status text only; it does not redesign Now.

Update `docs/build_prompt.md`, the generated Claude/Codex prompt, reply validation, cloud runner, and laptop worker
to share the same continuation contract. Do not rely on prose such as “ready for phase 2” to decide whether to
launch a fresh build.

Tests cover two phases completed in one build, progress surviving a stopped build, a genuine question stopping the
session, approval blocking the next phase, no second pull request, and Now's phase summary.

## Build order

The implementation should proceed in this order on one report branch and one pull request per build session:

1. Add the shared intake service, duplicate/override behavior, automatic ordering, and approval storage.
2. Add deferred-note semantics and route every note path through them.
3. Add the common dispatcher approval gate across cloud, Chat, and laptop entry points.
4. Add structured plan phases, same-session continuation, reply validation, and Now's status text.
5. Run the complete suite and the Studio #139 regression group; exercise the live connector after deploy with a
   harmless duplicate candidate, then verify it created no report and cleanly reports the match.

The build should continue from one item to the next while it has capacity. It stops only for a real blocker listed
above, not merely because an item ended. Each implementation build updates the phase record so a later runner can
resume without rereading history to guess what is complete.

## Regression record and live check

The implementation pull request adds `test_studio_139_...` tests for each promised behavior and one Studio #139 row
in the report's `tests/studio_reports/NNN.json` file listing those tests. The final live check uses the connector without leaving test
reports behind: submit text that deliberately matches report #139, confirm the response names #139 and creates
nothing, confirm its order/approval fields are present, and check recent errors. Destructive and money approval are
verified by automated tests only; the live check must not delete data or spend money.

## Decisions

None. Curtis already specified the override names, approval classes, no page redesign, and the requirement that
phases continue in the same session. Implementation can begin after this plan merges.
