# Portable Kitchen recipes (Studio #260)

This fills the export gap left by personal cookbooks (#144), invitations (#170), Kitchen privacy (#257), and the
closed-beta isolation work. It reuses Kitchen ownership and sharing; it does not add public links, uploads, invites,
or a second sharing system.

## Portable format

The file is UTF-8 JSON with `format: "dieter-kitchen-recipes"`, `version: 1`, and a `recipes` list. Each recipe has
an opaque UUID `id`, `title`, `ingredients`, `instructions`, and `attribution` containing the original `author` and
optional `source_author`. UUIDs remain stable across exports so importing the same recipe twice is detectable.

Only recipes owned by the exporting cook are included. Shares, account identifiers, email addresses, cooking notes,
ratings, tastes, meal plans, and image paths are never exported. A single recipe can use the same format by selecting
one owned recipe.

## Safe import rules

- The whole file is validated before any recipe is written. Unsupported versions, malformed fields, repeated IDs,
  oversized text, or more than 1,000 recipes fail with an explicit error and no partial import.
- Imports always create private recipes owned by the receiving cook. Existing recipes are never updated.
- Reimporting the same portable UUID is reported as `already_imported` and creates nothing.
- A different recipe with an existing title is retained with `(imported)` (and a number if needed).
- Original author attribution is stored with the imported copy and survives later exports. Private notes do not.

## Synthetic pilot checklist

1. Export an owned collection and confirm a recipe merely shared with that cook is absent.
2. Inspect the JSON for recipe text and attribution, and confirm private notes and account identifiers are absent.
3. Import into an isolated synthetic account and confirm its existing same-title recipe is unchanged.
4. Import the same file again and confirm every item reports `already_imported`.
5. Try invalid JSON, an unsupported version, a bad UUID, and a repeated UUID; confirm no recipe is added.
6. Export the imported recipe and confirm the original attribution remains.

The automated gate is `tests/test_studio_260_portable_recipes.py`.
