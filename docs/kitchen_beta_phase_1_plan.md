# Kitchen closed-beta enforcement (Studio #292)

This plan delivers the application work needed before the first invited Kitchen beta user. It stays inside the
existing invite-only Kitchen model: no public registration, real invitations, owner-data changes, cloud changes,
new paid services, automatic deletion, or Play Store work. Studio #236 remains the umbrella product plan; this
report owns the concrete Kitchen beta behavior below. Studio #285 owns the shared global AI guardrail, so this work
uses that boundary and does not create a competing meter.

## Placement and reusable boundary

Kitchen-specific routes, pages, and export/removal behavior belong in `apps/kitchen/`. Per-user AI admission stays
in the existing shared `core/ai_usage.py`, where every provider call can use it. Invitation and membership checks
continue through the existing shared invitation boundary. Another invited app can reuse the AI gate by setting an
active app membership and can follow Kitchen's scoped export/removal-request pattern with its own data inventory.

## Invariants

1. An active non-owner Kitchen member has a default allowance of 20 admitted AI requests per Phoenix calendar day,
   unless `ai_user_limits` contains an explicit value. The check and reservation happen atomically before a provider
   call; a denial records no usage and sends nothing to the provider.
2. Every Kitchen AI entry point returns the same friendly capped response. Owner behavior is unchanged. The shared
   non-owner cap from Studio #285 remains an additional ceiling and fails closed when it is not configured.
3. An invited Kitchen-only user sees only Kitchen navigation and data owned by them or deliberately shared with
   them. Direct object IDs, empty states, exports, and removal requests repeat the same server-side ownership check.
4. Accepting an invite that still needs consent lands on the existing Kitchen welcome page. After consent, a cook
   with no recipes lands on a useful empty cookbook with working actions to add a recipe or import one. No owner
   names, owner recipes, or links to other apps appear.
5. Privacy and beta terms use plain language and are linked from welcome and Kitchen account/help surfaces. Consent
   records the accepted document versions; declining does not activate Kitchen access.
6. Export is self-service and read-only. It downloads a documented UTF-8 JSON file containing only the cook's
   Kitchen records and explicit shares visible to them, with ownership/share provenance so imported owner content is
   not misrepresented as theirs.
7. Account removal is a request, never immediate deletion. The page explains what access and data are affected,
   requires an explicit confirmation, records an auditable pending request, and gives a clear receipt. Repeated
   submissions are idempotent. Fulfilment and destructive deletion remain an owner/admin process outside this report.

## Phases

### 1. `quota` — enforce and explain per-user AI limits

- Inventory every Kitchen provider-call edge and route it through the shared admission gate.
- Keep the existing `ai_daily_usage` and `ai_user_limits` tables and the 20-request default; do not add a second
  counter. Make the reservation transaction safe under concurrent requests and keep token/cost recording separate.
- Translate `DailyAILimitReached` at each Kitchen edge into one friendly user response rather than a server error.
- Test custom and default limits, the exact boundary, Phoenix-date reset, concurrent admission, owner exemption,
  Kitchen-only membership, denial audit rows, and proof the provider stub is not called after denial.

### 2. `onboarding` — make the invited empty-cookbook path complete

- Exercise invite acceptance, consent, and first authenticated landing with synthetic owner and invitee accounts.
- Add one shared empty-cookbook presentation used by Kitchen week/library routes, with working Add and Import actions.
- Audit Kitchen-only navigation and every empty-state link; remove or replace links that escape to Assistant, Studio,
  Trainer, or owner-only pages.
- Test the complete synthetic flow and direct-ID attempts, including zero owner recipe/title/count leakage in HTML.

### 3. `privacy` — put disclosure and consent where cooks can find them

- Review the existing Kitchen privacy and terms copy for a short explanation of stored recipe/account data, AI
  processing and daily limits, sharing, export, removal requests, and how to contact the operator.
- Link both documents from welcome and a persistent Kitchen account/help surface without adding non-Kitchen nav.
- Preserve versioned acceptance and require current consent before active Kitchen use.
- Test links, document text anchors, version persistence, declined/missing consent, and post-consent redirect.

### 4. `portability` — add scoped export and confirmed removal requests

- Add a Kitchen-owned store for removal requests, created on first use and committed through Dieter's backup-aware
  database commit. Store the requesting user, state, timestamps, and document version; never copy private content
  into the request row.
- Add authenticated export and removal-request routes and pages. Export queries every included table through the
  current-user boundary and rejects cross-user IDs. Removal requires a confirmation POST and does not delete data.
- Test the export schema and isolation, shared-record provenance, unauthenticated access, confirmation and CSRF
  behavior, idempotency, and absence of destructive statements in the request flow.

### 5. `verification` — prove the beta path as one synthetic journey

- Add a synthetic Kitchen-only journey: accept invite, consent, see an empty cookbook, add/import the first recipe,
  exhaust the AI allowance, download an isolated export, and submit a confirmed removal request.
- Run the focused Kitchen/security tests and the full unit suite. After deployment, verify the pages with synthetic
  accounts only, confirm the latest deploy succeeded, and check recent errors. Do not send a real invite.

## Completion gate

Studio #292 is done only when all five phases are merged and deployed, the synthetic journey and full CI pass, and
the live synthetic check finds no owner data or non-Kitchen dead links. Reopen if a new Kitchen AI edge bypasses the
shared meter, an empty-state/export exposes another cook's data, consent can be skipped, or removal deletes data
without a separately approved fulfilment process.
