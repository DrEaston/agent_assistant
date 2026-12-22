# Subscription-first read-only conversations (Studio #349)

This is the implementation plan for a small owner-only pilot. It does not connect an account, copy a provider
session, enable a paid API, change production UI, or let a model build, merge, deploy, browse private data, or run
tools. Those remain separate gates. The pilot extends Studio's existing question helper and is designed as shared
conversation infrastructure, not another chat product.

## Recommendation and intake

This is part of something Studio already does: explain a question and help Curtis answer it. Put the first surface
in `apps/issues/`, but put provider-neutral conversation policy and state in `core/` so another Dieter app can supply
its own read-only context later. Keep the local worker transport separate from the build scheduler: a conversation
request is never a chat build and cannot enter `core/chat/builds.py`.

Start with a deterministic explanation and a fake provider, then prove a local ChatGPT/Codex subscription route on
Curtis's PC. OpenAI documents ChatGPT-plan requests for eligible open-source, locally hosted applications. Dieter's
remotely hosted/commercial use is not automatically eligible, so production must remain unavailable unless OpenAI
approves that use or the entire inference request stays in the approved local-host boundary. Add Claude Code only
after a documented, unmodified, user-authenticated invocation can meet the same read-only boundary. Mark Antigravity
unverified until its account-login CLI path and product-use terms are demonstrated; its API-key path is separately
metered and is not a subscription fallback.

Another app reuses this by registering a scoped context builder and an allowed deterministic intent; it does not
gain access to Studio records, provider credentials, or build tools.

## What exists and what must stay separate

- `apps/issues/templates/studio_questions.html` calls `window.dieterAsk.ask`, which opens the ordinary dock
  conversation. The first click itself does not send inference, but a follow-up uses `/api/dieter/action` and the
  existing Anthropic Messages API connector. The new opt-in route must not use that endpoint.
- Opening the ordinary dock may call `/api/dieter/warm`; pilot open, provider selection, retry, and unavailable
  states must never warm or prime a metered model.
- `core/chat/routes.py` and `core/chat/builds.py` are action/build infrastructure. They are explicitly out of the
  Q&A request path.
- `scripts/codex_build_worker.py` proves the useful local pattern: app-server over stdio, a worker lease, bounded
  turns, and removal of `OPENAI_API_KEY`. Its current build process deliberately permits tools and network access,
  so it must not be reused as-is. The conversation worker needs its own command, policy, and claim type.
- Conversation text and bounded context belong to the signed-in owner and remain server-side Dieter state. Provider
  credentials remain local to the official client or approved OAuth host and are never uploaded, logged, stored in
  SQLite, or included in worker payloads.

## Eligibility findings checked December 21, 2026

| Provider route | Current finding | Pilot status |
| --- | --- | --- |
| ChatGPT plan through Sign in with ChatGPT / Codex app-server | OpenAI documents plan-backed Responses requests for eligible Plus/Pro users in participating open-source and locally hosted apps. Remotely hosted or paid apps must use its interest/approval path. A model catalog is not entitlement evidence; one successful turn proves only that turn. Requests are streamed with `store: false`, carry their own bounded history, and cannot use hosted connectors, computer use, file search, Code Interpreter, or `tool_search`. | First real candidate, local-only and opt-in; unavailable until OAuth/host eligibility and a successful bounded turn are recorded. |
| Claude Code | Anthropic permits an unmodified Claude Code binary in products under its stated terms, with each user authenticating using their own subscription/API/provider credential. Hosted product use is subject to commercial terms; this documentation does not by itself prove that Curtis's subscription can back Dieter's unattended remote Q&A. | Adapter-shaped placeholder; no real pilot until the exact official invocation, auth boundary, and terms are verified. |
| Antigravity CLI | Google documents account-authenticated CLI/headless operation and subscription credit pools, while API-key use is pay-as-you-go. The reviewed material does not yet establish an approved embedded transport with a no-tools read-only contract or observable no-overage guarantee. | Unverified; do not invoke or offer as available. |
| Local inference | No subscription or incremental provider bill, but no approved local model/quality target is part of this report. | Later adapter; not required for the pilot. |

