# Subscription-first Ask Deeter conversations (Studio #355)

This plan extends the verified, owner-only foundation from Studio #349 into the shared Ask Deeter conversation
surface. It does not enable provider spending, add credentials, broaden the local subscription pilot, or implement
Studio Development (#356). It preserves #349's isolation and fail-closed provider rules while making the UI and
transport reusable by Studio Development and consumer apps.

## Product boundary and recommendation

Build one shared, mobile-first conversation view in `core/chat/`, entered from the existing dock and registered by
each app with a narrow context/capability policy. Start with eligible subscription-backed routes. Later, add a
separate included-API route only for explicitly allowlisted consumer capabilities; initially those are Kitchen
assistance and Trainer assistance. Studio, development, builds, code inspection, general Ask Deeter, and every
unregistered scope are denied that allowance server-side.

This belongs in shared core because the transcript, provider selection, history, composer, and transport are the
same across apps. Each app supplies only bounded read-only context and separately authorized existing actions.
Studio #356 reuses the view with project/report context and explicit action previews; it does not fork the chat UI
or gain access to included API credits.

## Invariants

- Opening, warming, typing, status checks, model changes, cancellation, and unavailable/quota errors make no paid
  request. Only an explicit Send may invoke an admitted provider route.
- The server binds every thread and turn to the signed-in actor, tenant, source app, capability, and allowed context.
  It revalidates that binding at send, retry, model switch, transfer, voice/action entry, and provider invocation.
- Provider/model choices come from fresh verified capabilities. The UI shows requested and actual provider/model,
  route, status, and only allowance/usage telemetry the provider actually supplies. There are no arbitrary model
  IDs, invented quota values, silent fallback, or automatic paid fallback.
- Subscription credentials stay in the approved local/official client boundary. Deeter does not copy consumer
  tokens, share subscriptions, or treat a model catalog as entitlement evidence.
- Models receive bounded authorized read-only context and no provider-side tools or writes. Existing Deeter actions
  remain a separate, explicit authorization path with a visible preview; unsupported actions are not implied.
- Context carried across provider switches is bounded, redacted, visible as a switch, and remains Deeter-owned.
  Mixed app/development context cannot enter an included-credit request.
- Text remains the baseline. Existing voice affordances may submit only through the same admission checks and must
  state their billing route; there is no automatic transcription or background inference.

## Shared contracts

An app registers a stable capability such as `kitchen.assistance`, its bounded context builder, allowed read-only
sources, action-preview policy, retention policy, and eligible route classes. Requests never accept these values as
authority from the browser. The server derives them from the authenticated route and thread record.

Provider capabilities identify verified models, host boundary, authentication class, incremental-cost class,
evidence freshness, health, concurrency, cancellation, and observable allowance fields. Admission returns an honest
unavailable reason when any required fact is missing. A provider response records the actual route/model and
reported usage without storing credentials or provider continuation state.

Threads have bounded message count, input/output size, lifetime, one in-flight turn, and a version used for atomic
updates. History/resume and new-thread operations remain tenant- and capability-bound. Markdown is rendered through
a strict allowlist; code is inert text and links use safe schemes with clear external navigation.

## Included API allowance boundary

The allowance is a distinct provider route, not a fallback property of ordinary chat. Its server configuration has
a default-empty capability allowlist and a disabled/zero incremental-budget default. The first possible allowlist is
`kitchen.assistance` and `trainer.assistance`; adding another consumer capability requires deliberate configuration,
authorization, and tests. Development and code/build capabilities are permanently ineligible for this consumer
allowance class even if a page, request body, copied thread, retry, voice request, or proposed tool call claims a
consumer label.

Before any real spend, present Curtis with a concrete per-user allowance, aggregate dollar/token ceiling, reset
cadence, cheapest suitable approved model, and rollout population for explicit approval. After approval, reserve the
worst-case cost atomically before invocation, enforce per-user and aggregate ceilings plus rate/concurrency/abuse
limits, and reconcile actual reported usage exactly once. Timeout, retry, cancellation, duplicate delivery, worker
crash, and missing usage fail closed without releasing a reservation unsafely or creating an overage. There is no
top-up, end-user charge, or subscriber failover unless the user explicitly opts in and the capability is eligible.

## Phases and acceptance gates

### Phase 0 — plan and boundaries (`plan`)

This document fixes ownership, sequencing, subscription and allowance boundaries, and the reuse contract for #356.
It changes no live behavior, account, credential, or budget.

### Phase 1 — shared conversation view and thread API (`shared_view`)

- Extract a reusable mobile-first full conversation route/view from the dock entry. It works even when Studio has no
  pending question and retains current app context without sending inference on open.
- Add a spacious transcript, persistent multiline composer, send/stop, safe Markdown/code/link rendering, provider
  and model status, new/resume thread, pending/cancel/retry states, keyboard/focus/scroll behavior, and responsive
  desktop layout. Keep voice only where it can use the same guarded path.
- Store bounded Deeter-owned thread history and capability binding. Keep existing dock actions working through their
  explicit path; do not route chat through `/api/dieter/warm`, the legacy metered connector, or build jobs.
- Test owner/tenant/app isolation, forged bindings, no-question entry, long/code conversations, focus/keyboard and
  accessibility behavior, safe rendering, retention caps, and proof that open/type/model/status operations invoke no
  provider. Run design-rule tests and check phone and desktop layouts.

Acceptance: the shared view works with deterministic/fake responses and honest unavailable providers, costs
nothing to open or operate locally, and exposes a narrow registration point that #356 can reuse.

### Phase 2 — subscription provider and model selection (`subscription_routes`)

- Generalize #349's verified capability/admission contract for registered app contexts. Integrate only routes whose
  official client, host eligibility, authenticated user, actual supported models, and no-incremental-cost evidence
  pass the existing gates. Keep Claude Code, Antigravity, and future local routes visibly unavailable until proven.
- Preserve bounded context when switching providers and record the actual provider/model and observable status.
  Cancellation stops display/work where the transport supports it; otherwise mark the pending turn honestly and
  discard stale completion safely.
- Keep app context and action previews separate. Test quota, model mismatch, stale eligibility, concurrency,
  cancellation, retry, malformed responses, unavailable workers, attempted tools/writes, and no paid fallback.

Acceptance: an eligible bounded owner turn and follow-up work through at least one verified subscription route, or
the route fails closed with a precise reason. The acceptance record says which routes work, which are gated, and
which telemetry is genuinely observable.

### Phase 3 — Kitchen/Trainer included-allowance kernel (`included_allowance`)

- Add the disabled allowance route, server-owned capability allowlist, atomic reserve/reconcile ledger, hard
  per-user and aggregate ceilings, bounded input/output, rate/concurrency/abuse controls, and cheapest-approved-model
  policy. Do not enable a real provider or nonzero budget.
- Test allowed Kitchen/Trainer capabilities and default denial for Studio, development, builds, code, general chat,
  other apps, forged pages/bodies, relabelled prompts, mixed-context threads, transfer, model switch, retry,
  voice/action/tool subpaths, concurrent requests, duplicate reconciliation, timeout and failure.

Acceptance: mocks prove the accounting and scope boundary, while production remains disabled with zero incremental
budget. No real included request can run.

### Phase 4 — budget decision and guarded pilot (`included_pilot`)

- Present the concrete allowance, aggregate maximum, reset cadence, approved model, expected worst-case cost, and
  rollback/disable control as a Studio question. Stop until Curtis explicitly approves money.
- After approval, configure the smallest owner pilot without changing other route classes. Verify live reservations,
  reconciliation, exhaustion, reset, status display, and that Studio/development/general contexts still fail closed.

Acceptance: either the route remains disabled awaiting approval, or the approved capped pilot stops exactly at its
hard limits with no automatic top-up or overage.

### Phase 5 — independent review and rollout record (`review`)

A fresh non-builder session reviews the exact current head and evidence for end-to-end route selection, tenant/data
isolation, capability derivation, action boundary, quota atomicity, and billing failure modes. Record phone/desktop,
long-thread, keyboard, provider, quota, and owner acceptance results. Wider users, remote/commercial subscription
hosting, new consumer allowance scopes, and #356 rollout remain separate gates.

Acceptance: CI and the named independent review pass; supported, gated, and unverified routes are documented without
claiming a public rollout.

## Definition of done

Ask Deeter opens from every signed-in app into one reusable conversation experience without a pending Studio
question or background charge. Eligible subscription routes show their real provider/model and fail closed when
uncertain. Kitchen and Trainer may use an explicitly chosen, hard-capped included route only after separate budget
approval; all other scopes default deny, and Studio/development/build/code work can never consume that allowance.
Studio #356 can reuse the same view and transport with its own context and explicit actions rather than duplicating
the product.
