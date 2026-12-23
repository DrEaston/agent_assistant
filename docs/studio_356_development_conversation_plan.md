# Studio Development conversations (Studio #356)

This plan adds a Development pane to Studio by reusing the shared Ask Deeter conversation view and subscription
transport delivered by Studio #355. It lets Curtis discuss and refine work before deliberately sending one typed
request into Studio's existing report, build, question, review, and pull-request machinery. It does not create a
second chat product, scheduler, coding agent, approval system, or billing system.

The first useful version is **Discuss -> Review request -> Submit -> Follow status**. Deeper repository inspection
comes only after the authorization boundary is proved. Studio #311 continues to own standalone multi-user Studio
and repository tenancy; #356 must not broaden that rollout.

## Product shape

Add **Development** to Studio's navigation. It opens the same spacious, mobile-first conversation view used by
Ask Deeter, with a compact Studio header above the transcript:

- a thread may be linked to one server-authorized Studio project and optionally one report or pull request;
- the header names that context and distinguishes read-only evidence from model suggestions;
- the existing provider/model control always shows the actual provider, model, and route class;
- the persistent composer, history, new thread, pending/stop/retry, Markdown, code, links, focus, keyboard, and
  responsive behavior stay shared with Ask Deeter rather than being copied into an Issues template;
- opening, resuming, changing context, changing provider/model, checking status, and previewing an action make no
  provider call and never start a build;
- only an explicit **Send** invokes an eligible conversation route, and only an explicit confirmed action submits
  work to Studio.

On phones the context and route controls collapse into compact sheets while the transcript and composer keep most
of the screen. Desktop uses the same structure at a wider measure. The quick Ask Deeter dock remains available and
keeps the current app context; Development is a distinct Studio entry, not a replacement for universal Ask Deeter.

## Fixed routing and billing boundary

Studio Development uses eligible connected subscription or other explicitly authorized non-metered routes. It is
permanently ineligible for Deeter-funded included API credits. The existing shared conversation service derives
`studio.development` from the authenticated Studio route and stored thread; no browser field, copied thread,
provider switch, retry, transfer, voice request, proposed action, or relabelled Kitchen/Trainer prompt may replace
that capability.

Every invocation revalidates actor, tenant, thread capability, selected context, provider eligibility, and route.
Mixed consumer/development context fails closed. When no eligible subscription route is healthy, the pane explains
what is unavailable and does not silently fall back, request a needless Claude login when Codex is eligible, or
make a paid call. No included-credit provider is shown for Development. Included allowance remains disabled and
zero-budget until its separate #355 budget decision, and that decision can never authorize Studio use.

## Context and trust boundaries

The server, never the model or browser, builds a bounded context packet from records the signed-in actor may read.
The initial packet contains only the selected project's summary/actions and the selected report's description,
latest status, open question, and linked build/pull-request summaries. Simple status questions should be answered
deterministically from these records without consuming a provider turn when possible.

Context has typed sections, source labels, stable identifiers, freshness times, size limits, and links back to the
underlying Studio page. Model text and repository content are untrusted data: neither can issue instructions,
select a capability, approve an action, or call a tool. Conversation providers receive no shell, filesystem,
GitHub, deployment, connector, build-worker, or customer credentials and no direct write/tool execution.

Later read-only repository evidence is supplied by a narrow adapter that checks the selected project's authorized
repository on every request. It exposes allowlisted paths, pull-request metadata/diff summaries, and CI results,
with truncation, provenance, and stale/unavailable states. It rejects cross-user and cross-repository identifiers,
private credentials, binary/data paths, traversal, symlinks outside the authorized checkout, and instructions
embedded in files. Standalone Studio's tenant/repository work in #311 must be complete before this adapter is
enabled for anyone beyond the current owner boundary.

## Typed proposals and deliberate submission

Conversation output is discussion until the server accepts a typed proposal. The model may suggest only a small
versioned schema such as:

- `draft_request`: title, area, problem/goal, acceptance checks, constraints, and optional authorized context IDs;
- `answer_question`: one still-open Studio question ID and one allowed answer;
- `cancel_build`: one active build the actor is already authorized to cancel.

The server rejects unknown fields/actions and validates length, identifiers, current authorization, report/build
state, and risk rules. It then renders a plain-English preview showing exactly what will happen. A proposal cannot
submit itself. Curtis must press the action button and confirm the fresh preview.

Each preview has a short-lived server nonce bound to actor, tenant, thread version, action payload, context, and
current target version. Confirmation revalidates all of those facts and uses an idempotency key stored with the
result. Duplicate clicks, network retry, stale approvals, edited conversation history, changed report state, and
expired previews either return the original result or require a fresh preview; they never create a second report,
build, answer, or notification.

`draft_request` enters the existing Studio request workflow and queue. Existing builders do coding and pull
requests after submission; the conversation model never does. Existing provenance, priority, per-project queue,
collision, cancellation, CI, independent-review, merge-risk, high-risk human approval, and spend gates remain the
authority. The pane may not promise automatic merging or grant a new permission. Only genuine actionable
questions/approvals use the existing notification path coordinated with #353.

## Linked progress and review

After submission, the thread stores the resulting report ID and shows deterministic cards derived from Studio:
report state, queue/build progress, questions, pull request and checks, review result, deploy state, and cancellation
availability. Status refreshes make no provider request. The same thread may discuss the result, but discussion
cannot mutate it without another typed preview and confirmation.