Sources: [OpenAI quickstart](https://developers.openai.com/siwc/quickstart),
[open-source plan usage](https://developers.openai.com/siwc/token-sharing-open-source),
[Codex app-server](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server),
[preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations),
[Claude Code legal and compliance](https://code.claude.com/docs/en/legal-and-compliance),
[Antigravity headless CLI](https://antigravity.google/docs/cli/headless/), and
[Antigravity pricing](https://antigravity.google/pricing/).

## Shared contract and fail-closed rules

The shared service accepts an authenticated actor, app-owned scope, bounded context, a provider choice, and one of
two intents: deterministic explanation or conversational answer. It returns display-safe status containing:

- requested provider, actual provider and actual model;
- `subscription_included`, `unverified`, `unavailable`, `quota_exhausted`, `cancelled`, or `failed` billing/status;
- response state, latency, input/output usage when the provider reports it, allowance/reset information when
  documented, and the evidence/freshness behind the billing label;
- a short user-facing reason when the requested provider was not used. There is no silent fallback.

The server owns a short-lived conversation ID bound to owner, source app, and source record. It keeps at most eight
messages, 12,000 input characters, one in-flight request, one retry, and a five-minute idle lifetime for the pilot.
Provider switching keeps only that same bounded, redacted context and records a visible switch marker. Expiry starts
a new conversation; it never revives provider-side state.

No provider request is allowed unless its registered capability says `incremental_cost=none`, its evidence is
current, and its worker is healthy. Unknown eligibility, missing allowance, possible paid overage, a missing worker,
quota expiry, timeout, or provider error produces an honest unavailable state. Open, retry, provider switch, and
status polling are local operations and never call a model.

The inference process receives only question text, Curtis's selected answer options, the report title, and the
explicit plain-English context already displayed on the question card. It receives no memories, attachments,
restricted Trainer/Strava data, other report history, credentials, filesystem, repository, shell, network tool,
MCP, connector, build, PR, merge, deploy, or write capability. The worker may contact only the selected provider's
official inference endpoint through the official client. Enforcement lives in process/tool configuration and server
admission checks, not only in prompts.

## Phases and acceptance gates

### Phase 0 — plan and eligibility boundary (`eligibility_plan`)

This document is the deliverable. It maps the current Explain path, records what provider documentation does and
does not authorize, fixes the fail-closed boundary, and sequences implementation. It makes no live account or
production change.

### Phase 1 — read-only conversation kernel (`readonly_kernel`)

- Add provider-neutral request/result/capability types, bounded server-side state, deterministic explanations, and
  a fake provider. Put app context behind a narrow callback so other apps can reuse the kernel.
- Add a distinct conversation queue/lease with no import or call to the build scheduler. Admission rejects every
  write/action/tool capability and every provider without fresh no-incremental-cost evidence.
- Record only operational metadata needed for the visible status and acceptance measurements. Do not log prompt or
  answer text in worker logs.
- Tests cover owner/source binding, cross-user and cross-app isolation, expiry, caps, concurrency, cancellation,
  retry, provider switch, forged/stale worker responses, quota/overage, and proof that build and connector action
  functions are never called.

Acceptance: synthetic multi-turn conversations work entirely with fake/deterministic providers, and all unsafe or
uncertain cases fail closed without a provider request.

### Phase 2 — local ChatGPT/Codex transport (`local_codex_pilot`)

- Add a standard-library local conversation worker using a separate worker identity and lease. Use the supported
  OAuth/app-server route only after the local host is eligible; never read or upload Codex auth files directly.
- Configure app-server for Responses with `store: false`, streaming, explicit bounded input history, no continuation
  IDs, no tools, no shell, no MCP, no workspace, and no inherited API key. Allowlist only the official inference
  endpoint. Treat `model/list` as a catalog, not allowance or entitlement.
- Add a local opt-in verification command that performs one synthetic question, reports actual model, latency and
  returned usage/allowance evidence, and stops if no-incremental-billing cannot be established. It changes no cloud
  secret or account setting.
- Tests use a fake app-server transcript for success, timeout, malformed events, interruption, quota exhaustion,
  possible overage, model mismatch, and process cleanup. The real account check is bounded to one authorized turn
  and its result is recorded on the Studio report, not in the public repository.

Acceptance: one eligible local subscription turn completes with no exposed tool and no observed incremental API
billing, or the provider remains visibly unavailable with the exact verification limit.

### Phase 3 — owner-only Studio surface (`studio_pilot`)

- Replace the question card's pilot opt-in action with an in-place panel. Keep ordinary dock chat unchanged for
  nonpilot users. The panel shows provider, actual model, billing source/evidence, availability/allowance, response
  state, and bounded follow-ups. Provider selection lists unavailable and unverified choices honestly.
- The initial explanation is deterministic where the card already contains enough information. Only explicit Send
  invokes the selected eligible worker. Open, close, select, retry setup, and quota refresh do not invoke inference.
- Preserve the card's existing answer and attachment forms. Conversation answers cannot submit the Studio answer or
  perform any other write.
- Tests cover owner-only opt-in, mobile content, no warm/prime request, no paid connector fallback, provider status,
  context preservation, and all mocked failure/overage cases. Run `tests/test_design_rules.py` with template work.

Acceptance: Curtis can open a real or synthetic Studio question, see an immediate explanation, hold a bounded
multi-turn read-only conversation through the verified local provider when online, switch to an honestly labelled
second choice, and still answer the original question only through its existing form.

### Phase 4 — second provider and independent acceptance (`second_provider_acceptance`)

- Implement a second real adapter only if its official, unmodified user-authenticated route passes the same terms,
  local credential, no-tools, no-overage and observability gates. Otherwise keep it unavailable/unverified; a fake
  adapter does not satisfy this phase's second-provider goal.
- Measure median and worst observed latency, returned token/allowance data, cancellation behavior, and billing
  evidence for bounded synthetic and real-subscription checks. Keep private account results out of the repository.
- For the owner-local, read-only pilot only, have a fresh non-builder session review the exact implementation against
  the isolation and no-action suite before acceptance. A Codex-built implementation may be reviewed by a different
  Codex session; do not add spend or change authentication or eligibility to obtain provider diversity. Wider hosted
  rollout still needs its own independent gate, where provider diversity is preferred, plus every named security and
  owner-approval gate. Document verification limits and a small next roadmap: app context registration, local
  inference, approved hosted OAuth, retention controls, and explicit action handoff as separate future work.

Acceptance: the first route has independent acceptance; a second route is either verified and selectable or clearly
recorded as blocked with no simulated availability. Wider apps, remote hosting, commercial launch, provider account
changes, and action-taking each remain separate Studio decisions.

## Definition of done

The owner-only Studio pilot gives deterministic help without inference when possible and a bounded multi-turn answer
through at least one verified subscription-included local route. Every screen identifies the actual model, evidence
and billing source; uncertain routes fail closed. Provider switching does not create builds or widen data scope, and
tests prove that conversation events cannot invoke paid API fallback, tools, writes, builds, PRs or deploys. A second
provider is real and verified or visibly unavailable, never faked.
