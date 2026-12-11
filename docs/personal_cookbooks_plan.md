# Personal cookbooks and attributed recipe sharing

Studio #144 prepares Kitchen for a small invited pilot in which each cook has a private recipe collection and can
share individual recipes without giving up authorship or changing another cook's copy. This is part of Kitchen,
not a new app. Recipes are the primary object; existing meal planning and grocery-list behavior should consume the
recipient's accessible recipes without becoming a second sharing system.

The pilot uses only synthetic accounts until its permission and revocation gate passes. It does not add real
invitations, public links, appearance changes, deletion, preference sharing, grocery ordering, or spending.

## What exists now

- `recipe_complete_meals` and `recipe_components` already carry `user_id`; favorites, meal plans, feedback and
  grocery lists are per user.
- `recipe_shares` already records an owner, recipient and `view` or `edit` permission. Studio #142 made its helpers
  verify ownership and added revocation coverage. The current read query nevertheless excludes a private recipe
  even when it has an explicit share, and an `edit` share edits the owner's row. Neither behavior fits this pilot.
- `recipe_change_log` records the active user and before/after text, but history is filtered to that user rather
  than representing the lineage of a cook's independent copy.
- `recipe_variations` has creator and voting fields from an earlier collaborative design. It is not an owned fork
  with a durable parent and should not be used as the pilot's personal-copy model.
- There is no recipe-specific personal cooking-note store. Preferences elsewhere in Dieter remain private and are
  deliberately outside the share payload.

## Product rules

1. Every recipe has one owner and shows that attribution. Unshared recipes are visible only to their owner.
2. Sharing is explicit, to one known pilot account, and view-only. A recipient can save an independent variation;
   they never edit the owner's recipe in place.
3. A variation is a new owned recipe linked to its immediate parent and original recipe. Its ingredients,
   instructions, history, notes and later variations evolve independently while attribution preserves the lineage.
4. Personal cooking notes belong to one cook and are never copied or exposed by a share. Sharing includes only
   recipe content and safe attribution.
5. Revoking a share immediately removes access to the shared source. It does not delete a variation the recipient
   already created; that variation is their independent recipe and retains attribution without exposing later
   private changes to its source.
6. Existing meal plans and grocery lists may use recipes the active cook owns or can currently view. A saved plan
   or list must not become a way to read a source after access is revoked; derived shopping text may remain on an
   existing list, but source links and recipe detail access fail closed.

## Phases

### 1. Owned cookbook foundation (`owned_cookbooks`)

- Add an app-local Kitchen store for additive recipe ownership/lineage metadata and personal cooking notes, using
  the existing complete-meal identifiers rather than duplicating recipe content.
- Backfill existing recipes to their current `user_id`; preserve unattributed legacy rows for the Dieter owner in a
  deterministic compatibility step.
- Centralize `can_view`, `can_copy` and owner checks so pages, connector tools, meal planning and later share routes
  use the same rules. Stop treating `visibility='shared'` as implicit access between accounts.
- Keep author display data minimal: the pilot account's display name, not email or private preferences.

### 2. Explicit shares and revocation (`explicit_shares`)

- Reuse `recipe_shares`, narrowing the pilot to view/copy access and rejecting self-shares, unknown recipients and
  shares by non-owners. Retire in-place cross-owner editing from recipe mutation paths.
- Add small owner-only share/revoke actions to the existing recipe details flow and expose equivalent safe connector
  operations only when the owner explicitly asks. No public link or invitation flow is added.
- Make private recipes readable through a valid explicit share and unreadable immediately after revocation across
  direct IDs, library queries, connector calls, history, meal plans and grocery source links.

### 3. Independent variations and history (`independent_variations`)

- “Save my variation” copies the currently visible recipe into a new recipe owned by the active cook and records
  parent/original attribution. The operation never changes the source recipe.
- Keep change history per owned recipe, including its creation-from attribution, and show source attribution without
  leaking inaccessible source content. Restore affects only the active cook's recipe.
- Leave the older vote/promotion variation workflow untouched until the pilot proves whether it is still useful;
  do not mix its shared-candidate semantics into personal copies.

### 4. Private cooking notes and app reuse (`private_notes`)

- Store notes by `(recipe, user)` with their own history. Only that user can read or change them, even when the
  recipe is shared or its owner can see the base recipe.
- Show the active cook's notes on their recipe page and make them available to Kitchen's connector under the same
  user context. Meal planning may use the active cook's own notes; no preference or note crosses accounts.
- Feed accessible recipe IDs through the existing library, plan and grocery paths, keeping app-specific changes
  small. Another Kitchen feature reuses the central access helper before reading a recipe by ID.

### 5. Synthetic pilot and compatibility gate (`synthetic_pilot`)

- Add `test_studio_144_...` coverage and the Studio regression manifest row using two synthetic cooks and recipes
  that contain no personal data.
- Prove separate libraries, explicit sharing, attribution, independent edits and histories, private notes,
  revocation, raw-ID denial, connector parity, and plan/grocery behavior after revocation.
- Run the focused test and full suite. Do not create real accounts or invites until Curtis separately approves that
  after seeing the synthetic result.

## Completion criteria

The synthetic cooks can each see only their own collection, share one recipe explicitly, create independent
attributed variations, preserve separate histories and notes, and revoke source access without either cook gaining
access to private recipes, preferences or notes. The regression test remains the gate for future Kitchen changes.

