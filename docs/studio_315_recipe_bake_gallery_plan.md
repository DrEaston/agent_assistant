# Recipe bake gallery (Studio #315)

This is a Kitchen feature, not a new app or a general social network. It adds an optional photo gallery to a
recipe so signed-in cooks can show the finished dish, while the recipe owner keeps control of what appears on
their recipe. The first real use is Curtis's plain Sourdough recipe, with its single-boule photo in the recipe
header and all three approved loaf photos in the gallery.

The feature reuses the shared Media store for private image bytes and Kitchen's existing recipe ownership,
sharing, and public-snapshot rules. No pending Media item is rendered, linked, seeded, or made public. The three
named Sourdough items must first be kept through the existing Media review; implementation must not add a backdoor
that changes that status.

The initial release has no global feed, follows, notifications, comments, reactions, or ranking. It does not alter
recipe text or copy plain-loaf photos to the olive-and-rosemary recipe.

## Product rules

- A bake post belongs to one recipe, one signed-in author, and one kept Media item. Its only optional text is a
  short caption. The author explicitly chooses **Private** or **Public on this recipe**; private is the default.
- Signed-out visitors see bake posts only on an active public recipe snapshot and only when both the post and its
  image are explicitly public. Signed-in recipe access does not by itself make somebody's private post public.
- Authors may edit the caption/visibility and delete their own posts. A recipe owner may remove a post from that
  recipe without gaining access to the author's other media or account data. Removal is auditable and immediately
  withdraws public image access.
- Image delivery is authorized from the bake-post relationship on every request. It never exposes a Media path,
  account identifier, pending/discarded item, or a general public Media URL. Public responses strip image metadata
  by serving a sanitized derivative rather than the original bytes.
- Uploads accept the existing safe image formats, enforce a smaller recipe-photo size/pixel limit before retention,
  reject malformed or animated content for this surface, and remove metadata from the public derivative. Original
  Media privacy remains unchanged.
- Linking a post retains its Media item; deleting or moderating the post releases that reference without deleting
  unrelated uses. Duplicate-safe seed/link operations use stable recipe/media uniqueness keys.
- The recipe owner may select one visible post as the header image. A sensible responsive crop is used in both
  private and public recipe headers. If it becomes unavailable, the page falls back without exposing it.
- Plain Sourdough #74605 and Olive and rosemary sourdough #74606 show reciprocal **Related recipe** links on
  signed-in pages. A public page shows the reciprocal link only when the other recipe has its own active public
  share; it uses that public token URL, never a private recipe identifier as a working link.

## Shared design

Keep the feature within `apps/kitchen/`: an app-local bake-post store owns additive tables for posts, moderation,
header selection, and stable related-recipe links. Routes reuse `CookbookStore` access checks and the existing
public-sharing lookup rather than duplicating visibility policy. Tables are created on first use after database
restore and writes commit through `db._commit()`.

Media gains only reusable reference and sanitized-derivative primitives: validate that an item is kept and belongs
to the acting user, retain/release it under a typed reference, and render a metadata-free derivative. Another app
could reuse those primitives by registering its own typed reference and enforcing its own access policy before
requesting the derivative.

Public recipe snapshots remain deliberately allowlisted. They include bake-post display data and related public
links at render time only after the current access checks pass; they never include private posts, original Media
metadata, user IDs, email, private notes, or file paths. Revoking a recipe's public share immediately removes the
anonymous gallery and image access even if an old image URL is retained.

## Phases

### 1. Bake-post and Media security contract (`bake_contract`)

- Add the app-local additive schema and service operations for create, list, edit, delete, owner moderation, header
  selection, and duplicate-safe linking.
- Add shared Media reference retention and sanitized derivative generation without weakening kept/owner checks.
- Centralize private and public visibility decisions and use opaque image URLs that recheck the recipe, post,
  visibility, moderation, and Media state on every request.
- Test pending/discarded denial, private-by-default behavior, cross-account access, public/private transitions,
  deletion/moderation, retained references, duplicate requests, hostile captions, malformed/oversized uploads,
  metadata removal, and guessed identifiers with synthetic users and images.

### 2. Signed-in gallery and owner controls (`signed_in_gallery`)

- Add a responsive gallery below recipe content and a compact **Post your bake** flow for signed-in cooks with
  photo, optional caption, and an explicit public-sharing choice.
- Let authors edit visibility/caption and delete their posts; let recipe owners remove a post and select/replace the
  header image. Keep private account and Media details out of rendered markup.
- Put the selected image in the actual recipe header, with responsive crop and an accessible description, rather
  than adding a second decorative hero below the heading.
- Test author/owner/non-owner controls, recipe access boundaries, upload validation, fallback behavior, responsive
  markup, and accessibility. Run the Kitchen tests and design-rule test.

### 3. Signed-out public gallery (`public_gallery`)

- Extend the existing unlisted public recipe page with explicitly public, unmoderated bake posts and the selected
  public header image. Keep the existing no-index behavior and private-field allowlist.
- Add the anonymous image endpoint backed by the sanitized derivative and current public recipe/post checks. Use
  conservative cache headers so visibility changes, moderation, or revocation take effect promptly.
- Test signed-out public success; private, pending, deleted, moderated, guessed, replaced-token, and revoked-share
  denial; metadata absence; hostile caption escaping; and preservation of public recipe/PDF behavior. The PDF stays
  text-only in this release unless a later report explicitly requests photos there.

### 4. Related recipes and kept Sourdough seed (`sourdough_seed`)

- Add stable reciprocal relations between recipe #74605 and #74606. Show both on signed-in pages when accessible;
  show the other recipe on public pages only when its own current public share is visible.
- After all three named Media items are kept, idempotently link them to #74605 with provenance intact, select
  `med-bde38cadd105` as the default header, and retain each asset while linked. Never copy them to #74606 or describe
  the plain loaf as containing olives.
- If any item is still pending, stop this phase with a clear Keep-all instruction rather than exposing, copying, or
  silently omitting it. A later run can safely repeat the seed after review because the operation is duplicate-safe.
- Test reciprocal private/public link rules, missing public counterpart behavior, exact idempotent seed contents,
  selected-header fallback, and retained references.

### 5. Security, compatibility, and live gate (`compatibility_gate`)

- Exercise the complete flow with synthetic users, recipes, and images: author upload through public view,
  visibility edits, owner moderation, author deletion, recipe-share revocation, and header replacement.
- Re-run focused Media, Kitchen ownership/sharing, public recipe/PDF, design-rule, and full CI coverage. Confirm no
  Thanksgiving files or behavior changed.
- After merge and deploy, verify non-mutating health/error signals and the signed-out boundaries available to the
  worker. Verify the real Sourdough gallery/header only after the Media items are kept; record any signed-in browser
  check the worker cannot perform. Reopen if a private or pending image is visible, a removed image remains
  accessible, the public recipe/PDF regresses, or either related link crosses an access boundary.

## Completion criteria

The plain Sourdough recipe displays the kept single-boule image in its real header and the three kept photos in a
tasteful gallery without duplicate links. A signed-in cook can post a validated photo with an optional caption,
choose public sharing explicitly, manage their post, and see only what their recipe access permits. The recipe
owner can select the header and moderate posts. Signed-out visitors see only public posts on an active public recipe
through sanitized, re-authorized images. The two sourdough recipes link reciprocally without leaking a private
recipe, and existing recipe text, public sharing, PDF output, and mobile readability remain intact.
