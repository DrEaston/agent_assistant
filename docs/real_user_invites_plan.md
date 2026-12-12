# Named invitations for Kitchen and Trainer

Studio report #170 turns the synthetic multi-user work from #142, #143 and #144 into a small, owner-controlled
pilot for real Kitchen cooks and Trainer athletes. It is not public registration and it does not send email: Curtis
creates a named invitation, copies its link himself, and can revoke the invitation or deactivate that person's app
access. The invited person chooses their own password on their phone and enters only the app named by the invite.

This belongs in a small shared account-access service in `core/`, with thin Kitchen and Trainer adapters. A third app
would reuse the invitation lifecycle and add only its role, landing page and cleanup hook. Existing Kitchen recipe
ownership/sharing and Trainer onboarding/provider/coach grants remain the authorities for app data.

## Existing foundation

- Sessions already resolve one exact account, and #142's synthetic gate proves that Kitchen and Trainer object IDs,
  explicit shares and coach grants fail closed across accounts.
- #144 gives every cook an owned cookbook, independent recipe variations, private notes and explicit recipe sharing.
- Trainer already has a reusable runner link and sign-up form. #143 adds durable consent, source policy, per-athlete
  baselines, provider disconnect and limited coach grants. The reusable link is deliberately not suitable for real
  invitations because it is not named or single-use.
- Accounts have global roles today. The pilot needs app-scoped membership so a cook does not gain Trainer, Assistant,
  Studio, Memory or Curtis's household navigation merely by accepting a Kitchen invitation.

## Product and safety rules

1. Only an administrator can create, revoke or deactivate pilot access. An invitation names one person, one email and
   one app, expires, is single-use, and stores only a hash of its random token.
2. Opening a link reveals the intended app and inviter display name, not private data. Acceptance requires the same
   normalized email named on the invitation and creates or attaches the signed-in account only after validation.
3. Public registration remains closed. No email, text, provider application or real invitation is sent by Dieter.
4. Membership is app-scoped. Kitchen lands in an empty owned cookbook. Trainer lands in #143's consent/onboarding
   flow and may then connect COROS or Strava. Neither can see Curtis's private content unless he explicitly shares it.
5. Revoking an unused invitation invalidates it immediately. Removing a person deactivates that app membership,
   revokes active sessions for that account, and ends app grants/connections before the next request or job.
6. “Remove” does not silently delete their account or data. Retained records stay inaccessible and auditable; permanent
   deletion remains a separate, explicit data-deletion decision.
7. Re-inviting the same email is explicit. It may reactivate the same person's retained app space, but never transfers
   it to a different account or creates duplicate provider identities.

## Phases

### 1. Shared named invitation lifecycle (`invite_core`)

- Add additive shared tables for app memberships and named invitations: app, normalized email, safe display name,
  token hash, inviter, expiry, accepted account/time, revoked time and status. Keep token plaintext only in the link
  returned at creation.
- Put create, inspect, accept, revoke, list and deactivate rules in one shared service. Use transactions so a token is
  consumed once, reject replay and expired/revoked links, rate-limit failed acceptance, and prevent an email or
  provider identity from being attached across accounts.
- Extend the existing join route instead of adding a second authentication system. Keep the current Trainer reusable
  link working only for compatibility until the named Trainer phase replaces its real-user use.
- Add an administrator page that lists pending and active Kitchen/Trainer access, creates a named link for Curtis to
  copy, revokes it, and removes app access. It must not contain a Send button.

### 2. Kitchen pilot adapter (`kitchen_pilot`)

- Accepting a Kitchen invitation creates an active Kitchen membership and lands in that cook's empty cookbook.
- Gate Kitchen routes, connector calls and background work by both the active account and Kitchen membership. Hide
  other app navigation for Kitchen-only accounts.
- Reuse #144's ownership and explicit recipe-share checks unchanged. Do not seed Curtis's recipes, plans, lists,
  preferences or notes into the new cookbook.
- Deactivation revokes Kitchen shares and sessions immediately while retaining the cook's owned recipes privately.

### 3. Trainer athlete and coach pilot (`trainer_pilot`)

- Replace the real-pilot use of the reusable runner link with a named, single-use Trainer athlete invitation. Acceptance
  creates a Trainer membership and the existing #143 onboarding record, then lands on consent and provider choice.
- Keep athlete-to-coach invitations separate: an athlete still grants a named coach only the limited #143 coach view.
  A coach who has no account can use the same shared sign-up mechanics without gaining athlete/provider access.
- Deactivation stops imports and jobs, disconnects provider credentials where supported, ends coach grants, revokes
  sessions, and blocks Trainer immediately without deleting retained activities.
- Preserve the #141 standing rule: Strava API data is owner-visible and excluded from research, model training and
  coach data paths. This phase does not reopen the terms review.

### 4. Private launch checklist (`launch_checklist`)

- Put a short owner-only checklist beside the invitation controls. Store check state and checked-at time privately;
  the public repository contains requirements, never account identifiers, credentials or dashboard screenshots.
- General: production domain and HTTPS work; privacy/terms versions are current; session revocation works; synthetic
  Kitchen and Trainer gates pass; and no real invitation has been created by a test or deploy.
- COROS MCP: no application or approval is required; each user authorizes their own account; access is single-user and
  polling-only. Record a live synthetic authorization and disconnect check. Do not claim Partner API support; that path
  requires an established platform, registered company/technical contact, privacy/security compliance and application.
- Strava: confirm the API dashboard callback domain, requested and returned scopes, webhook/deauthorization handling,
  current athlete capacity and rate limits, and brand/API agreement compliance. New apps start at one athlete; the
  dashboard can raise capacity to 10, and more than 10 requires Strava review. A Strava subscription is required to
  create the app. The checklist blocks a Strava invite when available capacity is not confirmed.
- Recheck provider documentation immediately before the first real Trainer invitation. Requirements checked for this
  plan on December 11, 2026: COROS Build on MCP and Partner API pages; Strava Getting Started and Rate Limits pages.

### 5. Synthetic end-to-end pilot gate (`pilot_gate`)

- Add `test_studio_170_...` and the regression-manifest row. Use synthetic names, emails and provider responses only.
- Prove named creation without sending, hashed/single-use/expiring tokens, email binding, replay denial, revocation,
  account attachment, re-invitation, app-only navigation and immediate membership deactivation/session revocation.
- Prove a Kitchen invite lands in an empty isolated cookbook and preserves #144 sharing/revocation behavior.
- Prove a Trainer athlete invite enters #143 consent, connects only its own mocked provider identity, and preserves
  source-policy, baseline, coach and disconnect boundaries. Prove a coach invite grants only the limited coach view.
- Run the focused gate and full test suite. After deploy, check the owner controls and checklist with synthetic accounts,
  then leave real invitation creation entirely to Curtis.

## Completion

The report is done when Curtis can create and copy a named Kitchen or Trainer link, its intended person can sign up on
a phone into only that app and their own empty space, and Curtis can revoke a pending link or deactivate app access.
The #170 regression gate must prove isolation and immediate revocation, the private launch checklist must state what is
confirmed and what still blocks each provider, the deploy must be healthy, and no real invitation may be sent by the
implementation or its tests.
