"""Today (the home page) and Kitchen's new pages: recipe parsing, filters, and that the pages render."""

import unittest
from datetime import date, datetime

from apps.kitchen import pages
from apps.launcher import today


class RecipeParsingTests(unittest.TestCase):
    def test_two_and_four_serving_amounts_split_out(self):
        rows, pantry, has_servings = pages.ingredient_rows([
            "White Rice (3/4 cup | 1 1/2 cups)", "Garlic (2 cloves | 4 cloves)", "Kosher Salt", "Butter", "",
        ])
        self.assertTrue(has_servings)
        self.assertEqual(rows[0], {"name": "White Rice", "two": "3/4 cup", "four": "1 1/2 cups"})
        self.assertEqual(pantry, ["Kosher Salt", "Butter"])

    def test_plain_recipes_keep_their_lines(self):
        rows, pantry, has_servings = pages.ingredient_rows(["- 500 g bread flour", "Salt"])
        self.assertFalse(has_servings)
        self.assertEqual([r["name"] for r in rows], ["500 g bread flour", "Salt"])
        self.assertEqual(pantry, [])

    def test_steps_drop_numbers_and_bold_times(self):
        steps = pages.steps("1. Simmer until tender, 15-20 minutes.\n\n2) Rest <covered> 5 min")
        self.assertEqual(len(steps), 2)
        self.assertEqual(str(steps[0]["html"]), "Simmer until tender, <strong>15-20 minutes</strong>.")
        self.assertIn("&lt;covered&gt;", str(steps[1]["html"]))  # recipe text is escaped
        self.assertIn("<strong>5 min</strong>", str(steps[1]["html"]))

    def test_tip_block_is_expandable_and_not_numbered_as_steps(self):
        instructions = (
            "Tips for fluffy, tender rolls:\n"
            "- Weigh the flour for consistent results.\n"
            "- Let the dough become soft and tacky.\n\n"
            "Directions:\n1. Mix the dough.\n2. Shape and bake the rolls."
        )
        meal = {"id": 7, "display_title": "Rolls", "display_instructions_text": instructions}
        html = pages.recipe_page(meal=meal, sections=[]).body.decode()

        self.assertIn("<summary>Tips for fluffy, tender rolls</summary>", html)
        self.assertNotIn("<details class=\"card\" aria-label=\"Tips for fluffy, tender rolls\" open", html)
        self.assertEqual([step["text"] for step in pages.steps(instructions)],
                         ["Mix the dough.", "Shape and bake the rolls."])
        self.assertIn("2 steps", html)
        self.assertNotIn(">Directions:</span>", html)

    def test_chips_only_for_common_kinds(self):
        rows = pages.library_rows([
            {"id": 1, "display_title": "Chicken bowls"}, {"id": 2, "display_title": "Chicken soup"},
            {"id": 3, "display_title": "Pork chops"},
        ])
        labels = [c["label"] for c in pages.chips_for(rows)]
        self.assertIn("Chicken", labels)
        self.assertNotIn("Pork", labels)


