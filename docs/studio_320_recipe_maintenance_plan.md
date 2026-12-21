# Community-owned recipes and safe claims (Studio #320)

Kitchen should prefer recipes that a real cook actively maintains while keeping authorship, access, publication,
and maintenance as separate facts. This builds on the owned-cookbook access policy (#144), deterministic search
(#316), personal taste ranking (#263), community improvements (#317), and independent forks (#319). It does not
transfer private recipes, rewrite source credit, publish anything, or treat cooking as proof of original authorship.

## Product contract

- A recipe has one access owner, optional source attribution, and a separate maintenance state: `maintained` by one
  cook or `unclaimed`. Existing cookbook ownership and shares remain the authority for reading and changing it.
- Existing owned recipes are maintained by their owner. Legacy stock recipes may be unclaimed only when no user or
  imported source already owns them. Unknown provenance is displayed as unknown, never invented.
- Cooking or saving a personal version can establish maintenance of that version. It does not claim authorship of
  the source or silently transfer the source recipe.
- Only a genuinely unclaimed recipe may be claimed. Claiming is an explicit signed-in action, rechecks eligibility
  inside one transaction, and loses safely if another cook claims first. It never changes visibility or publication.
- A non-claimable source offers the existing private-fork action instead. The copy keeps its lineage and source
  credit and is maintained by its new owner.
- Maintained recipes receive a small, fixed deterministic bonus only after ordinary relevance and hard exclusions.
  Exact-title matches remain exact; personal taste and recommendation diversity keep their existing semantics.
- Pages and connector results use neutral labels such as **Maintained by …** and **Unclaimed recipe**, and show known
  source attribution separately. No email, private identity, cooking note, or archive-only detail is exposed.

## Shared design

Extend `CookbookStore` with additive, first-use maintenance metadata keyed by `(recipe_kind, recipe_id)`. The row
records the current maintainer, claim eligibility, how the state was established, and timestamps; provenance stays
in the existing recipe and lineage fields. All routes, connector tools, browse results, and ranking code consume one
safe projection from this store rather than reconstructing policy.

The claim write uses a conditional update (or equivalent transaction) from eligible/unclaimed to maintained. It
requires current recipe access and owner-compatible policy, returns a stable conflict when the condition no longer
matches, and commits through `db._commit()`. There is no unclaim or maintainer-transfer operation in this release;
those are destructive ownership decisions and need a separate approved design.

Search keeps lexical relevance as its primary key. A bounded maintenance bonus is applied only within relevant
results and is smaller than the weakest meaningful title/category match. Browse and recommendation ordering use the
same projection, but personal ownership and maintained status never bypass visibility, hard exclusions, or the
existing taste score explanation.

The Thanksgiving archive reconciliation is an authenticated, idempotent service operation, not repository data.
It compares an archived cooked dish with already accessible library recipes using stable saved linkage where
available and normalized content fingerprints otherwise. It reports ambiguous or non-owned matches without writing,
links only an exact existing personal version, and creates no duplicate. The operator reviews the dry-run result
before explicitly applying it on the live account through the connector. Household names, recipe IDs, and archive
contents never enter this public repository or logs.

## Phases

### 1. Plan and invariants (`plan`)

- Record the separation between access ownership, provenance, maintenance, and public visibility.
- Define claim eligibility, atomic conflicts, ranking boundaries, archive reconciliation, privacy, and rollback.
- Keep #317's community editing and #319's forks as dependencies rather than duplicating their controls.

### 2. Maintenance policy and atomic claims (`maintenance_contract`)

- Add maintenance metadata and the centralized safe display projection to `CookbookStore`.
- Deterministically backfill owned personal recipes as owner-maintained while leaving eligible stock recipes
  unclaimed; never overwrite an explicit owner, maintainer, lineage, source, share, or visibility setting.
- Add eligibility/read/claim operations with authorization, idempotency, transaction-conflict behavior, audit data,
  and a fork recommendation for sources that cannot be claimed.
- Test first-use schema timing, backfill stability, absent identity, guessed IDs, shares, cross-account claims,
  simultaneous claims, provenance retention, privacy, and no visibility/publication change.

### 3. Maintainer labels and explicit claim flow (`claim_experience`)

- Show separate maintainer and source labels on existing recipe detail and library surfaces.
- Offer **Claim and maintain this recipe** only for an eligible unclaimed recipe, behind an explicit confirmation;
  otherwise offer the existing private-version/fork flow.
- Expose equivalent connector read and claim operations under the active cook context, with no bulk-claim action.
- Test POST/CSRF behavior, mobile/accessibility markup, stale conflicts, hostile attribution text, private/shared/public
  views, connector parity, and design rules.

### 4. Deterministic prominence (`maintained_ranking`)

- Add a documented modest maintenance/ownership tie-break bonus to relevant lexical search results without changing
  exact matches or admitting irrelevant results.
- Feed the same status into browse and personal recommendations after visibility and hard exclusions; preserve the
  existing taste explanation and make the new component visible in deterministic score details.
- Test exact-title precedence, relevance thresholds, stable ties, exclusions, separate-user behavior, owned versus
  unclaimed equivalents, and unchanged access/publication results.

### 5. Archive reconciliation and compatibility gate (`archive_reconciliation`)

- Add dry-run and explicit-apply operations that reconcile a signed-in cook's archived cooked dishes to existing
  personal library versions without duplicate copies or blanket assignment.
- Require exact stable linkage or an unambiguous normalized content match; report ambiguous, missing, already-linked,
  and source-only dishes for review without mutation. Preserve all original provenance.
- Exercise synthetic archive data across matching, ambiguity, idempotency, ownership, privacy, and rollback, then
  rerun #144, #263, #316, #317, and #319 coverage plus focused Kitchen and design tests.
- After deploy, use the connector to dry-run the real archive, explicitly apply only reviewed personal-version
  matches, verify the named cooked recipes appear as maintained without duplicates, and check deploy/health/errors.

## Completion criteria

An eligible unclaimed recipe can be atomically claimed by one cook without changing its authorship, visibility, or
source credit; another cook cannot take it over. Maintained personal recipes are clearly labelled and receive only a
modest deterministic prominence advantage among relevant, accessible choices. Existing private/shared/public access,
hard exclusions, personal ranking, community changes, and forks remain intact. The authenticated archive dry-run and
reviewed apply reconcile the intended cooked personal versions without bulk assignment or duplicate recipes.
