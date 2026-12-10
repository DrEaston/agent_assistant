# Pilot athlete onboarding for COROS and Strava

Studio report #143 prepares Trainer for a small invited-athlete pilot. It reuses runner accounts, per-user activity
storage, COROS and Strava OAuth, and coach links; it does not create public registration, invite real athletes, add
Garmin, change Trainer's appearance, or introduce AI analysis of Strava data.

This belongs in `apps/trainer/`: it is another way into Trainer's existing account, activity, plan, and coach flows.
Provider-independent consent and source policy should be shared inside that app so a future Garmin adapter can use
the same boundary without changing the rest of Trainer.

## What already exists

- An admin can issue and revoke a runner join link. It creates a Trainer-only account and lands the athlete on the
  welcome page (`apps/trainer/invites.py`, `tests/test_trainer_runners.py`).
- Activity, profile, session, speed, and plan queries are keyed by the current user. Studio #142 added a synthetic
  cross-account gate for activity and session mutations.
- COROS uses per-user OAuth tokens and imports activities and FIT detail as source `coros`. A new runner gets up to
  a year of history, newest first, within COROS's download limit.
- Strava uses OAuth state tied to the signed-in user, stores per-user refresh tokens, receives webhooks, imports
  history, and supports revocation.
- Coach links are explicit, revocable grants. The normal coach view contains the prescription, its status, and the
  athlete's chosen reply, but no activities, pace model, zones, or target times.

Those pieces are useful but do not yet constitute a pilot: there is no durable consent/version record, no explicit
source-use policy at every shared or AI boundary, no onboarding completion state, and no one regression that proves
both provider paths, revocation, deduplication, individualized calculations, coach limits, and account isolation.

## Provider requirements checked on December 10, 2026

This is an engineering record, not legal advice. Recheck the linked provider pages immediately before inviting a
real athlete.

### COROS

COROS says its MCP OAuth path is self-service and needs no application or approval. Each athlete authorizes access
to only their own account. It has no webhook delivery, so Dieter must poll; FIT downloads are limited to 50 per
person per day. This is sufficient for the pilot's direct COROS path.

The separate Partner API is for an established platform needing multi-user credentials, webhooks, two-way activity
sync, or routes. It requires an established user base, a registered company and technical representative, security
and privacy compliance, agreement to COROS terms, and an application. The pilot should not claim or depend on
Partner API access.

