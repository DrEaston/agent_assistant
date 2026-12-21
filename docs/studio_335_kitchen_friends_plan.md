# Kitchen friends, favorites, and friend sharing (Studio #335)

This is a Kitchen feature, not a general Dieter social network. It adds mutual, accepted Kitchen friendships;
private per-user recipe favorites; and an explicit friends-only sharing audience. The signed-in Kitchen homepage
gets separate **My favorites** and **Shared by friends** sections without changing existing recipe, week, shopping,
or import workflows.

The feature builds on `CookbookStore` ownership/access checks and `PublicRecipeShares`, but friends-only access is a
separate authorization path. Favoriting never changes visibility. Sharing with friends never creates or refreshes
an unlisted public URL, and an existing public URL keeps its current behavior independently.

## Product and privacy rules

- A friend request is directional until accepted. Only acceptance creates a mutual friendship. Either person may
  decline a pending request, cancel one they sent, or remove an accepted friendship without the other person's
  approval.
- Friendship discovery must not expose a browsable user directory. Before implementation Curtis must choose whether
  adding a friend uses an exact existing-account email or a private invite link. No partial-name/email search,
  recommendations, follower counts, public friend lists, or contact upload is introduced.
- Favorites belong to one signed-in user and are private. A user may favorite any recipe they can currently open.
  Favoriting or unfavoriting never publishes, shares, copies, or changes the recipe.
- A recipe owner explicitly turns **Share with friends** on or off for each recipe. It grants current accepted
  friends signed-in access to that recipe; it grants no access to pending, declined, removed, or unrelated accounts.
  Only the current owner can change the setting.
- Friend access is evaluated on every request. Removing a friendship or turning sharing off immediately removes the
  recipe from the former friend's homepage and blocks direct signed-in recipe access. A stale favorite may remain
  stored, but it is omitted and cannot restore access.
- Existing ownership, collaborator access, copied recipes, frozen public snapshots, and unlisted public URLs keep
  their current rules. Revoking one access path does not revoke another path the viewer still legitimately has.
- Homepage projections contain only recipes the current user may open now. **My favorites** and **Shared by friends**
  are distinct; a friend's shared recipe may appear in both when favorited, but each section explains why it is
  present. Empty sections give a short next action without replacing existing homepage workflows.
- Mutations are signed-in, CSRF-protected POSTs and recheck identity, ownership, relationship state, and recipe
  authorization at the write boundary. Guessed user, request, friendship, favorite, or recipe IDs reveal nothing.
- No notifications, activity feed, public profiles, messaging, friend-of-friend access, automatic sharing,
  Thanksgiving changes, or AI ranking is included in this report.

## Shared design

Keep the feature inside `apps/kitchen/` behind one policy/service module used by routes, homepage projections, and
tests. Add additive tables on first use after database restore and save writes with `db._commit()`:

- friendship records with requester, recipient, pending/accepted/declined state, timestamps, and a uniqueness rule
  preventing parallel or reversed duplicate active requests;
- per-user recipe favorites keyed by user, recipe kind, and recipe ID;
- owner-controlled friends-only recipe shares keyed by recipe kind and recipe ID.

The service delegates recipe ownership and baseline access to `CookbookStore`. It exposes one reusable effective
access check that combines existing access with a current accepted friendship plus an active owner share. Recipe
routes and projections use that check rather than copying friendship queries. Another Kitchen surface can reuse the
same service to display a favorite toggle or a friends-only recipe without knowing the table layout.

Friend identity displays use the existing safe account display label, never raw internal IDs. Exact-email lookup,
if chosen, returns only a generic success response so it cannot become an account-enumeration endpoint. A private
invite link, if chosen, is single-purpose and does not itself grant recipe access; the recipient must sign in and
accept the request.

## Phases

### 1. Relationship and access contract (`friendship_contract`)

- Resolve the friend-discovery choice, then add private-by-default friendship, favorite, and friends-only-share
  storage plus the centralized effective recipe-access policy.
- Implement request, accept, decline, cancel, remove, favorite/unfavorite, share/unshare, and authorized list
  operations with idempotent safe behavior where appropriate.
- Test first-use schema timing, duplicate/reversed requests, self-requests, state transitions, cross-account and
  guessed-ID denial, current ownership, unrelated users, removed friendships, revoked shares, stale favorites,
  concurrent requests, and coexistence with existing collaborator and public-link access.

### 2. Friends management (`friends_experience`)

- Add a signed-in Kitchen friends page linked from Kitchen navigation. Show incoming requests, sent requests, and
  accepted friends with the actions valid for each state.
- Implement the chosen private add-friend flow, clear accept/decline/cancel/remove confirmations, CSRF protection,
  POST-only mutations, and redirects that preserve useful success/error messages without exposing account presence.
- Test sender/recipient controls, hostile labels, mobile/accessibility markup, duplicate submissions, unrelated
  accounts, and removal. Run focused Kitchen route/page tests and `tests/test_design_rules.py`.

### 3. Private favorites and homepage sections (`favorites_home`)

- Add favorite/unfavorite controls to authorized recipe cards and recipe pages while preserving current meal-plan,
  search, cookbook, import, and management actions.
- Add distinct **My favorites** and **Shared by friends** homepage sections with owner attribution and empty states.
  Reauthorize every item during projection; do not display inaccessible stale favorites.
- Test privacy between accounts, toggle idempotency, recipes accessible through each existing path, overlap between
  sections, revoked access, escaped content, ordering, empty states, and current homepage compatibility.

### 4. Explicit friends-only recipe sharing (`friend_sharing`)

- Add an owner-only **Share with friends** control to recipe management. Keep it visibly separate from public-link
  controls and explain that favorites remain private.
- Allow accepted friends to open an actively shared recipe through the canonical signed-in recipe URL. Recheck the
  owner's current authorization and friendship on every list/detail request; block mutations that still require
  ownership or collaborator rights.
- Test owner-only controls, pending/declined/unrelated/removed accounts, direct URL access, revocation, ownership
  changes, simultaneous existing authorization, public URL stability, no guest token creation, and no accidental
  exposure through search or other cookbook lists.

### 5. Compatibility and live gate (`compatibility_gate`)

- Exercise synthetic owner, two accepted friends, and one unrelated account through requests, acceptance, decline,
  favorites, friend sharing, direct access, removal, and revocation. Confirm each homepage projection and denial.
- Re-run focused cookbook ownership, recipe routes/pages, public sharing, self-signup, data export/deletion, homepage,
  CSRF, and design-rule tests plus full CI. Confirm no Thanksgiving files changed.
- After merge and deploy, verify deploy, health, and recent-error signals and every signed-out boundary available to
  the worker. Record signed-in multi-account or phone checks the worker cannot perform. Reopen if favoriting shares a
  recipe, an unrelated/removed account can read one, revocation is delayed, or existing public links stop working.

## Completion criteria

A signed-in Kitchen user can privately add and remove mutual friends, handle incoming requests, privately favorite
and unfavorite authorized recipes, and explicitly share or stop sharing an owned recipe with current friends. The
homepage shows separate favorites and friend-shared sections based on current authorization. Two friends can see an
active friend share while an unrelated account cannot; removal and revocation take effect on the next request.
Favoriting never shares, friends-only sharing never creates public guest access, and existing unlisted recipe URLs
and homepage workflows continue to work.