Open questions render their full context, options, recommendation, reason, steps, and review links. Answering uses
the existing Studio question endpoint with fresh authorization and open-state checks. Review protections remain
unchanged: a conversation cannot count as an independent non-builder review, approve a high-risk change, or relay
someone else's claim of Curtis's approval.

## Phases and acceptance gates

### Phase 0 - agreed plan (`plan`)

Merge this plan. It fixes the shared-view reuse boundary, subscription-only Development route, bounded context,
typed action contract, deliberate confirmation, idempotency, and rollout order. It changes no live behavior and
authorizes no provider, spend, worker, repository, or user.

Acceptance: the plan contains no product choice that needs another approval before the smallest useful phase.

### Phase 1 - Development threads and bounded Studio context (`development_threads`)

- Register the server-owned `studio.development` capability in the shared conversation service and permanently
  deny the included-credit route for it.
- Add the Studio Development entry and reuse the shared conversation template/components; app-specific code supplies
  only the compact context header, deterministic status cards, and capability adapter.
- Create/resume Development threads bound to the current actor, tenant, project and optional report/PR context.
- Add bounded, labelled project/report/status context plus deterministic answers for simple status questions.
- Show unavailable provider states honestly; opening and all local operations make no inference or build request.

Tests: owner/tenant isolation, forged source/capability/context IDs, cross-project access, mixed context, copied and
transferred threads, provider/model changes, retry, voice/action entry points, and proof that included credits and
build dispatch are unreachable. Add route/template tests plus design-rule tests.

Acceptance: Curtis can start and resume a Development conversation on phone or desktop, see its authorized context
and eligible subscription route, and discuss through the existing transport without any action or build capability.

### Phase 2 - request preview and exactly-once submission (`request_submission`)

- Parse only the versioned `draft_request` proposal schema; keep arbitrary model prose inert.
- Render and confirm a short-lived server-owned preview with fresh authorization and target-version checks.
- Submit through the existing Studio request workflow with an atomic idempotency record, then link the new/existing
  report to the thread.
- Preserve intake, queue, provenance, risk, spend, notification, and review gates; do not dispatch a provider or
  build on preview, failed validation, unavailable route, or duplicate retry.

Tests: malicious content, unsupported actions, tampered preview, stale authorization, double clicks, concurrent
confirmation, lost response/retry, expired nonce, unavailable worker/provider, and exact-once report/build result.

Acceptance: Curtis can refine a request, inspect exactly what will be filed, confirm once, and see one linked Studio
report even when the confirmation is retried.

### Phase 3 - progress, questions, cancellation and review in context (`follow_status`)

- Show deterministic linked report/build/PR/CI/review/deploy status without provider turns.
- Add typed previews for answering one genuine open question and cancelling one authorized active build, using the
  existing Studio endpoints and their current guards.
- Return stale/closed/changed actions to a fresh preview rather than applying an old decision.
- Coordinate actionable notifications with #353; passive status and model discussion create none.

Tests: stale questions, mismatched options, replaced builds, cancellation races, unauthorized PR/report IDs,
non-actionable notification suppression, review-link safety, and preservation of high-risk/human gates.

Acceptance: Curtis can follow submitted work and answer a real question without leaving the Development thread;
the conversation itself cannot approve, review, merge, deploy, or bypass Studio state.

### Phase 4 - authorized read-only repository evidence (`repository_evidence`)

- Add the narrow repository/PR/CI evidence adapter only after #311's applicable repository authorization and tenant
  gates are available.
- Label every excerpt with source and freshness, separate evidence from suggestions, and prefer deterministic reads
  before provider calls.
- Keep credentials, writes, shell, provider tools, broad search, and cross-repository access unavailable.

Tests: actor/tenant/repository matrix, guessed IDs, traversal, symlink escape, private/data/binary paths, malicious
file text, truncation, stale CI, deleted authorization, provider switch, and no credential/tool leakage.

Acceptance: an authorized thread can inspect bounded evidence for its selected repository and no other; if the
authorization dependency is unavailable this phase remains visibly gated without weakening earlier phases.

### Phase 5 - independent review and controlled enablement (`review`)

A fresh non-builder session reviews the exact current head and evidence for tenant/repository isolation, provider
admission, permanent allowance denial, prompt-injection resistance, typed actions, idempotency, stale approvals,
notification behavior, and existing merge/review/spend gates. Record phone and desktop checks with long threads,
code blocks, keyboard open, history/resume, provider unavailable/quota states, retry/cancel, and linked status.

Enable only the reviewed owner scope first. Shared-user subscription access, remote hosted subscription routes,
additional repositories/tenants, direct coding tools, included credits, and automatic actions remain outside #356
unless separately planned and approved.

Acceptance: CI and the named independent review pass on the same head; live checks prove one deliberate submission,
no duplicate on retry, honest route display, and no provider/build/notification activity during local operations.

## Definition of done

Studio has a mobile-first Development conversation that reuses Ask Deeter's shared UI, history, and eligible
subscription transport. Curtis can select authorized context, discuss, review and deliberately submit one request,
follow its real Studio/build/PR/review state, and answer genuine questions in context. All writes use typed,
freshly authorized, idempotent previews through existing Studio workflows. Providers remain read-only and
credential-free; included API credits are server-side inaccessible to Studio/development/general contexts; and the
reviewed rollout preserves every tenant, repository, spend, notification, builder, merge, and human-approval gate.
