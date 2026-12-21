# Transparent beta AI allowances and quota alerts

Studio #321 (Dec 20, 2026) makes Kitchen's existing AI accounting understandable to approved beta testers and
fail-closed for Curtis's aggregate beta budget. The starting policy is 5 requests per Phoenix day, 50 per calendar
month, and an estimated $10 aggregate monthly ceiling. All three settings remain configurable. Reaching any limit
stops AI before a provider call while ordinary recipe editing, planning, and shopping continue to work.

## Intake and boundaries

This is part of Kitchen's existing beta access and AI actions. The shared enforcement remains in `core/ai_usage.py`
because every paid AI edge must use the same atomic reservation; Kitchen supplies the small user-facing and Members
surfaces. Another app can reuse it by calling the same status, reserve, record, and release functions around its
provider call.

The feature uses the current provider and notification systems. It adds no model, subscription, provider, automatic
purchase, or authorization to spend beyond the configured ceiling. The established admin exemption remains, and
the aggregate beta ceiling counts only active non-admin Kitchen members whose AI access is enabled. Approved Kitchen
membership and AI enablement are separate states.

## Accounting model

One shared store owns four additive records:

- per-user policy: AI enabled, daily and monthly request limits, with 5 and 50 as the beta defaults;
- daily and monthly usage: reserved calls, completed token totals, estimated cost, and optional coarse feature key;
- one monthly beta budget ledger: completed estimated cost plus conservative outstanding reservations;
- temporary grants and audit events: period, amount, idempotency key, grantor, recipient, and timestamp.

`check()` becomes a reservation operation under the existing process lock and `BEGIN IMMEDIATE`. In one transaction
it verifies membership, AI enablement, effective daily/monthly allowances including grants, and the aggregate monthly
budget. It then reserves one request and a configurable conservative cost estimate. `record()` settles that exact
reservation to the known estimate; `release()` removes it only for a definite pre-billing failure. Missing or
uncertain settlement remains reserved, so retries and crashes fail closed instead of creating free calls. An
idempotency key prevents one logical request or one grant from being counted twice.

The budget comparison uses integer microdollars, never floating-point equality. If a model's final estimate exceeds
its reservation, settlement records the real estimate but the next request is stopped; provider metering cannot be
made perfectly pre-transactional. The conservative reservation is configurable and starts high enough that admitted
requests cannot knowingly cross $10. The page says that cost is estimated.

Phoenix calendar days and months identify quota periods. Status returns used, granted, remaining, reset time, and the
binding limit without exposing recipe text, chat, prompts, or other private content. Historical rows preserve their
window identity across resets.

## Tester experience

Near every Kitchen AI action, a compact allowance line shows daily and monthly used/remaining requests and the next
reset. Near a limit, it becomes a friendly warning. At exhaustion it names the binding daily, monthly, or shared
budget window and points to the manual alternative already available on that page. AI controls are disabled or
return the same structured message; non-AI controls remain usable.

Kitchen's beta welcome and terms use the configured defaults rather than the old 20-request wording. They distinguish
Kitchen approval from AI access and do not promise that an individual allowance overrides the shared budget.

## Owner alerts and controls

The first exhaustion for a user and quota-window identity posts one owner-only notification linking directly to that
member on `/admin/members`. Its body contains used/allowed totals, coarse feature counts when recorded, estimated cost,
and reset time. It contains no recipe, prompt, chat, or private content. Daily, monthly, and shared-budget events have
separate stable dedupe keys; repeated denied calls cannot create more alerts.

Members shows whether AI is enabled, current daily/monthly status, estimated beta spend, reset times, and editable
per-user limits. Exhaustion cards and the member row offer configurable one-tap temporary grants such as +5 and +10.
A grant applies only to the selected current exhausted period and never changes defaults unless Curtis uses the
separate permanent-limit control. Grant authorization is admin-only, CSRF-protected, atomic, audited, and idempotent.
It cannot raise the global monthly budget or admit a request that the budget would reject.

After a successful grant, the recipient gets exactly one neutral notification: “Your AI credits have been refreshed.
10 additional AI credits are available.” The amount is the actual grant; remaining credits and reset may follow.
Curtis's identity appears only in the internal audit row.

## Implementation phases

1. **Atomic allowances and budget.** Extend `core/ai_usage.py` with enabled state, daily/monthly policies, windowed
   grants, integer-cost budget reservations, settlement, idempotency, and status queries. Preserve admin exemption and
   compatibility for existing callers. Test simultaneous requests, every cap, resets, retry/release behavior, and
   uncertain estimates.
2. **Quota messages and alerts.** Add stable owner-only exhaustion alerts and coarse feature accounting. Thread
   feature/idempotency context through each Kitchen AI edge and return consistent manual-work messages. Test alert
   deduplication, privacy, ownership, and that every provider call is behind a reservation.
3. **Tester visibility.** Add the compact allowance/reset presentation to Kitchen AI surfaces and update beta
   welcome/terms wording. Test enabled/disabled, near-limit, exhausted, budget-bound, and manual-only states, plus
   design rules.
4. **Members controls and temporary credits.** Add AI enablement, daily/monthly configuration, status, one-tap
   current-window grants, audit history, and recipient notification. Test authorization, CSRF, idempotency, neutral
   wording, actual grant amount, and continued global-budget enforcement.
5. **End-to-end hardening.** Exercise the synthetic beta journey with concurrent calls, daily/monthly resets,
   exhaustion and grant alerts, provider failures, owner exemption, non-beta exclusion, and all Kitchen AI entry
   points. Confirm no metering bypass and document the live checks.

All phases may ship in one implementation pull request after this plan is merged; they are ordered checkpoints, not
new approval gates.

## Definition of done

An approved tester can see requests used and remaining before invoking AI, understands the reset and manual path,
and cannot cause an admitted call beyond their daily/monthly allowance or the configured aggregate beta budget.
Curtis gets one private actionable alert per exhausted window, can grant temporary credits in one tap with an audit
trail, and the recipient gets one neutral confirmation. Concurrent calls, retries, resets, grants, exemptions, and
every Kitchen provider edge have automated regression coverage.
