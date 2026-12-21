# Unpublished Deeter product-site preview (Studio #324)

This work prepares a polished preview of a future public Deeter site without publishing it. It does not change
the signed-out `/` route, DNS, OAuth configuration, hosting, indexing, account access, or Dieter's mission. The
preview will exist only in a pull-request preview environment and will carry both HTML and HTTP noindex controls.
Production keeps sending signed-out `/` visitors to the existing Trainer page and signed-in people to Today.

The feature belongs in a small public-site app because it is a distinct set of pages rather than part of Kitchen,
Trainer, or Studio. Product facts and reusable page structure live together there; each product's private routes,
permissions, and data remain owned by its existing app. Another deployment could reuse the public-site router and
content without importing any private product routes.

## What exists now

- `api.py` treats only named paths as public. Signed-out `/` redirects to `/trainer`; signed-in `/` renders Today.
  That behavior must remain unchanged outside the explicit preview switch.
- Trainer already has a signed-out `/trainer` landing page and privacy page. Kitchen has public privacy and terms
  pages, plus the approved self-signup flow from #318. These are useful facts and destinations, not templates to
  duplicate.
- Standalone Studio is still a gated, synthetic readiness project under #311. Public copy must call it a preview in
  development and must not link to private Studio or imply that outside access exists.
- The shared shell and `core/ui` design system already provide Deeter's typography, color tokens, responsive
  primitives, icon, and preview banner. Public pages should extend those shared primitives instead of adding a
  second visual system.
- Pull-request previews already set `PREVIEW_LABEL` and use isolated synthetic data. A dedicated environment flag can
  mount the proposed routes there without making them reachable in production.

## Invariants

1. Production routing is unchanged: signed-in `/` remains Today, signed-out `/` remains the Trainer redirect, and
   existing login, share, connector, Kitchen, Trainer, Studio, and OAuth URLs keep their current behavior.
2. The product preview is available only when both synthetic preview validation and an explicit public-site-preview
   flag are active. Setting the flag in production fails closed rather than mounting the routes.
3. Every preview page sends `X-Robots-Tag: noindex, nofollow, noarchive` and includes an equivalent robots meta tag.
   `robots.txt`, canonical tags, sitemaps, and domain cutover are deliberately out of scope.
4. Pages render no household data, user data, preview fixture data, reports, project names, or app navigation. They
   use fixed public copy and static brand assets only.
5. Calls to action tell the truth about current access: Kitchen uses its approved signup/login path, Trainer offers
   login or request-access wording consistent with its current gate, and Studio is labelled in development with no
   private-dashboard link.
6. The preview adds no signup policy, permission, AI call, provider, storage, scheduled job, paid service, or public
   launch. It does not alter #264's domain roadmap, #311's readiness gates, or #318's admission policy.
7. The four pages share one navigation and footer, work at phone and desktop widths, meet basic keyboard/semantic
   accessibility expectations, and use only shared design-system classes.

## Phases

### 1. `preview_plan` — agree on the unpublished boundary

- Record the existing routing and product dependencies, fail-closed preview boundary, honest calls to action,
  noindex requirements, test coverage, and later publication gate in this document.
- Treat approval of this plan as approval to build and review the unpublished preview only. It is not approval to
  expose these routes on askdieter.ai or deeter.ai.

### 2. `preview_routes` — isolated public-site app and four pages

- Add a small app-owned router and templates for the preview homepage, Kitchen, Trainer, and Studio. Use a prefixed
  route such as `/product-preview/` in the PR deployment so it cannot collide with the live `/`, `/kitchen`,
  `/trainer`, or `/studio` routes.
- Mount the router only after the existing synthetic-preview validation succeeds and the explicit feature flag is
  enabled. Keep its content static and pass no authenticated context or private app data into it.
- Add shared header/footer navigation, the orange dragon asset, concise capability-based copy, accurate access
  states, privacy/terms links where they already exist, and a clear "unpublished preview" notice.
- Use the existing shell and design tokens. If a reusable landing primitive is missing, add the smallest shared class
  to `core/ui` so other public pages can use it.

### 3. `preview_safety` — routing, privacy, design, and mobile proof

- Add route tests for all four pages, navigation links, calls to action, fixed public content, and noindex headers and
  metadata. Assert that the routes are absent without the preview flag and rejected if the environment is not the
  isolated synthetic preview.
- Preserve regression tests proving signed-in `/`, signed-out `/`, existing `/trainer`, public recipe URLs, login,
  and MCP/OAuth routing have not changed.
- Add a privacy assertion that representative private fixture strings never occur in any product page. Run focused
  route tests and `tests/test_design_rules.py`; CI runs the full suite.
- Review the PR preview at narrow phone and desktop widths for overflow, navigation, focus order, readable headings,
  and accurate copy. Record anything a browser-only check could not verify.

### 4. `publication_gate` — leave a deliberate future handoff

- Document the later cutover checklist without performing it: Curtis must separately approve changing the mission,
  public routes, indexing, domains/DNS, OAuth origins, and the final access language after #311/#318 dependencies are
  actually ready.
- A future publication change must replace the preview prefix deliberately, add canonical/sitemap/robots behavior,
  re-run signed-in and shared-link regression coverage, and verify the deployed domain. It is separate work and a
  separate pull request.

## Completion gate

Studio #324 is complete when the pull-request preview shows the four responsive, linked, noindexed product pages;
their copy describes only real capabilities and current access; automated tests prove the routes cannot appear in
production or expose private content; the existing authenticated and signed-out routes are unchanged; and the
publication checklist remains unexecuted. The resulting PR may merge because the code stays dormant in production,
but no public route or domain changes as part of this report.

## Future publication checklist

The preview is not permission to publish. A later, separate change must wait for Curtis to approve changing the
mission and then deliberately review the final product copy and access language after Kitchen and standalone Studio
are ready. That change must replace the preview prefix with the intended public routes, decide canonical URLs,
robots and sitemap behavior, configure the chosen domains and OAuth origins, and re-run signed-in home, login,
connector, shared-recipe, and product-route regression coverage on the deployed domain. DNS, indexing, credentials,
and production access remain untouched by this plan and implementation.
