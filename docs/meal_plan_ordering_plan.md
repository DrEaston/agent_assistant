# Weekly meal plan and Sprouts ordering plan

Studio #116. Each week Dieter suggests next week's dinners from the recipe library; Curtis keeps or swaps each one on
his phone and taps one button. That puts the meals on This week, builds the shopping list, and opens a Sprouts cart
on Instacart with the ingredients in it. He reviews the cart and checks out himself. Dieter never checks out or pays.

## Where it goes

Intake: this is part of what Kitchen already does (recipe library, This week, shopping lists, meal feedback), so it
goes in Kitchen. New code lives in `apps/kitchen/planner/` (its own `store.py`, routes and templates), and uses the
existing shopping list store (`apps/kitchen/shopping/store.py`) rather than a second list format. No new app, nothing
in `core/` except, if needed, a missing design-system piece.

Mission check (`docs/mission.md`): Kitchen is a weekly-use app, and "he stays in charge" holds: Dieter proposes the
meals, he approves them, and the money step (checkout) is always his on Instacart.

## What exists to build on

- Recipe library: `recipe_complete_meals` and `recipe_components`, with search (`kitchen_search_recipes`).
- This week: `recipe_meal_plan_items` (pending meals, `cooked_at` once cooked) and `week_page` in
  `apps/kitchen/pages.py`. Meals have no day of the week; the plan is a set of dinners, not a calendar.
- Feedback after cooking: `recipe_meal_feedback` (free text per cooked meal).
- Shopping lists: built live from the meals' current recipes, by aisle (`apps/kitchen/shopping_list.py`), with
  checkmarks, typed-in extras and items linked from other apps. `is_staple()` already puts spices and baking basics in
  a "Check the pantry" section.
- Connector: `kitchen_get_shopping_list` already returns every item with its amount, so a Claude chat with the
  Instacart connector can already fill a Sprouts cart from a list. Phase 4 adds a shortcut tool for "this week's list".
- Push and timed jobs: `core/notify` (`add_tick` runs hourly per person; `post()` with a key never posts twice).

## How Instacart ordering works

Sprouts has no developer API; its online orders run through Instacart. The Instacart Developer Platform (free API
key) has one call Dieter needs: `POST /idp/v1/products/products_link` with a title and line items (name, and
quantity and unit as `line_item_measurements`). It returns a link to an Instacart shopping-list page. Opening it on his
phone opens the Instacart app; he picks the store (Sprouts, Chandler), delivery or pickup, reviews the cart and checks
out. The API doesn't preselect a store, so delivery-or-pickup and the store are chosen on Instacart, not in Dieter.

- Development key: `https://connect.dev.instacart.tools`; production: `https://connect.instacart.com`.
- The key is a secret (`INSTACART_API_KEY`, read from the environment, added to `.env.example` without a value). Only
  Curtis can sign up for it and add it to Cloud Run; he'll be asked with the exact steps when Phase 3 starts.
- Without a key, the button is hidden and the list still works as today (and the chat route still works).
- Line items come from the list: unchecked items only, minus anything marked "have it" (Phase 2), using the amount
  the list already shows. Amounts Dieter can't turn into a quantity and unit go as quantity 1 with the full text as
  `display_text`.

Source: Instacart Developer Platform, "Create shopping list page"
(https://docs.instacart.com/developer_platform_api/api/products/create_shopping_list_page).

## Phases

Each phase is one pull request with tests (temporary databases, no network; the Instacart call is faked).

1. **Suggest the week.** A pure planner function and a `kitchen_week_proposals` table (made on first use). It picks
   the agreed number of dinners from complete meals in the library: nothing cooked or planned in the last 14 days,
   meals he gave good feedback ranked higher, meals he said he didn't like left out, and some variety (not three
   chicken dinners). A proposal page (`/apps/recipes/plan`) shows each suggestion with Keep and Swap (swap shows the
   next best choice); "Use this plan" puts the kept meals on This week and makes the week's shopping list. On the
   chosen day, the hourly tick posts one push, "Here's next week's meals", linking to that page. No training-load input
   yet.
2. **Pantry staples.** A "have it" mark on a shopping list item, remembered per person (`kitchen_pantry` table, by item
   key). Items marked "have it" are left off future lists' order and shown in the "Check the pantry" section, with an
   easy undo. Spices and baking basics stay in that section as today.
3. **Order on Instacart.** An "Order on Instacart" button on the shopping list (and after "Use this plan") that calls
   `products_link` with the list's items and opens the returned link. The link is saved on the list so tapping again
   doesn't make a new one unless the list changed. Dieter only creates the page: it never checks out or pays.
4. **Chat route and polish.** A `kitchen_week_list` connector tool returning this week's list as plain items (name,
   amount, aisle) so Claude or ChatGPT with an Instacart connector can fill a cart directly. Optional, later: lean on
   Trainer (more carbs before hard days) if he wants it; it would read Trainer through `core/`, never by importing
   Trainer's folder.

## Decisions for Curtis (asked on Studio #116)

1. Which day the plan arrives (recommended: Saturday morning, before a weekend shop).
2. How many dinners a week (recommended: 4, leaving room for leftovers and eating out).
3. Dinners only, or lunches and breakfasts too (recommended: dinners only to start).

Delivery or pickup isn't a Dieter setting: he picks it on Instacart each time. Phase 1 waits for decisions 1-3;
Phase 2 doesn't depend on them. Phase 3 waits for the Instacart key.

## What this doesn't do

- Check out, pay, or store any payment or Instacart account details.
- Change Thanksgiving (`apps/kitchen/thanksgiving/`).
- Delete or rewrite existing meals, lists or feedback: all tables are new and additive.
