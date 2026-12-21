# Kitchen self-service signup from public recipes (Studio #318)

Studio #318 replaces invite-only Kitchen registration with a self-service path from an ordinary unlisted public
recipe. Anonymous readers keep the same `/recipes/shared/<token>` URL and can still read or download without an
account. A reader may create a verified Kitchen-only account without an invitation; verified requests stay pending
until Curtis explicitly approves or declines them. Existing named invitation links continue to work.

This is a Kitchen feature, but account creation, verification, sessions, and app membership remain shared boundaries
in `core/`. Another app could reuse the verified-account service while choosing its own admission policy; only the
Kitchen adapter opts into public signup here.

## Existing foundation and gaps

- Public recipe links already use random, hashed, revocable tokens and immutable allowlisted snapshots. Registration
  must not change, rotate, enumerate, or make those URLs discoverable.
- Named invitations already create app-scoped memberships. Kitchen-only members cannot open Trainer, Assistant,
  Studio, admin pages, connector credentials, or another cook's private data. Self-signup must produce the same
  membership and pass the existing isolation probes without manufacturing an invitation.
- Kitchen onboarding, versioned consent, an empty cookbook, removal/export, and daily AI limits already exist and
  should be reused. A self-service account starts with no paid-AI entitlement and the safest existing Kitchen quota.
- The shared `/register` form currently supports either globally open registration or a registration code and creates
  a broad account immediately. It has no email-verification lifecycle and no durable general signup rate limiter, so it
  cannot simply be linked from a public recipe.
- `core/notify` already deduplicates by `(admin user, key)`. A successful verification can post one admin-only alert
  keyed by the new membership/account id and link to the existing Members view.

## Invariants

1. Reading and downloading a public recipe stays anonymous, read-only, noindex, and unchanged. Signup is optional.
2. A self-service account becomes usable only after control of its normalized email is verified. Duplicate normalized
   emails attach to no new account and reveal no more than the login/recovery flow already reveals.
3. Public signup creates exactly one pending `kitchen` membership. Curtis's approval activates it and leads to the
   standard Kitchen consent/onboarding record. It grants no household role, other app, admin, connector, provider,
   or paid-AI capability.
4. All return destinations are local allowlisted paths. The public-recipe token may be carried through signup,
   verification, and login, but absolute/protocol-relative URLs and non-public destinations are discarded.
5. Signup, resend, verification, and password attempts are rate-limited by normalized email and a privacy-safe client
   fingerprint. Tokens are random, stored only as hashes, single-use, short-lived, and invalidated on success.
6. Abuse controls have finite per-window limits and bounded retained rows. They fail closed without calling an AI or
   other metered provider. No new paid service, unbounded job, or inference path is introduced.
7. Curtis receives one deduplicated approval notification after a new Kitchen request is successfully verified, never for a
   visit, failed attempt, resend, login, or retry. It contains only the display name/email needed to identify the
   member, is visible only to admins, and links to the existing Members page.
8. Existing named invitation acceptance remains compatible. Existing accounts can log in from the recipe and return
   safely; self-signup never consumes or weakens an invite.

## Approved delivery and approval policy

Verification email uses Resend within its no-cost allowance, behind a provider-neutral boundary. Production refuses
signup unless its sender and API key are configured, and never exposes verification URLs in the browser or logs.
Verification alone grants no private access: Curtis's explicit approval is a separate server-enforced gate.

## Phases

### 1. `verification` — shared pending-account and verification boundary

- Add additive shared records for pending registration, hashed verification token, expiry, attempt windows, consumed
  time, safe return path, and delivery state. Create them on first use and use backup-aware commits.
- Separate request, delivery, consume, and account-finalization operations. Finalization is one transaction: recheck
  token/email uniqueness, create the least-privileged account, add only Kitchen membership, consume the token, and
  revoke competing pending records.
- Put delivery behind a small provider-neutral interface. Tests use an in-memory fake; production refuses signup when
  delivery is unavailable. Never include plaintext passwords or tokens in stored delivery/audit data.
