# Kitchen beta: can an invited cook reach the owner's things? (Studio #236, phase 0)

Phase 0 of `docs/apps_for_others_plan.md`: checks with made-up accounts only. Nothing here changes a page, saves
anything new or invites anyone. Written Dec 17, 2026.

## The short version

An invited Kitchen cook who knows (or guesses) the owner's recipe, meal-part, meal-plan and shopping-list numbers
gets nothing of the owner's back, and changes nothing of the owner's, through any Kitchen page, form or connector
tool tried. That is now a test (`tests/test_studio_236_kitchen_isolation_probe.py`) that runs on every pull
request, so a future change that opens a hole fails before it merges.

## What was tried

Two made-up accounts: an owner (admin) and a cook invited into Kitchen only. The owner has a private recipe with a
meal part, a meal-plan entry, a shopping list with a typed-in item and a cooking note, all carrying a marker word.
Signed in as the cook, the test then:

- opens 17 Kitchen pages with the owner's numbers (recipe, details, meal part, library, plan, import, shopping
  lists, one list and its live state, and the internal library and list addresses the Thanksgiving service uses);
- sends 29 Kitchen forms with the owner's numbers: cooking note, variation, ingredient sections, add to plan,
  favourite, share and unshare (recipe and meal part, both form and API), remove or mark cooked on the plan, and
  every shopping-list action (check, pantry, add and delete typed-in items, linked items, add and remove meals and
  dishes, rename, done, reopen, delete, and a new list built from the owner's meal-plan entry);
- asks for a shopping preview and an amounts analysis of the owner's meal part;
- tries to edit the owner's recipe and restore its history;
- makes 16 calls to the 14 Kitchen connector tools that take an id or search (lists, this week's list, read, add, check,
  remove, finish, search, read recipe, cooking note, share, revoke, history, propose a change).

After every step the test checks that no answer contains the marker and that the owner's list, typed-in items,
ticks, recipe, meal part, meal plan, cooking note, shares, favourites and change history are exactly as before. A
control test checks the owner does see the marker on the same pages and tools, so the checks can't pass just
because the marker never shows anywhere.

Result: every check passes on current `main`.

## Why it holds (from the code)

- Every Kitchen read goes through the data layer's "whose request is this" (`database.set_current_user_id`), with
  owner columns on recipes, meal parts, the meal plan, shopping lists and the change log, and an explicit share table
  for recipes (#142, #144).
- Every shopping-list action first loads the list for the signed-in person (`require_list`), which returns
  nothing for someone else's list; connector tools do the same through `_list`.
- Connector calls check Kitchen membership first, and a removed member loses tools, sessions and shares at once
  (#170).

## What this didn't cover, and what to keep in mind

1. **"Nobody signed in" means "see everything".** The data layer's rule is `(no user OR user_id = me)`. That's
   deliberate, so background jobs work for the household, but any new background job that runs for one person
   must set that person first, or it will read everyone's Kitchen data. Worth a line in each new job's review.
2. **The Thanksgiving archive** (`/thanksgiving`) copies the plan from the Thanksgiving service the first time a
   person opens it, asking the service as that person. The service's own per-person rules weren't checked here (it
   is being retired). The shareable menu pages are public on purpose.
3. **Not tested here:** a real phone browser signing up, in and out (the #262 walkthrough folded into #236), photo
   imports and the AI steps (they need a model), media files and backups, and Ask Dieter's chat as a cook (covered
   by the persona work in `docs/personal_ai_framework_plan.md`).
4. **Per-person AI limits and deletion requests** are still phase 1 design work; nothing here builds them.

## Next in phase 0

The same probe for Ask Dieter's chat and memory as a Kitchen-only cook, then the written privacy, consent,
deletion and per-person AI-limit design. Phase 1 (the Kitchen closed beta) follows Curtis's answers on #236:
invite-only Kitchen beta, no store app yet, free first.
