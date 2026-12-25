"""Tests for recipe source attribution on OCR scans, manual uploads, details editing, and public shares."""

import json
import secrets
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.onboarding import Consent
from apps.kitchen.public_sharing import PublicRecipeShares, SharedRecipe, shared_recipe_pdf
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id
from recipe_ocr_service import RecipeOCRService


class RecipeAttributionTests(unittest.TestCase):
    def setUp(self):
        import api

        self.api = api
        self.old_db = api.db
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "attribution.db"))
        self.db.init()
        api.db = self.db

        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.cook = self.db.create_user("cook@example.test", "Cook", "x")
        invites = Invitations(self.db)
        made = invites.create("kitchen", "cook@example.test", "Cook", self.owner)
        invites.accept(made["token"], "cook@example.test", self.cook)
        Consent(self.db).accept(self.cook, True, True)

    def tearDown(self):
        self.api.db = self.old_db
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _client_for(self, user_id):
        client = TestClient(self.api.app, raise_server_exceptions=False)
        token = secrets.token_urlsafe(16)
        self.db.create_session(
            user_id,
            self.api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_ocr_details_normalization_extracts_valid_source_and_rejects_bad_urls(self):
        details = RecipeOCRService._normalize_details({
            "servings": "4",
            "source": "  NYT Cooking — Melissa Clark  ",
            "source_url": "https://cooking.nytimes.com/recipes/1234",
        })
        self.assertEqual("NYT Cooking — Melissa Clark", details["source"])
        self.assertEqual("https://cooking.nytimes.com/recipes/1234", details["source_url"])

        bad = RecipeOCRService._normalize_details({
            "source": "King Arthur Baking",
            "source_url": "javascript:alert(1)",
        })
        self.assertEqual("King Arthur Baking", bad["source"])
        self.assertEqual("", bad["source_url"])

    def test_sync_populates_attribution_from_ocr_or_upload_and_preserves_owner_edits(self):
        project = self.db.add_project("Recipes", "Kitchen")
        action_id = self.db.add_recommended_action(project, "Import")

        token = set_current_user_id(self.cook)
        try:
            # 1. Auto-detected OCR source when upload attribution is blank.
            ocr_group = self.db.create_recipe_image_group(project, action_id, "Pasta", layout="single")
            self.db.upsert_recipe_extraction(
                ocr_group, "extracted", "1 lb pasta", "Boil pasta.",
                json.dumps([{"title": "Garlic Pasta", "type": "main", "ingredients": ["1 lb pasta"], "instructions": ["Boil pasta."]}]),
                "{}", "",
                json.dumps({"source": "EveryPlate", "source_url": "https://www.everyplate.com/recipes/pasta"}),
            )
            # 2. Manual upload attribution takes precedence over OCR source.
            manual_group = self.db.create_recipe_image_group(
                project, action_id, "Pie", layout="single", source_attribution="Grandma's recipe box"
            )
            self.db.upsert_recipe_extraction(
                manual_group, "extracted", "2 apples", "Bake pie.",
                json.dumps([{"title": "Apple Pie", "type": "main", "ingredients": ["2 apples"], "instructions": ["Bake pie."]}]),
                "{}", "",
                json.dumps({"source": "Handwritten card", "source_url": ""}),
            )
            self.db.sync_recipe_complete_meals_from_extractions()
            meals = {m["title"]: dict(m) for m in self.db.get_recipe_complete_meals()}
            self.assertEqual("EveryPlate", meals["Garlic Pasta"]["source_attribution"])
            self.assertEqual("https://www.everyplate.com/recipes/pasta", meals["Garlic Pasta"]["source_url"])
            self.assertEqual("Grandma's recipe box", meals["Apple Pie"]["source_attribution"])

            # 3. Owner edits persist across re-sync.
            pasta_id = meals["Garlic Pasta"]["id"]
            self.assertTrue(self.db.update_recipe_complete_meal_attribution(
                pasta_id, "Edited Source", "https://example.com/garlic-pasta"
            ))
            self.db.sync_recipe_complete_meals_from_extractions()
            updated = dict(self.db.get_recipe_complete_meal(pasta_id))
            self.assertEqual("Edited Source", updated["source_attribution"])
            self.assertEqual("https://example.com/garlic-pasta", updated["source_url"])
        finally:
            reset_current_user_id(token)

    def test_recipe_page_details_edit_and_public_share_display_attribution(self):
        token = set_current_user_id(self.cook)
        try:
            meal_id = self.db.create_saved_recipe_meal(
                "Sourdough Focaccia", "500g flour\n400g water", "Mix, fold, and bake at 450F.", visibility="private"
            )
            CookbookStore(self.db).sync()
        finally:
            reset_current_user_id(token)

        client = self._client_for(self.cook)
        res = client.post(
            f"/apps/recipes/meals/{meal_id}/details",
            data={
                "title": "Sourdough Focaccia",
                "ingredients_text": "500g flour\n400g water",
                "instructions_text": "Mix, fold, and bake at 450F.",
                "source_attribution": "King Arthur Baking",
                "source_url": "https://www.kingarthurbaking.com/recipes/focaccia",
            },
            follow_redirects=False,
        )
        self.assertEqual(303, res.status_code)

        recipe_html = client.get(f"/apps/recipes/meals/{meal_id}").text
        self.assertIn("King Arthur Baking", recipe_html)
        self.assertIn("https://www.kingarthurbaking.com/recipes/focaccia", recipe_html)

        library_html = client.get("/apps/recipes/library").text
        self.assertIn("King Arthur Baking", library_html)

        # Public share snapshot & PDF carry the original source attribution cleanly.
        shares = PublicRecipeShares(self.db, secret_key="test-secret")
        shares.choose_cookbook_default("public", user_id=self.cook)
        share_token = shares.enable(meal_id, attribution="Cook", user_id=self.cook)
        self.assertTrue(share_token)
        public_html = TestClient(self.api.app).get(f"/recipes/shared/{share_token}").text
        self.assertIn("Original source:", public_html)
        self.assertIn("King Arthur Baking", public_html)

        snapshot = shares.active_snapshot(meal_id, user_id=self.cook)
        self.assertEqual("King Arthur Baking", snapshot.source_attribution)
        self.assertTrue(shared_recipe_pdf(snapshot).startswith(b"%PDF"))

        # Legacy snapshots without source_attribution still deserialize cleanly.
        legacy = SharedRecipe.from_json(json.dumps({
            "title": "Old", "ingredients": "Salt", "instructions": "Cook",
            "yield_text": "", "prep_time": "", "cook_time": "", "attribution": "Cook",
        }))
        self.assertEqual("", legacy.source_attribution)
        self.assertEqual("", legacy.source_url)


if __name__ == "__main__":
    unittest.main()