- Add bounded rate limits and generic responses for new requests, duplicate emails, resends, invalid tokens, and
  expired tokens. Preserve the existing first-user/admin bootstrap and named invitation flows separately.

### 2. `recipe_flow` — optional signup and safe return to the standard recipe

- Replace the public recipe footer's invite-only wording with a subtle `Sign up` action and an `Log in` action. Both
  carry only that same public recipe path as a validated return target; the recipe URL itself does not change.
- Add a Kitchen-specific registration entry that explains the limited account, accepts the minimum fields, sends the
  verification, and shows a neutral check-email result. Keep anonymous recipe content and PDF available throughout.
- After approval and login, require current Kitchen consent, then return to the public recipe. Existing-account login follows
  the same safe return path. A signed-in Kitchen user still sees only public snapshot data unless ordinary ownership or
  explicit sharing grants more.
- Preserve standard `/register` bootstrap/configuration behavior and all named `/join/` links; do not turn on global
  registration for other apps.

### 3. `membership_limits` — prove least privilege and bounded use

- Reuse the same active Kitchen membership and route/connector gates as invited cooks. Audit app navigation, direct
  object IDs, background jobs, export, notifications, and connector tools for the self-service role.
- Start with an empty cookbook and no inherited recipe, list, plan, note, credential, or provider connection. Do not
  automatically copy the public recipe; later clone/community behavior remains owned by #319/#317.
- Apply the safe non-owner Kitchen AI limit and the global guardrail. Signup and ordinary public recipe use invoke no
  AI. Test that quota exhaustion and concurrent requests cannot exceed the bound.
- Provide an admin-visible member row using the existing Members view; do not add self-service admin controls.

### 4. `admin_notice` — one alert for one verified Kitchen member

- Post through `core/notify` only after the membership-finalization transaction succeeds. Address active admin users,
  use a stable key such as `kitchen-signup:<membership id>`, request push through the existing channel, and link to the
  Members view.
- Keep the title/body minimal and escape displayed identity. A transaction retry or delivery retry updates/reuses the
  same notification rather than adding another. Login, resend, duplicate-email, failed, and unverified paths post none.
- Test admin-only visibility, exact deduplication, safe content, link target, and absence of alerts on every negative
  path. Notification failure must not create a second membership or make verification replayable.

- Approved new-user onboarding also offers a skippable `Install Kitchen` action. It uses the existing web app
  manifest and install prompt where supported, gives iPhone Safari and Android Chrome instructions otherwise, falls
  back to a bookmark, and hides itself when Kitchen is already running standalone.

### 5. `security_gate` — synthetic end-to-end and abuse verification

- Add a Studio #318 regression gate using only synthetic accounts and a fake verifier. Cover anonymous HTML/PDF,
  request and resend limits, single-use/expiry, successful verification, safe return, consent, existing-user login,
  normalized duplicate email, notification deduplication, and invite compatibility.
- Repeat cross-account probes for recipes, cookbooks, meal plans, shopping lists, notes, exports, other apps, admin,
  connector credentials, and direct IDs. Assert that the public recipe snapshot and revocation behavior are unchanged.
- Exercise hostile display names and return targets, concurrent verification, bounded cleanup, unavailable delivery,
  and provider/AI call counters. Add the test to the regression manifest and run focused auth, invitation, Kitchen
  isolation, public-sharing, notification, and design tests before full CI.
- After deployment, use a synthetic address through the approved verification channel, confirm exactly one admin
  alert and a healthy deploy/recent-error check, then remove or deactivate only the synthetic account through the
  existing safe process. Do not create an account for Sabrina or send her anything.

## Completion gate

The report is done when a brand-new reader can keep reading/downloading an ordinary public recipe, optionally create
and verify a Kitchen-only account, consent, sign in, and return to the same still-revocable recipe; an existing user can
log in and return safely; isolation and bounded-abuse tests pass; and Curtis receives exactly one minimal admin alert
per newly verified Kitchen membership. Existing invitations must still work, no paid or unbounded capability is added,
CI and deploy are healthy, and the live synthetic check has no recent errors.
