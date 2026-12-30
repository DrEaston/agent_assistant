# Social Studio plan

## Studio #449 editorial update

This revision supersedes the weekly quota, notification and queue layout below. Keep the existing private
app and its routes. Add a named tile and app switcher link for the owner. Retire weekly alerts, including
pending ones. Today's tile opens the app without putting any caption on the home screen.

1. Select up to one story per existing slot. Use the seven completed local days for running, label the actual
   source window separately from the weekly deduplication key, and compare like units. Keep completed Studio
   outcomes with a reader benefit. Omit routine maintenance, restricted inputs and reused stories. Let the
   existing caption provider abstain and avoid repeated requests for the same declined material.
2. Show the caption and eligible attached visuals first. Fold away sources, editing, visual options, history
   and explicit voice settings. Keep existing text, revision history and approval states. Only the owner can
   copy an approved caption. There is no publishing integration.
3. Exercise the date boundaries, citation mapping, privacy, retries, review actions and navigation. Check phone
   screenshots and independently compare synthetic before/after captions for relevance, specificity, evidence,
   voice, clarity, privacy and novelty. Another app can reuse the existing sourced claims and Media checks.

Studio #237. This plan adds a private, draft-only editorial helper for a personal Instagram account. It supports a weekly habit inside Dieter; it is not a public social network, an engagement bot, or an automatic publisher.

## Product boundary

Social Studio proposes two posts each week:

1. a running-progress draft based only on permitted Dieter-owned training facts; and
2. a science, engineering, or Dieter milestone draft based on a linked project, Studio report, or checked Logbook fact.

Each draft contains an editable caption, a short list of factual claims with a source link for each claim, an optional suggestion from photos explicitly approved for social use in Media, and an optional simple graphic. The queue lets the owner edit, approve, reject, and copy a caption. Approval means "ready for me to publish"; it never triggers publication.

The first release does not connect an Instagram account, request Meta credentials, post, schedule a post, read followers or engagement, send messages, or learn from anything except explicit caption edits. It does not spend money or change account settings.

## One product decision before implementation

Put Social Studio in one of these places:

- **Recommended: a small `apps/social/` app.** It has its own weekly queue and nav entry, while reusing `core/media` and shared UI. This keeps editorial state out of Assistant's project-management routes and gives the weekly product a clear home. Another channel could reuse its source, citation, review, and export services without reusing Instagram-specific UI.
- **Assistant section.** Add the queue under Assistant. This creates less navigation now, but mixes publishing workflow into projects and makes a later second channel harder to separate.
- **Media section.** Put captions beside assets. This makes photo selection natural, but a text-only post or a post sourced from training/projects has no natural home.

The approved appearance change covers a new queue page, but does not choose its product home. Implementation stops at this decision.

## A week in the queue

The queue groups drafts by week and type. A card shows:

- `Running progress` or `Science / engineering / Dieter`;
- status: proposed, editing, approved, copied, or rejected;
- editable caption and character count;
- every factual claim as a separate source chip that opens the Dieter page or record it came from;
- approved photo candidates, each with its Media link and why it fits;
- an optional generated graphic preview with alt text and the source facts used in it;
- Save, Approve, Reject, and Copy caption actions.

Reject requires no reason. If a reason or edit is supplied, it is stored as feedback for this owner only. It may influence later drafts only through an explicit, inspectable style preference extracted from an edit; raw captions do not silently become training data.

If there is no safe, sourced fact for one slot, the slot says why it was skipped. The generator never fills the gap with an invented achievement or an unlinked generalization.

## Data rules

Generation uses an allowlist of source adapters rather than open-ended database or memory access:

- running: COROS-derived or other Dieter-owned workout summaries that the owner has permitted for editorial use;
- milestones: checked Logbook facts, selected Assistant project updates, and completed Studio outcomes;
- photos: only Media items carrying an explicit `social` approval made by the owner;
- voice: explicit edits and saved style preferences, never private chat history by default.

It excludes Strava API data, health details beyond an explicitly approved public training summary, current or precise location, private repository details, secrets, third-party personal data, and facts without a stable source link. Source records remain authoritative; the draft stores a snapshot and source reference so later review shows exactly what supported the wording.

The drafting service returns structured claims before prose. A validation gate rejects a draft when any factual sentence lacks a source, when its source adapter is not allowlisted, or when restricted terms/data classes are detected. Approval does not bypass validation.

## Storage and shared pieces

