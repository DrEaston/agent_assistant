# Fast, hard-capped Ask Deeter API route (Studio #381)

## Outcome and boundary

Everyday Kitchen and Trainer conversations should use a small API model directly from Cloud Run, so they work
quickly when the laptop companion is asleep. The existing subscription companion remains available for heavier
owner conversations and Studio builds continue to use their existing workers. This work reuses the conversation
surface and fail-closed allowance kernel from Studio #355; it does not create another billing ledger.

The first live rollout retains the already approved **$1 aggregate monthly pilot ceiling**. There is no automatic
top-up or fallback to another paid route. No phase may create a provider account, credential, cloud resource, or
higher limit without Curtis's separate approval.

## Safety contract

- Only server-derived `kitchen.assistance` and `trainer.assistance` capabilities are eligible. General chat,
  Studio, development, builds, copied threads, forged request fields, tools, and mixed-context threads are denied.
- Before a provider call, one transaction reserves the request's conservative worst-case token cost against both
  the actor's allowance and the $1 aggregate monthly ceiling. The reservation is settled exactly once from
  provider-reported usage. Timeout, ambiguous failure, cancellation, duplicate delivery, and process loss remain
  charged at the reservation until safely reconciled.
- Input and output tokens, request rate, and concurrent turns are bounded server-side. The selected model and its
  maximum possible request cost must fit inside the remaining reservation. No client-supplied model name is trusted.
- An exhausted or unavailable route stops cleanly before the provider call and explains the binding limit and
  reset. It never silently uses subscription capacity or another paid model.
- Application accounting limits normal use, but it cannot contain a stolen provider credential. A live pilot also
  requires the strongest provider-side hard limit available, a restricted credential, billing alerts, and a tested
  kill switch. If the chosen provider offers alerts but no true hard project/key cap, the route stays disabled until
  Curtis explicitly accepts that residual risk or chooses a provider that can enforce it.
- Logs and usage rows contain actor/tenant identifiers, route/model, token counts, estimated cost, timing, outcome,
  and reservation identity, never prompts, replies, credentials, or private app context.

## Provider decision packet

Before implementation is bound to a vendor, compare the current small-model candidates using official pricing and
limit documentation plus a no-spend mocked adapter. The packet must state:

1. model and region availability from Cloud Run;
2. input/output price and the conservative maximum cost per bounded turn;
3. provider-side hard budget, prepaid-credit, auto-recharge, project/key restriction, and alert behavior;
4. latency evidence for short Kitchen and Trainer prompts, including cold and warm requests;
5. returned usage fields, timeout/cancellation semantics, data-retention terms, and credential blast radius; and
6. expected turns under the $1 ceiling and the exact disable/rotation procedure.

Recommend the cheapest candidate that meets the safety contract and the 1–3 second target; price alone cannot win
if the provider cannot stop charges at the approved ceiling. Curtis chooses the provider/model and approves any
external account steps in one Studio question before credentials or live calls are introduced.

## Phases

### 1. Plan and provider packet (`plan`)

Merge this boundary and produce the current provider comparison. Keep production disabled and cost at zero. Ask the
single provider/model decision only after the comparison can explain the hard-cap tradeoff.

Acceptance: the implementation boundary, residual billing risk, recommendation, external steps, and rollback are
clear enough for a phone decision; no provider has been called.

### 2. Provider adapter and capped admission (`provider_adapter`)

Add one narrow adapter behind the existing included-provider interface. Server configuration owns the provider,
model, token bounds, pricing version, monthly ceiling, and capability allowlist. Extend the existing reservation
ledger only where needed for dollar/token reconciliation; do not fork it. Keep production disabled by default.

Test per-user and aggregate exhaustion, simultaneous last-dollar requests, token bounds, price rounding, duplicate
settlement, timeout, cancellation, malformed/missing usage, provider mismatch, credential absence, and every
ineligible or forged capability. No test makes a network call.

Acceptance: deterministic tests prove no admitted request can knowingly exceed either application ceiling and every
uncertain outcome fails closed.

### 3. Everyday default routing (`default_routing`)

Make the included API route the server-selected default for new eligible Kitchen and Trainer threads when it is
configured, healthy, and funded. Existing threads retain their recorded route. Owner-only heavy/development paths
and Studio builds retain their subscription/worker routes. If the API route is disabled, exhausted, or unhealthy,
show that state; do not silently fall back to paid or laptop-backed inference.

Supply bounded, tenant-authorized Kitchen or Trainer page context through each app's existing registration point.
The model gets no provider tools or direct writes; Dieter actions continue through their separate preview and
authorization path.

Acceptance: mocked owner and non-owner journeys answer through the API without a companion, while tenant isolation,
app context, route separation, and unavailable behavior pass regression tests.

### 4. Allowance and model visibility (`visibility`)

On the existing conversation view, show the actual model/route, remaining personal allowance, aggregate pilot state,
reset time, and a plain exhaustion/unavailable message. Reuse shared design-system components and do not expose one
user's usage to another. The display is informational; browser fields cannot alter admission.

Acceptance: mobile and desktop tests cover ready, near-limit, exhausted, disabled, provider-failure, and unknown-
usage states, plus accessibility and design rules.

### 5. Guarded $1 live pilot (`live_pilot`)

After Curtis chooses the provider/model and completes the explicitly listed external setup, provision the restricted
credential and provider-side cap before enabling the owner pilot. Start with the smallest token/output bounds that
answer ordinary Kitchen and Trainer questions. Verify warm and cold latency, reservation and settlement values,
exhaustion, reset, kill switch, provider billing, and laptop-off behavior. Then add one approved non-owner test
identity without changing the aggregate ceiling.

Acceptance: signed-in owner and non-owner checks succeed in 1–3 seconds where achievable; forced exhaustion stops
before another call; provider and Dieter totals reconcile; no unexpected spend appears. Record any latency miss
honestly rather than widening cost or safety bounds.

### 6. Independent review and companion simplification (`review_retire`)

A fresh non-builder session reviews the exact deployed head and evidence for tenant/context isolation, default-route
selection, reservation atomicity, provider billing failure modes, credential containment, action boundaries, and
rollback. After the pilot is stable, document which companion duties remain. Retire only the everyday Kitchen and
Trainer dependency; keep the subscription path and Studio workers until their separate users are demonstrably
replaced.

Acceptance: CI, independent review, live latency/cap/failure evidence, deploy health, and recent-error checks pass;
the supported and retained routes are documented. The report is done only then.

## Reuse

Another consumer app can use this route by registering a bounded assistance capability and context builder, then
receiving explicit allowlist and budget approval; it does not add provider code or a second ledger.

