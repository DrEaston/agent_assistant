# Dieter's apps for other people, and separate phone apps (Studio #236)

A plan only: nothing here goes public, invites anyone, spends money, opens a store account or changes a page.
Each of those is a question for Curtis, asked on Studio #236. Written Dec 16, 2026; store rules were checked that
day (sources at the end) and must be rechecked before anything is submitted.

**The short version.** Most of the hard part is already built: separate accounts, named single-use invitations
into one app, and tests that prove one person can't see another's things. What's missing for a closed beta is
small: a Kitchen privacy page, a way to ask for your account to be deleted, PNG app icons, and one file that
proves the site and the phone app belong together. What's missing for strangers is bigger: the live site
handles one request at a time on one database file, which is fine for a household and a handful of testers but
not for a store launch. The quickest honest path to money is a free closed beta of Kitchen (about 2 months),
then a small paid pilot; Play's own rules add at least 14 days of testing with 12 testers before the app can be
listed, if the developer account is a personal one.

## 1. First decision: does the mission change?

`docs/mission.md` says *now* is Curtis plus people he invites into one app, and *not now* is "a public launch, or
other people's own Dieters". So:

- **An invite-only beta of a separate Kitchen app** on his backend is close to what the mission already allows
  (people he invites into one app). It needs a one-line mission edit at most.
- **A paid app for strangers on the Play Store** is a change of mission: Dieter would become a product, and
  support, privacy and uptime become promises to other people.

Asked on #236. Until he answers, phases 1-4 below stay on paper; phase 0 (checks with made-up accounts only) can
run because it changes nothing anyone sees.

## 2. What already exists (with evidence)

