# Public Kitchen recipe sharing (Studio #309)

This extends Kitchen's owned cookbooks (#144) and portable recipe exports (#260). It is part of Kitchen, not a
new app or a second account flow. An owner may deliberately publish one read-only, unlisted snapshot of an owned
recipe, preview it before publishing, share its public URL, download the same content as a PDF, replace the URL, or
revoke it. Reading and downloading never require an account. Nothing is published by viewing, editing, copying, or
exporting a recipe.

The first rollout uses synthetic recipes only. It does not contact recipients, publish a real recipe, make an
anonymous AI call, alter beta quotas or consent, change signup availability, add paid infrastructure, or expose
Kitchen's private recipe routes.

## Product and privacy rules

- Only the authenticated owner of a Kitchen meal can preview, enable, replace, or revoke its public link. A cook
  who merely received an account-to-account share cannot publish the source.
- A public share is an explicit record with a cryptographically random, non-enumerable token. Store only a hash of
  the bearer token. Replacement creates a new token and invalidates the old one; revocation immediately disables
  both the page and PDF. Already downloaded files cannot be recalled.
- Both outputs consume one allowlisted shared-recipe value object: title, ingredients, instructions, parsed
  yield/timings, and the attribution the owner explicitly approves. Never include account IDs, email, private
  cooking notes or history, preferences, shares, source files, image paths, meal plans, feedback, or unrelated
  metadata.
- The public page is read-only and sends `X-Robots-Tag: noindex, nofollow, noarchive`; its markup also carries the
  matching robots directive. Invalid, guessed, replaced, and revoked tokens all fail without revealing whether a
  recipe or account exists.
- User-authored text is rendered as text through Jinja autoescaping. Any limited emphasis derived for display is
  added only after escaping. Public endpoints perform no writes except normal server access logging and do not
  invoke models.
- The optional call to action uses the existing registration/request-access destination and reflects the existing
  closed-beta rules. It is visually secondary and is never a gate in front of the recipe or PDF.

## Shared design

Keep the reusable policy and output model in `apps/kitchen/public_sharing.py`. Kitchen's authenticated routes and
the two anonymous token routes call that module; they do not duplicate field selection. The module owns its table,
created on first use after the database restore, and commits through `db._commit()`.

Use the existing PyMuPDF dependency to build a deterministic, print-ready PDF in memory, so this adds no service,
browser process, network call, or cost. The HTML and PDF renderers receive the same allowlisted value object. The
PDF uses embedded standard fonts, page margins, wrapping, repeated page headers where needed, and no remote assets.

The owner controls live beside the existing recipe actions on the mobile recipe page: **Share** opens an owner-only
preview and management page. Before publishing it shows exactly what recipients will see and lets the owner choose
the displayed attribution. Once enabled it offers the native phone share sheet when available, with a copy-link
fallback, plus PDF download, replace-link, and revoke actions. Destructive replacement and revocation use the
existing confirmation pattern.

## Phases

### 1. Share policy and allowlisted snapshot (`share_policy`)

- Add an app-local public-share store with an additive schema, hashed random tokens, owner checks through
  `CookbookStore`, explicit approved attribution, enable/replace/revoke operations, and fail-closed lookup.
- Build one immutable allowlisted value object from the recipe's current display fields. Publishing or replacing
  captures a snapshot so later private edits do not silently change already-approved public content; the owner can
  preview and replace to publish an updated snapshot.
- Test non-owner denial, private-by-default behavior, token hashing/non-enumerability, snapshot isolation, field
  allowlisting, replacement, revocation, and cross-account/raw-identifier attempts with synthetic users.

### 2. Owner preview and mobile sharing (`owner_controls`)

- Add the owner-only preview/manage route and a small Share action on owned recipe pages. Recipients of an existing
  Kitchen share do not see owner controls.
- Show the exact snapshot, explicit attribution choice, current link state, and clear enable, replace, and revoke
  confirmations. Add native Web Share with copy-link fallback; keep the experience usable without JavaScript.
- Test authenticated ownership, CSRF-safe POST-only mutations following existing app conventions, rendered private
  field absence, share/copy fallback markup, and revocation state. Run the design-rule test for templates/CSS.

### 3. Signed-out public page (`public_page`)

- Add one anonymous token page using a dedicated minimal Kitchen public template: recipe title, approved
  attribution, yield/timing, ingredients, and steps only. It has responsive screen and print styling and no signed-in
  navigation or private actions.
- Add no-index headers/meta and a discreet existing signup/request-access link that obeys current beta settings.
- Test signed-out success, complete recipe content, escaping of hostile text, no private fields, no anonymous AI or
  writes, stable not-found behavior for guessed/replaced/revoked tokens, and mobile/print markup.

### 4. PDF from the shared snapshot (`public_pdf`)

- Generate a readable multi-page PDF from the same allowlisted value object and expose it at the public token's PDF
  endpoint with a safe filename and attachment headers.
- Test PDF signature and text extraction, wrapping/page breaks, matching title/ingredients/steps/yield/timings/
  attribution, hostile text, private-field absence, and denial after replacement or revocation.

### 5. Synthetic security and compatibility gate (`synthetic_gate`)

- Add the Studio #309 regression gate covering the complete owner-to-signed-out flow with synthetic recipes and two
  accounts, including identifier guessing and cross-account controls.
- Re-run #144 ownership and revocation, #260 portable exports, #292 beta/consent coverage, focused Kitchen tests,
  design rules, and CI. Do not publish a real link during verification.
- After merge and deploy, verify only non-mutating live health/error signals. Signed-in owner publishing remains
  deliberately untested on real data; reopen if a public URL reveals an unapproved field, survives revocation, or
  differs from its PDF.

## Completion criteria

A synthetic owner can preview and explicitly publish a recipe, share a mobile-friendly unlisted URL, and download a
matching print-ready PDF. A signed-out recipient can read and download both without a gate. Replacement and
revocation invalidate the old page and PDF, guessed and cross-account identifiers fail closed, and no private field
or broader beta/account capability crosses the boundary.

