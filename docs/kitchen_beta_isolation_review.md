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

**Correction, Dec 17 (part 2):** the first version of this probe never accepted Kitchen's privacy and beta terms
(#257) for the made-up cook. Every page then sent the cook to the terms step and every form was refused for the same
reason, so the 17 page and 29 form checks only proved that the terms step works. The connector-tool checks were
real (they don't go through sign-in). The probe now accepts the terms for the cook first, and a new control check
fails if the cook is ever stopped at the terms step again, so the page and form checks reach Kitchen itself.

**What the corrected probe found:** one hole. "Remove from meal plan" (`/apps/recipes/meal-plan/<n>/remove`) removed
whichever entry had that number, so an invited cook could take the owner's planned meals off the owner's plan (it
showed nothing of the owner's; it only changed it). "Mark cooked" had the same unchecked save, but its page looks the
entry up for the signed-in person first, so it was refused. Both saves now touch only the signed-in person's own
entry (`database.py`), with background jobs, which run with nobody signed in, working as before. Every other page
and form passed once the probe really reached them. No cooks have been invited yet, so nothing on the live site was
affected.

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
   imports and the AI steps (they need a model), media files and backups. Ask Dieter's chat and memory as a cook
   are part 2, below.
4. **Per-person AI limits and deletion requests** are still phase 1 design work; nothing here builds them.

## Part 2: Ask Dieter, the Chat page and Memory (Dec 17)

Test: `tests/test_studio_236_ask_dieter_memory_probe.py`, on every pull request.

The owner keeps two memory notes (one standard, one private), a Chat page conversation, an Ask Dieter exchange and a
message in the older chat, each with a marker word. Signed in as the Kitchen-only cook (past the terms step), the
test:

- opens 8 pages: the Chat list, the owner's conversation and its "since" feed, Memory, Memory import, the memory
  unlock status, the older chat history and Notifications;
- sends Ask Dieter twice from Kitchen pages, warms it, uses the older chat, starts a chat, sends into the owner's
  conversation, starts and deletes one (the owner's);
- sends 10 Memory forms with the owner's note numbers: add, keep, edit (both notes), forget (both notes), export,
  import, unlock, lock;
- reads the memory notes Ask Dieter, the Memory page and the assistants would be handed, as the cook;
- calls the four memory connector tools with the owner's note numbers (list, search with the marker, forget both,
  remember).

Ask Dieter's answer is replaced by one that repeats the memory notes it would get, so a leak through the chat's
context would show without calling a model. A control check confirms the owner sees the marker in the same places.

What it shows on current `main`: a Kitchen-only account is turned away from Ask Dieter, the Chat page, Memory and
Notifications before anything runs (they aren't Kitchen addresses, `PILOT_APP_PATHS` in `api.py`). Kitchen pages
show the cook the Kitchen app only. The memory notes, search and tools answer for the signed-in person alone, so
the cook's own memory is empty of the owner's notes even where it is reached directly.

Worth knowing for phase 1:

1. **Ask Dieter is off for invited cooks today.** If the beta should let cooks ask Dieter about their recipes,
   `/api/dieter/action` has to be opened to them on purpose, and this test then checks that it still shows them
   nothing of the owner's. Its chat tools reach every app (Kitchen, Assistant, Trainer, Logbook, memory), so that
   change needs its own review of which tools a cook's chat is offered.
2. **The connector lists every app's tools to any signed-in account.** Owner-only tools (Studio, data look-ups,
   Trainer's AI tools) refuse a non-admin when called, and the per-person stores answer with the caller's own data,
   but the list itself isn't trimmed to the apps someone was invited into. Not a leak found here; a tidy-up for
   phase 1 so a cook's ChatGPT or Claude sees only Kitchen.

## Next in phase 0

The written privacy, consent, deletion and per-person AI-limit design. Phase 1 (the Kitchen closed beta) follows Curtis's answers on #236:
invite-only Kitchen beta, no store app yet, free first.
