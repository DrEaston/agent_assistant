# Public recipe tips and community improvements (Studio #317)

This is a Kitchen feature built on the ownership, frozen public-share, revision, Media, moderation, and notification
boundaries already in Dieter. It is not a feed or a general social network. Routine recipe edits remain quiet and
the existing revision history stays available to an authorized owner for audit and rollback, but moves out of the
primary recipe experience. The prominent collaborative surface is **Community improvements**.

Studio #315 remains the source of truth for bake posts, kept photos, public image delivery, recipe headers, and
related recipes. Studio #319 owns cloning a recipe into a cook's own cookbook. This report extends #315 posts with
replies and optional proposal attachments; it neither duplicates the gallery nor turns a variation into a proposal.

## Product and privacy rules

- Existing cooking notes, owner notes, personal cook notes, and revision records stay private. Nothing already
  stored becomes public during deployment, migration, or a page visit.
- A recipe owner may create or edit a concise author tip and explicitly choose **Show on public recipe**. Public tips
  render beside the frozen public recipe, can be unpublished without deletion, and never expose the private note
  stores. Updating a tip does not silently refresh the recipe snapshot.
- A signed-in cook with recipe access may propose one specific ingredient, instruction, or tip change and explain
  why. A proposal stores a structured before/after patch against the exact recipe revision it was based on, not an
  arbitrary replacement document. It starts private to authorized participants; its author or the recipe owner may
  explicitly publish it on an active public recipe.
- Other signed-in cooks with access may record one current endorsement and one tested result (tried/helped or
  tried/did-not-help) per proposal. Counts are informational. Votes, results, views, replies, and edits never change
  recipe content or proposal status automatically.
- Proposal and bake-post authors plus the recipe owner may add concise replies. Replies inherit their parent's
  visibility and moderation state; they have no independent public switch and cannot make a private parent public.
  Authors may edit/delete their own replies and the recipe owner may moderate them.
- The recipe owner alone accepts or declines a proposal. Before acceptance, the owner sees an exact diff against
  both the proposal's base revision and the current recipe. A stale or conflicting base blocks the write and asks
  the owner to revise/rebase the proposal; it never guesses at a merge.
- Confirmed acceptance applies the ingredient/instruction/tip patch to the original recipe, records the proposer and
  owner's reason in a reversible revision, and marks the proposal accepted atomically. The owner separately chooses
  whether that same confirmation updates the frozen public snapshot. Declining changes only proposal status and
  reason. No action deletes proposal history.
- Signed-out visitors see only tips, proposals, aggregate counts, replies, and bake posts explicitly published on an
  active public recipe. Public projections exclude user IDs, emails, private notes, moderation details, unpublished
  text, drafts, test identities, notification preferences, and internal revision data. Revocation or unpublishing
  takes effect on the next request.
- New published bake posts and new improvement proposals create one actionable owner notification, deep-linked to
  the exact contribution. There are no self-notifications and no notifications for votes, results, views, replies,
  edits, moderation, or routine recipe changes. A stable event key deduplicates retries.
- Recipe owners may choose immediate notifications, a digest, or off for community contributions. Digest entries
  keep only safe identifiers and resolve current authorization/visibility when rendered; removed or newly private
  content is omitted. Existing moderation and notification delivery are reused.
- No LLM, ranking, global feed, follows, default broadcast, or automatic edit is introduced.

## Shared design

Keep community storage and policy in `apps/kitchen/`, behind one service used by routes and tests. Add additive
tables on first use after database restore and commit writes with `db._commit()`. The service depends on
`CookbookStore` for recipe access/ownership, the existing recipe revision mechanism for base versions and reversible
writes, `PublicRecipeShares` for active frozen snapshots, `BakePosts` for attachments, and `core.notify` for delivery.
It does not duplicate any of those access checks.

Public rendering uses explicit display objects assembled only after the current share and contribution visibility
checks. A public tip or proposal is live related content beside the frozen snapshot; accepting a proposal changes
that snapshot only when the owner explicitly checks **Update public recipe too**. Anonymous routes never accept
writes. Signed-in contribution routes use CSRF protection and recheck account consent, recipe access, ownership,
parent visibility, moderation state, and current revision at the write boundary.

The reusable piece is the structured recipe patch and three-way stale check: another Kitchen workflow can create a
base-revision patch, preview the exact current diff, and apply it through the same authorized revision write without
learning anything about community tables.

## Phases