Sources: [Build on COROS MCP](https://support.coros.com/hc/en-us/articles/53181619102996-Build-on-COROS-MCP),
[Partner API Access](https://support.coros.com/hc/en-us/articles/53181766856724-Partner-API-Access).

### Strava

Strava says every app must be registered and every athlete must authorize it with OAuth. New apps begin in
single-player mode; after the app is configured, its API dashboard can raise capacity to 10 athletes. Going beyond
10 requires review. A Strava subscription is a prerequisite for creating an app. The callback must verify the
returned athlete and the scopes actually granted because an athlete may omit requested scopes.

The pilot therefore remains disabled unless the live Strava dashboard shows capacity for the intended synthetic or
pilot accounts and the configured callback is approved. No code or test should assume that dashboard access exists.
Before a real invitation, record the capacity, callback domain, granted scopes, current agreement/brand review, and
the date they were checked in Dieter's private Studio note—not in this public repository.

Sources: [Strava getting started](https://developers.strava.com/docs/getting-started/),
[Strava authentication](https://developers.strava.com/docs/authentication/), and
[Strava rate and athlete limits](https://developers.strava.com/docs/rate-limits/).

Studio #141's terms review remains the policy authority: do not use Strava API data for AI/model training or
prohibited analysis, and never expose an athlete's Strava-derived activities, zones, pace model, or targets to a
coach or another account. Plain per-athlete calculations may remain on the athlete's own pages.

## Phases

### 1. Make onboarding and consent durable

Add an additive Trainer-owned onboarding record keyed by user. Store invite provenance, accepted privacy/terms
versions and timestamps, selected provider, provider account identifier after callback, connection and completion
state, and revocation time. Consent must be affirmative and versioned; opening an invite or OAuth callback alone
does not count. Keep provider tokens in their existing stores and never copy them into the onboarding record.

The existing reusable join link is adequate for synthetic tests, but a real pilot should use single-use,
individually attributable invitations that can be revoked before use. Public registration stays closed. The UI work
is limited to the already-approved welcome flow; if implementing the consent step would materially change its look,
ask Curtis before that phase.

### 2. Put both providers behind one source policy

Define a small Trainer source-policy helper used by routes, connector tools, coach sharing, and background imports.
It answers whether a source may be stored, calculated for its owner, exposed through AI, or shared through a coach
grant. Start fail-closed for unknown sources. `coros` may use existing Trainer calculations and the expressly
authorized tools; `strava` remains owner-visible and excluded from AI/model and coach data paths. Garmin later adds
one adapter and one policy entry rather than branching throughout Trainer.

Harden OAuth completion for both adapters: bind state to the signed-in account and intended provider, reject replay,
record the returned provider identity, verify Strava's actual granted scopes, and refuse to attach a provider
identity already attached to another Dieter account. Disconnect must revoke remotely where supported, clear local
tokens, stop new imports, and mark the onboarding connection revoked without deleting previously retained data.

### 3. Complete an individualized baseline

After the first usable history arrives, calculate each athlete's zones, speed model, normal load, and plan inputs
only from that athlete's allowed activities. Persist readiness facts (history range, sources, usable activity count,
last calculation, and missing-data reason), not a copied global/default athlete profile. A sparse account gets an
explicit “not enough history” result instead of Curtis's or another athlete's defaults.

Keep the existing COROS-new-run/Strava-fallback deduplication rule, but make its identity decision account-scoped
and source-aware. The same provider activity may never attach to two Dieter accounts; two different athletes with
similar timestamps are never duplicates.

### 4. Enforce coach grants and revocation

Reuse `tr_coach_links` rather than adding another sharing system. A grant remains athlete-initiated, accepted by the
named coach, and immediately revocable by either side. The coach can prescribe and see the athlete's deliberately
shared response, but cannot read provider activities, individualized zones, models, targets, tokens, or onboarding
metadata. Remove the temporary owner-only full-view exception before broadening the pilot beyond its original
one-owner test case; it must never become available to runner accounts.

Revoking a provider and revoking a coach are independent: provider revocation stops ingestion, while coach
revocation stops prescriptions and views. Both must take effect on the next request and in background work.

### 5. Prove the pilot with synthetic accounts

Add `test_studio_143_...` coverage and the Studio regression manifest row. Use at least three synthetic athletes
(COROS, Strava, and an unrelated control) plus two coaches. Fake provider HTTP and time; do not use real accounts,
tokens, invitations, or private activity data.

The end-to-end gate must prove:

- explicit consent precedes OAuth and records the accepted versions;
- COROS and Strava callbacks attach only to the initiating account, reject replay and identity reuse, and preserve
  the scopes actually granted;
- each source imports history into the correct account and produces that athlete's own baseline;
- COROS/Strava copies for one athlete deduplicate while same-time activities across athletes remain separate;
- source policy blocks Strava data from AI and coach paths and fails closed for an unknown source;
- provider disconnect stops future ingestion, and coach revocation immediately ends coach access;
- object-ID guessing, callbacks, jobs, and coach grants cannot cross account boundaries; and
- existing owner, runner, COROS, Strava, and coach tests still pass.

Only after this gate is green should a private Studio check record the live provider dashboard requirements and one
synthetic connection for each available provider. Real invitations, provider applications, paid subscriptions,
cloud-setting changes, data deletion, and Garmin remain separate decisions outside this report.

## Completion

The report is done when both synthetic source paths pass the single regression gate, consent and revocation are
durable, calculations are demonstrably per athlete, coach and cross-account restrictions fail closed, the provider
requirements have been rechecked privately, the change is deployed, and the live error log is clear. If live
Strava capacity or COROS behavior cannot be exercised without account access, record exactly what was not verified;
do not weaken the synthetic gate or invite a real athlete to compensate.