Add tables on first use for weekly slots, drafts, revisions, claim citations, selected Media assets, review events, and explicit style preferences. Changes are additive and use the shared database commit path.

Shared, channel-neutral pieces should live in `core/`:

- a sourced-draft model (caption, claims, citations, assets, validation result);
- source-adapter and validation interfaces;
- review/revision history;
- a copy/export representation;
- simple graphic composition from approved templates and cited facts.

The selected app owns the weekly schedule, Instagram-oriented wording, queue routes, and templates. Media owns asset bytes and the explicit social-use approval. A future newsletter or another social channel would provide its own adapter and UI while using the shared sourced-draft and review services.

## Draft creation

A weekly idempotent job creates at most one slot of each type. It can be retried without making duplicates. Draft generation is provider-neutral and is invoked through Dieter's existing model boundary; the persisted structured result does not depend on one model vendor.

Generation sequence:

1. collect allowlisted candidate facts for the week;
2. discard restricted or unsourced candidates;
3. select a small coherent set for each slot;
4. request a structured caption and claim-to-source mapping;
5. validate every claim and store a proposed draft only if it passes;
6. suggest only Media assets already approved for social use;
7. notify the owner that drafts are ready, without publishing anything.

Manual "Draft this week" uses the same idempotent path for testing and recovery.

## Simple graphics

Graphics are optional, deterministic layouts: a title, one or two sourced values, a date/week label, and a small Dieter mark or approved photo. Templates use shared UI/brand tokens and export a Media item linked back to the draft. No generated likeness, photo alteration, or unsupported chart is part of the first release.

## Meta publishing research (notes only)

Meta's current Instagram API with Instagram Login uses `graph.instagram.com` and lists `instagram_business_content_publishing` as the publishing permission. Meta says app review is permission/feature based, requires a testable app and screen recordings, and unapproved permissions are limited to people with an app role. Meta's development guidance says suggested share text must remain editable and publishing permission should be requested only when the person reaches that need.

Sources:

- [Instagram Platform changelog](https://developers.facebook.com/docs/instagram/platform/changelog/)
- [Meta App Review introduction](https://developers.facebook.com/docs/resp-plat-initiatives/app-review/introduction/)
- [Meta app development guidelines](https://developers.facebook.com/docs/development/terms-and-policies/app-dev-guidelines/)
- [Meta App Review common mistakes](https://developers.facebook.com/docs/app-review/submission-guide/common-mistakes)

Direct publishing is a separate future report. It would require a verified account connection, least-privilege permission work, account/app configuration by the owner, and an explicit per-post publish confirmation. This plan does not assume that work will be approved.

## Delivery phases

### `plan` — agree on the home and boundaries

Merge this plan and record the product-home decision. No production behavior changes.

### `queue` — sourced manual drafts and review

Build the chosen app/section, additive store, source/validation core, responsive queue, editing, approve/reject, copy, and manual draft creation. Add source adapters for safe test fixtures first and enforce the restricted-data rules in automated tests.

Acceptance: a manually created week shows two independently reviewable drafts; every factual sentence has a working Dieter source reference; edits persist; rejected drafts cannot be approved without returning to editing; Copy returns only the current reviewed caption; no route can publish externally.

### `media` — approved photos and simple graphics

Add explicit social-use approval to Media, photo suggestions, graphic templates, previews, alt text, and Media export. Existing Media items are not approved by default.

Acceptance: only explicitly approved items can be attached or suggested; revoking approval prevents future selection; a graphic identifies all source facts and becomes a normal Media item.

### `weekly` — two safe proposals each week

Add the idempotent weekly job, provider-neutral structured generation, explicit style preferences learned from edits, skip reasons, and notification.

Acceptance: retrying a week makes no duplicate slots; the two categories remain separate; restricted or unsourced input yields a visible skip rather than prose; a provider can be swapped without changing stored drafts; nothing calls an Instagram publishing endpoint.

## Test and release checks

- Unit tests cover state transitions, idempotency, claim validation, restricted sources, explicit style learning, Media approval, and graphic provenance.
- Route tests cover mobile-sized queue content, edit/approve/reject/copy behavior, authorization, and source links.
- Studio #237 gets its own `test_studio_237_...` regression test and `tests/studio_reports/237.json` record when promised behavior begins shipping.
- The full test suite passes for each implementation pull request.
- Live verification creates a test week, checks both draft types and their sources, edits and rejects/approves drafts, copies the reviewed text, and confirms recent errors are empty. No real social post is made.