### 1. Community policy and private-by-default storage (`community_contract`)

- Add app-local schemas and service operations for author tips, proposals, endorsements, tested results, replies,
  status/reasons, moderation, publication, notification preferences, and stable event deduplication.
- Define the structured ingredient/instruction/tip patch format, base revision fingerprint, exact diff projection,
  stale/conflict behavior, and atomic authorized acceptance into the existing reversible recipe history.
- Keep legacy notes and revisions completely separate; add no migration that publishes or reclassifies them.
- Test first-use schema timing, defaults, owner/contributor boundaries, cross-account and guessed-ID denial, public
  allowlists, visibility transitions, moderation, reply inheritance, one-current-vote/result semantics, deduplication,
  stale conflicts, atomic rollback, attribution, and optional public-snapshot update.

### 2. Owner tips and signed-in improvement experience (`signed_in_experience`)

- Replace the primary revision-history panel with a responsive **Community improvements** section while retaining a
  quiet owner-only history/undo link. Add explicit owner tip publishing controls without exposing existing notes.
- Let eligible cooks propose a scoped change, preview its exact diff, optionally link one of their visible #315 bake
  posts, record support/test results, and reply. Let owners publish/moderate, reply, inspect the current/base diff,
  accept with confirmation, or decline with a reason.
- Make the acceptance confirmation explicitly separate **Apply to my recipe** from **Update public recipe too**;
  show a conflict without changing either recipe or proposal when the base is stale.
- Test mobile/accessibility markup, CSRF and POST-only mutations, author/owner/non-owner controls, attachment Keep and
  recipe-context checks, hostile text escaping, history discoverability, and no social event for routine edits. Run
  focused Kitchen page/route tests and `tests/test_design_rules.py`.

### 3. Public tips, proposals, and privacy gate (`public_projection`)

- Extend only active unlisted public recipe pages with published author tips and published proposal display objects,
  including status, attribution label, aggregate support/test counts, eligible replies, and already-authorized #315
  attachment URLs. Keep signed-out pages read-only and no-indexed.
- Reauthorize every request so unpublishing, moderation, deleted attachments, or share revocation immediately removes
  the related public content. Do not add proposals or replies to the recipe PDF in this release.
- Test private legacy notes, unpublished/moderated content, private replies, identities, guessed IDs, revoked/replaced
  links, removed Media, hostile markup, public snapshot stability, and page/PDF compatibility.

### 4. Actionable owner notifications and replies (`owner_notifications`)

- Post one deep-linked notification when another cook publishes a bake post or creates an improvement proposal on an
  owned recipe. Use stable contribution event keys, suppress self-events, and resolve the exact contribution through
  current authorization before display.
- Add owner preferences for immediate, digest, or off. Build digest grouping on existing notification scheduling;
  omit no-longer-visible contributions at send time and reveal no private text in a push payload.
- Test immediate/digest/off, retry deduplication, self-suppression, excluded event types, deep links, removed/private
  contributions, ownership changes, safe push text, replies, and moderation. Do not notify on historical #315 posts.

### 5. Compatibility and live gate (`compatibility_gate`)

- Exercise a synthetic owner and contributor through private tip, public tip, proposal, vote/result, reply, publish,
  exact-diff acceptance, reversible history, stale conflict, decline, notification, opt-out/digest, public view, and
  share revocation. Confirm votes never edit a recipe and acceptance does.
- Re-run focused cookbook ownership, revision/history, #309/#313 public sharing, #315 bake/Media, #318 signup,
  notification, PDF, mobile page, design-rule, and full CI coverage. Confirm no Thanksgiving files changed.
- After merge and deploy, verify deploy/health/error signals and every signed-out boundary available to the worker.
  Record any signed-in or phone check the worker cannot perform. Reopen if private content is public, a stale or
  unauthorized proposal changes a recipe, acceptance cannot be undone, a vote edits content, or a notification
  reveals unavailable contribution text.

## Completion criteria

An owner can explicitly publish or unpublish a new author tip without exposing old notes. A signed-in cook can make
a scoped improvement proposal, optionally connect an authorized bake result, and other cooks can support or record a
test result without changing the recipe. The owner receives a deduplicated actionable notification according to
their preference, can reply, sees the exact current diff, and can decline or confirm an attributed, reversible edit;
updating the frozen public recipe remains an explicit choice. Signed-out readers see only explicitly published
related content on an active public share, routine edits stay quiet, private content stays private, and the recipe
remains readable on mobile.