class PageRenderTests(unittest.TestCase):
    def test_signed_in_bake_gallery_has_accessible_header_and_scoped_controls(self):
        meal = {"id": 7, "display_title": "Sourdough", "display_instructions_text": ""}
        author_post = {
            "id": "bake-author", "image_url": "/kitchen/bakes/bake-author/image", "caption": "First loaf",
            "visibility": "private", "is_author": True, "can_moderate": False,
            "can_select_header": False, "is_header": False,
        }
        owner_post = dict(author_post, id="bake-header", image_url="/kitchen/bakes/bake-header/image",
                          caption="Golden sourdough", visibility="public", is_author=False,
                          can_moderate=True, can_select_header=True, is_header=True)
        html = pages.recipe_page(
            meal=meal, sections=[], bake_posts=[author_post, owner_post], bake_header=owner_post
        ).body.decode()

        self.assertIn('alt="Golden sourdough"', html)
        self.assertIn('enctype="multipart/form-data"', html)
        self.assertIn("Post your bake", html)
        self.assertIn("It stays private unless you choose", html)
        self.assertIn("/bake-author/edit", html)
        self.assertIn("/bake-author/delete", html)
        self.assertIn("/bake-header/moderate", html)
        self.assertIn('id="bake-bake-author"', html)
        self.assertNotIn("author_user_id", html)
        self.assertNotIn("media_id", html)

    def test_recipe_owner_can_choose_community_alert_delivery(self):
        meal = {"id": 7, "display_title": "Soup", "display_instructions_text": ""}
        community = {"is_owner": True, "tips": [], "proposals": [], "notification_delivery": "digest"}
        html = pages.recipe_page(meal=meal, sections=[], community=community).body.decode()
        self.assertIn("Community alerts", html)
        self.assertIn('value="digest" selected', html)
        self.assertIn('/apps/recipes/meals/7/community/notifications', html)

    def test_recipe_page_has_servings_switch_and_cook_mode(self):
        meal = {"id": 7, "display_title": "Butter chicken", "display_instructions_text": "1. Cook rice, 15 min"}
        html = pages.recipe_page(meal=meal, sections=[(None, ["Rice (3/4 cup | 1 1/2 cups)"])]).body.decode()
        self.assertIn('data-four="1 1/2 cups"', html)
        self.assertIn('id="cook-start"', html)
        self.assertIn('/apps/recipes/meal-plan/meals/7/add', html)
        self.assertIn('class="dock"', html)

    def test_recipe_page_shows_only_stats_present_in_recipe(self):
        meal = {"id": 7, "display_title": "Soup", "display_ingredients_text": "Serves: 6",
                "display_instructions_text": "Prep: 15 min\n1. Simmer gently"}
        html = pages.recipe_page(meal=meal, sections=[]).body.decode()
        self.assertIn("Recipe quick stats", html)
        self.assertIn("<dt>Prep</dt>", html)
        self.assertIn("15 min", html)
        self.assertIn("<dt>Servings</dt>", html)
        self.assertIn(">6<", html)
        self.assertNotIn("<dt>Cook</dt>", html)

    def test_recipe_cards_use_photo_or_css_placeholder(self):
        meals = [{"id": 1, "display_title": "Photo", "thumbnail_filename": "dish.jpg",
                  "thumbnail_url": "/apps/recipes/meals/1/thumbnail?v=crop"},
                 {"id": 2, "display_title": "No photo", "thumbnail_filename": "scan.pdf"}]
        html = pages.library_page(meals=meals).body.decode()
        self.assertIn('src="/apps/recipes/meals/1/thumbnail?v=crop"', html)
        self.assertIn('loading="lazy" decoding="async"', html)
        self.assertIn("recipe-card-placeholder", html)
        self.assertNotIn("/uploads/scan.pdf", html)

    def test_recipe_touch_targets_use_pill_treatment(self):
        meal = {"id": 7, "display_title": "Soup", "display_instructions_text": ""}
        html = pages.recipe_page(meal=meal, sections=[(None, ["1 onion"])]).body.decode()
        self.assertIn('class="ing ingredient-pill"', html)

    def test_recipe_on_the_plan_offers_mark_cooked(self):
        meal = {"id": 7, "display_title": "Butter chicken", "display_instructions_text": ""}
        html = pages.recipe_page(meal=meal, sections=[], plan_item={"id": 3}).body.decode()
        self.assertIn("/apps/recipes/meal-plan/3/cooked", html)
        self.assertNotIn('id="cook-start"', html)  # no steps, no cook mode

    def test_week_page_lists_plan_and_shopping(self):
        html = pages.week_page(planned=[{"id": 3, "title": "Soup", "url": "/apps/recipes/meals/9", "source_id": 9}],
                               shopping={"id": 5, "left": 2, "total": 10, "created": "Thu Nov 19"},
                               recent=[{"id": 9, "title": "Soup", "url": "/apps/recipes/meals/9"}]).body.decode()
        self.assertIn("/apps/recipes/meal-plan/3/cooked", html)
        self.assertIn("2 of 10 left", html)
        self.assertIn("/apps/recipes/meal-plan/3/cooked", html)
        self.assertIn("My favorites", html)
        self.assertIn("Shared by friends", html)
        self.assertIn("Recent recipes", html)
        self.assertNotIn("recipe-card-grid", html)

    def test_today_page(self):
        html = today.render(user_name="Curtis Easton", now=datetime(2026, 11, 22, 15, 0),
                            thanksgiving=today.thanksgiving_card({"dinner_at": "2026-11-26T16:00:00"}, [1, 2],
                                                                 date(2026, 11, 22)),
                            for_you=[{"title": f"Item {n}", "app_label": "Assistant", "url": "/apps/assistant", "posted": False}
                                     for n in range(7)]).body.decode()
        self.assertIn("Good afternoon, Curtis", html)
        self.assertIn("4 days to go", html)
        self.assertIn("Thursday · 4 PM", html)
        self.assertIn("Item 4", html)  # one list, the first five
        self.assertNotIn("Item 5", html)
        self.assertIn("See all 7", html)

    def test_today_personal_priorities_link_to_canonical_work(self):
        personal = today.personal_priorities(
            campaigns=[{"id": 1, "title": "Porsche systems", "skills": [
                {"id": 11, "title": "Safe measurement", "available": True, "quest": {"id": 3},
                 "mastery": 1, "target_mastery": 2, "xp": 5},
                {"id": 12, "title": "Locked work", "available": False, "quest": {"id": 4},
                 "mastery": 0, "target_mastery": 2, "xp": 0},
            ]}],
            projects=[
                {"id": 24, "name": "AI lab", "next": "Choose the first evaluation", "waiting_on": "nobody",
                 "url": "/projects/24", "actions": [{"id": 241, "action": "Choose the first evaluation", "owner": "user"}]},
                {"id": 23, "name": "Porsche", "next": "Agent is researching", "waiting_on": "claude",
                 "url": "/projects/23"},
            ],
        )
        html = today.render(user_name="Curtis", now=datetime(2026, 12, 20, 9), personal=personal).body.decode()
        self.assertNotIn('/academy/1/chapter/11', html)
        self.assertIn('href="/academy"', html)
        self.assertEqual(1, html.count("Safe measurement"))  # Only the app tile
        self.assertIn("Choose the first evaluation", html)
        self.assertIn('/projects/24/actions/241', html)
        self.assertNotIn("Agent is researching", html)

    def test_personal_priorities_skip_board_flags_unassigned_work_and_future_steps(self):
        result = today.personal_priorities(projects=[
            {"id": 1, "name": "Waiting", "waiting_on": "you", "waiting_note": "Choose a direction"},
            {"id": 2, "name": "Ready", "waiting_on": "nobody", "next": "Run the experiment"},
            {"id": 3, "name": "Agent work", "waiting_on": "claude", "next": "Write the report"},
            {"id": 4, "name": "Work", "waiting_on": "nobody", "actions": [
                {"id": 5, "action": "Later", "owner": "human", "not_before": "2027-02-01"},
                {"id": 6, "action": "Decide", "owner": "human", "not_before": "2027-01-01"}]},
        ], today=date(2027, 1, 1))
        self.assertEqual(result["projects"], [{"project": "Work", "title": "Decide", "url": "/projects/4/actions/6"}])

    def test_today_explains_empty_personal_state_and_keeps_morning_review_separate(self):
        html = today.render(user_name="Curtis", now=datetime(2026, 12, 20, 9), studio={},
                            morning={"ready": True, "changes": 2, "decisions": 1}).body.decode()
        self.assertNotIn("Your next move", html)
        self.assertNotIn("Morning review ready", today.render(user_name="", now=datetime(2027, 1, 1),
                         morning={"ready": True, "changes": 5, "decisions": 0}).body.decode())
        self.assertIn('/apps/issues/morning', html)
        self.assertIn("Morning review ready", html)