| Piece | Where | Proof |
|---|---|---|
| One account per person; every store reads "whose request is this" | `database.set_current_user_id`, `docs/multi_user_readiness_plan.md` | `tests/test_studio_142_multi_user_readiness.py` |
| Each cook has their own cookbook, variations, notes, and explicit sharing | Kitchen (#144) | `tests/test_studio_144_personal_cookbooks.py` |
| Trainer consent, data-source rules, coach grants that can be revoked | Trainer (#143) | `tests/test_studio_143_pilot.py` |
| Named, single-use, expiring invitations into one app; app-only navigation; immediate removal | `core/invitations.py` (#170), `docs/real_user_invites_plan.md` | `tests/test_studio_170_*.py` |
| Invitation tool for assistants (create a link, never send it) | `core/invitations_connector.py` (#198) | `tests/test_studio_198.py` |
| Private launch checklist (HTTPS, policies, revocation, Strava/COROS checks) | `core/launch_checklist.py` | owner page beside the invitations |
| Installable web app with push notifications | `/manifest.webmanifest`, `/sw.js` in `core/notify/routes.py` | `tests/test_notify_push.py` |
| Trainer privacy page | `/privacy` (Trainer) | Trainer onboarding records which version was accepted |
| Persona and apps-on list per person; a made-up second user ("Robin") | `core/persona/`, `docs/personal_ai_framework_plan.md` | `tests/test_robin_isolation.py` |

## 3. What's missing, per app

### Kitchen (first)

Done: own cookbook, sharing, invitations, app-only navigation.

Missing before a closed beta:

1. **A Kitchen privacy page and terms**, like Trainer's, with a version that invitees accept.
2. **Ask to delete my account.** Play requires apps that let people make an account to offer deletion both in
   the app and on the web. Today "remove" keeps the data (on purpose, `docs/real_user_invites_plan.md` rule 6).
   Deleting someone's data is a decision for Curtis; the beta needs at least a request button and a written
   promise of what happens and when.
3. **Per-person AI limits.** Photo-to-recipe and plan changes call Claude. Each person needs a daily cap so one
   tester can't run up the bill, and a count of calls so cost per person is measured, not guessed (section 6).
4. **Data export for a cook** (their recipes as a file), so leaving is easy.
5. **Hide anything that names Curtis** in Kitchen pages and Ask Dieter's opening text for other people (the
   persona step in `docs/personal_ai_framework_plan.md` covers chat; Kitchen pages need a check).

### Trainer (next, project #12)

Done: consent, source rules (Strava data is shown only to its owner and never used for AI, research or coaches),
coach grants, provider disconnect.

Missing: Strava limits new API apps to one athlete until it raises capacity (10 by dashboard, more needs Strava's
review), so a Trainer beta beyond a few people runs on COROS or on Strava's review. The launch checklist already
blocks a Strava invite until capacity is confirmed. Recheck both providers' rules before the first real invite.

### Assistant, Reading, Logbook

Later. They hold the most personal material (projects, memory, notes), so they come after Kitchen and Trainer
have run a beta. Turning an app on per person exists in the persona record but nothing hides apps by it yet.

### Studio as a showcase

Read-only, made-up data only. Outside people running builds needs sandboxing, scoped credentials, budgets, the
review gates and an emergency stop first; not part of this plan.

## 4. How to ship a phone app from the current web app

| | Trusted Web Activity (TWA) | Capacitor | Native (Kotlin) |
|---|---|---|---|
| What it is | A thin Android app that opens askdieter.ai full screen in the phone's Chrome | The web pages bundled inside an app shell, with plugins for phone features | A new app written for Android |
| Reuses today's pages | All of them, live; a site deploy updates the app | Most; needs a build per release | None |
| Work to first test build | Small: Bubblewrap reads the web app manifest and builds the store file | Medium | Large |
| Phone features | What Chrome offers (push, camera via the page) | Camera, files, widgets and more through plugins | Everything |
| Needs | Chrome on the phone; a `/.well-known/assetlinks.json` file proving site and app match; PNG icons | Its own build tooling | A separate codebase |

**Recommendation: TWA for Kitchen.** Dieter already has a manifest and push; the app would always match the site,
and each app (Kitchen, later Trainer) can have its own app ID and start page on the shared backend. Move to
Capacitor only if a phone feature Chrome lacks becomes necessary. iOS later (Apple has no TWA; it would mean
Capacitor or a home-screen install).

Gaps for a TWA: the manifest's only icon is an SVG (Play and Bubblewrap need PNG, 512 px, plus a maskable one);
no `assetlinks.json`; one manifest for all of Dieter (each app needs its own start page and name).

### Play Store requirements (checked Dec 16, 2026)

- **Developer account**: a one-time registration fee and identity checks. A *personal* account created after
  Nov 13, 2023 must run a **closed test with at least 12 testers opted in for 14 days in a row** before the app can
  go to production. An organization account (a registered business) is not under that rule but needs business
  verification.
- **Target Android 16 (API level 36)** for new apps and updates (from Aug 31, 2026). Bubblewrap sets this.
- **Play App Signing**: Google holds the signing key; the `assetlinks.json` fingerprint comes from Play Console.
- **Data safety form and privacy policy link** per app; **account deletion** in the app and on the web.
- **Selling inside the app**: digital subscriptions bought in the app go through Google Play Billing. In the US,
  from June 30, 2026, Google takes 10% plus a 5% billing fee on auto-renewing subscriptions.

## 5. The backend: what holds for a beta, what doesn't

The live site runs one copy with **one request at a time** on **one SQLite file** restored from Cloud Storage
(`docs/architecture.md`, "Persistence"). That keeps it simple and safe for him, and it's enough for a closed beta
of 10-20 cooks. It is not enough for a store launch: one slow AI call holds everyone up, and the one file is the
backup. Before any open launch: move to a managed database and allow several requests at once. That is a
separate plan and probably a cost (asked separately, as he said on Dec 14).

## 6. Rough costs per person (estimates, not measured)

AI is the only cost that grows with each person; hosting stays near today's while the beta is small.

Assumptions: Ask Dieter and plan changes use Claude Sonnet 5.5 (listed by a third-party price page at $2 per
million input tokens and $10 per million output; recheck on Anthropic's page). A busy cook makes 30 chat or plan
changes a month (about 25,000 tokens in and 2,000 out each, tool steps included) and 10 recipe photos (about 5,000
in and 1,500 out each).

| | Per month |
|---|---|
| Busy cook | about $2-3 |
| Light cook (a few changes, no photos) | under $0.50 |
| Support | his time; the beta's real cost |

So a $3-5/month Kitchen subscription would cover AI for most people after Google's cut, but that's a guess
until phase 1 counts real calls per person. Pricing ideas stay proposals until he approves them.

## 7. Phases

**Phase 0: checks, made-up accounts only (can start now).** A source review of every query, page, connector
tool, background job, cache, media file and backup for "can one person reach another's data", plus tests that
try. Invite, sign-in and session checks. Write the privacy, consent and deletion design (no deletion done).
Per-person AI caps designed. Provider terms rechecked. Result: a short report in `docs/`, and tests.

**Phase 1: Kitchen closed beta (after his mission answer).** Kitchen privacy page and terms; delete-my-account
request; per-person AI caps and call counts; recipe export; PNG icons and Kitchen's own manifest; a TWA build
for internal testing on his own phone; then 12+ invited testers for 14 days. Milestone: testers cook from it
weekly without asking for help.

**Phase 2: Kitchen paid pilot (after his pricing answer).** Measured cost per person from phase 1; a small price
test with a handful of the beta testers; Play Billing set up. Milestone: a few people pay for a second month.

**Phase 3: Trainer** the same way (consent and revocation, data provenance, Strava capacity).

**Phase 4: Assistant, Reading and Logbook** per-person app switches; **Studio** as a read-only showcase on made-up
data.

**Before any open launch:** the backend move in section 5.

## 8. "How long before I make money?"

Honest answer: if he says yes to a Kitchen beta, about two months of building and testing (phase 0-1, including
Play's 14-day closed test), then a paid pilot after that. The first revenue would be small (a few people at a few
dollars a month); real income needs strangers finding the app, which means the backend move and support he
doesn't do today. The beta's value first is learning whether people outside his household use it weekly.

## Decisions for Curtis (each asked on Studio #236)

1. Change the mission to allow an invite-only Kitchen beta, a paid app for strangers, or neither yet.
2. How to make the phone app: TWA (recommended), Capacitor, or no store app yet (install from the browser).
3. The Play developer account: personal or a business account, and approval for its registration fee.
4. When to charge: free closed beta first (recommended), or a paid pilot from the start.

## Sources

- [Google Play: testing requirements for new personal developer accounts](https://support.google.com/googleplay/android-developer/answer/14151465?hl=en)
- [Android: target API level requirements](https://developer.android.com/google/play/requirements/target-sdk?hl=en)
- [Google Play: service fees](https://support.google.com/googleplay/android-developer/answer/112622?hl=en)
- [Codelab: adding your PWA to Google Play (Bubblewrap, Digital Asset Links, Play App Signing)](https://developers.google.com/codelabs/pwa-in-play)
- [Chrome: Trusted Web Activity overview](https://developer.chrome.com/docs/android/trusted-web-activity)
- [Third-party price listing for Claude Sonnet 5.5](https://pricepertoken.com/pricing-page/model/anthropic-claude-sonnet-5.5) (recheck on Anthropic's own page)
- Repository: `docs/mission.md`, `docs/architecture.md`, `docs/multi_user_readiness_plan.md`,
  `docs/real_user_invites_plan.md`, `docs/personal_ai_framework_plan.md`
