# Stable unlisted Kitchen recipe links (Studio #313)

This extends the explicit public recipe sharing delivered in Studio #309. It remains part of Kitchen: no new app,
public cookbook, search index, recipient account requirement, or invitation flow. An owner may choose a disclosed
cookbook default once, or enable an individual owned recipe, and then copy the same hard-to-guess unlisted link
whenever needed. Existing private recipes remain private until their owner makes one of those choices.

The public page and PDF continue to use #309's frozen `SharedRecipe` snapshot and field allowlist. Enabling a recipe
captures that snapshot once. Copying or sharing its URL never refreshes the snapshot, rotates the URL, or reads
additional recipe fields. Updating public content remains a separate, clearly labelled owner action.

## Product and privacy rules

- Only the authenticated owner can choose a cookbook default, enable or disable a recipe, update its published
  snapshot, or revoke its URL. Account-to-account recipe recipients receive no public-sharing controls.
- The cookbook default is opt-in. Existing accounts get a one-time Kitchen disclosure and an explicit **Keep
  private** / **Use unlisted links** choice before the default can be enabled. New accounts receive the same choice
  during Kitchen onboarding; skipping it means private. No existing recipe is published merely by deploying this
  change, visiting Kitchen, or dismissing the disclosure.
- After the owner enables the cookbook default, eligible owned recipes receive their stable link lazily when the
  owner opens or shares them. This avoids a bulk publication migration while removing the per-recipe create-link
  step in normal use. An individual recipe override can remain private or be enabled independently.
- Eligibility is limited to owned complete-meal recipes that can produce #309's allowlisted cook-facing snapshot.
  Imports still being processed, placeholders, components, account-to-account shares, and recipes without usable
  ingredients or instructions stay private.
- A live recipe has one stable bearer token. Repeat copy/share returns that exact token. Ordinary private edits do
  not change the public snapshot. **Update public recipe** replaces only the frozen content while preserving the
  URL; **Turn off sharing** denies page and PDF while retaining the owner's choice; **Revoke and replace link** is
  the intentional operation that invalidates the old URL and creates another.
- Public responses retain #309's no-index headers and markup, identical not-found behavior, escaped text, no model
  calls, and the same separate optional Kitchen signup link. No numeric recipe or user identifier appears in the
  public URL.

## Token recovery and compatibility

Keep the SHA-256 token fingerprint as the anonymous lookup key, and add an encrypted copy of the bearer token for
owner-only repeat retrieval. Derive a purpose-separated Fernet key from Dieter's existing `SECRET_KEY`; do not add
a service, secret, or cloud setting. Decryption is available only after the same ownership check used by the
management page. Anonymous routes continue to hash the presented token and never decrypt stored values.

The additive share columns record encrypted token material, link state, and snapshot timestamps. Cookbook default
and per-recipe override choices live in app-local tables created on first use after database restore and committed
through `db._commit()`. Never log, render in a list, or return the bearer token outside the owner management action.

Legacy #309 rows have only a fingerprint, so their existing URLs and PDFs keep working unchanged. They are never
silently revoked or replaced. When an owner manages one, Kitchen explains that the original address cannot be
recovered and offers the explicit one-time **Replace with stable link** action. Choosing it creates recoverable
encrypted token material; doing nothing preserves the old URL. Revoked legacy rows remain revoked.

## Shared design

Extend `apps/kitchen/public_sharing.py` as the single policy boundary. It owns eligibility, cookbook preferences,
per-recipe overrides, stable token creation/recovery, frozen snapshot updates, revocation, and legacy handling.
Authenticated Kitchen routes ask that module for an owner-facing state object; anonymous page and PDF routes keep
using only `lookup()` and `SharedRecipe`. This lets another Kitchen surface reuse the behavior by requesting the
same state object rather than rebuilding publication rules.

The existing recipe action and management page gain the disclosed default, stable Copy/Share action, and explicit
content/link controls. The disclosure must use existing design-system components and preserve the current mobile
layout; no broad Kitchen redesign is part of this report.

## Phases

### 1. Stable token and preference policy (`stable_policy`)

- Add the app-local cookbook preference and recipe override schema, eligibility policy, purpose-separated token
  encryption, stable create/recover behavior, explicit snapshot update, disable/re-enable, and replace-link
  operations.
- Preserve fingerprint lookup and every legacy URL. Treat missing/invalid encrypted material as legacy/fail-closed,
  never as a reason to rotate automatically.
- Test exact repeat-token equality, encrypted-at-rest recovery, owner isolation, cross-account denial, unchanged
  snapshots on repeat copy/private edit, explicit snapshot update with the same URL, disable/re-enable, intentional
  replacement, ineligible recipes, key failure, and legacy migration without automatic disclosure.

### 2. Disclosed cookbook default and per-recipe controls (`owner_choices`)

- Add the one-time owner disclosure and explicit private/unlisted cookbook choice, available to new Kitchen users
  and existing owners. Record the choice and disclosure version; absence or dismissal always means private.
- Add per-recipe **Use cookbook default**, **Keep this recipe private**, and **Share this recipe** overrides. Enabling
  the cookbook default creates no rows in bulk; an eligible recipe gets its frozen snapshot and stable link only
  when the owner opens its share control or asks to copy/share it.
- Test existing-account and new-account opt-in/opt-out paths, no bulk publication, ownership boundaries, eligibility,
  override precedence, disclosure versioning, and recipient absence. Run design rules for every template/CSS edit.

### 3. Stable copy/share management experience (`stable_controls`)

- Update the owner management page so an enabled recipe always shows the recoverable stable URL with native Share
  and Copy fallback. Repeat GET/copy/share must make no database change.
- Separate **Update public recipe**, **Turn off sharing**, and **Revoke and replace link** with clear consequences.
  Show legacy rows without their unrecoverable address and require the explicit replacement action.
- Test rendered states and POST-only mutations, exact repeat URLs across requests, no token in unrelated pages or
  logs, private-field absence, legacy messaging, mobile fallback markup, and page/PDF denial while disabled or
  revoked.

### 4. Synthetic compatibility and security gate (`synthetic_gate`)

- Extend the synthetic #309 owner/recipient flow to cover cookbook opt-in, lazy publication, stable repeat sharing,
  frozen content, explicit update, per-recipe opt-out, disable/re-enable, intentional replacement, legacy survival,
  and page/PDF parity.
- Re-run #309 public sharing, #144 cookbook ownership, #260 portable recipes, #292 beta/consent, focused Kitchen
  tests, design rules, and CI. Use synthetic accounts and recipes only; publish no real recipe.
- After merge and deploy, check deploy/health/error signals without enabling a real cookbook. Reopen if a private
  recipe becomes anonymously readable without an owner choice, a repeated Share changes its URL or snapshot, a
  disabled link serves either output, or a public output contains a field outside `SharedRecipe`.

## Completion criteria

After the disclosed opt-in, an owner can open an eligible owned recipe and immediately copy its permanent unlisted
URL without a separate create-link step. Repeating Copy/Share returns the identical URL and frozen content; updating
content, disabling access, and replacing a compromised URL are distinct intentional operations. Existing private
cookbooks are not migrated, legacy published URLs survive, signed-out page/PDF output remains allowlisted and
no-indexed, and all ownership, guessing, cross-account, revocation, and beta gates remain closed.