class TodayHelperTests(unittest.TestCase):
    def test_thanksgiving_card_counts_down_then_disappears(self):
        plan = {"dinner_at": "2026-11-26T16:00:00"}
        self.assertEqual(today.thanksgiving_card(plan, [], date(2026, 11, 25))["countdown"], "Tomorrow")
        self.assertTrue(today.thanksgiving_card(plan, [], date(2026, 11, 26))["is_today"])
        self.assertIsNone(today.thanksgiving_card(plan, [], date(2026, 11, 27)))
        self.assertIsNone(today.thanksgiving_card(None, [], date(2026, 11, 22)))

    def test_greetings(self):
        self.assertEqual(today.greeting(datetime(2026, 1, 1, 8)), "Good morning")
        self.assertEqual(today.greeting(datetime(2026, 1, 1, 18)), "Good evening")


if __name__ == "__main__":
    unittest.main()


class ThanksgivingIngredientFixTests(unittest.TestCase):
    def test_plain_butter_becomes_unsalted(self):
        from apps.kitchen.thanksgiving.store import UNSALTED_BUTTER
        fix = lambda line: UNSALTED_BUTTER.sub(r"\1unsalted butter", line)
        self.assertEqual(fix("1 1/2 sticks butter"), "1 1/2 sticks unsalted butter")
        self.assertEqual(fix("4 tbsp butter (or skimmed turkey fat)"), "4 tbsp unsalted butter (or skimmed turkey fat)")
        self.assertEqual(fix("5 tbsp unsalted butter"), "5 tbsp unsalted butter")
        self.assertEqual(fix("2 tbsp salted butter"), "2 tbsp salted butter")

    def test_russet_and_yukon_stay_separate_on_the_list(self):
        from apps.kitchen.thanksgiving import planner
        dish = {"id": 1, "name": "Mash", "category": "side", "scale": 1.0,
                "ingredients_text": "2 lb russet potatoes\n2 lb Yukon Gold potatoes\n1 stick unsalted butter\n2 tbsp unsalted butter, melted",
                "instructions_text": ""}
        items = {i["text"]: i.get("amount") for s in planner.build_grocery_list([dish], []) for i in s["items"]}
        self.assertEqual(items.get("Russet potatoes"), "2 lb")
        self.assertEqual(items.get("Yukon Gold potatoes"), "2 lb")
        self.assertIn("Unsalted butter", items)
