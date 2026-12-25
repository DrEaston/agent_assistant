"""Studio #309 public recipe share policy."""

import io
import tempfile
import unittest
from datetime import datetime, timedelta
from dataclasses import FrozenInstanceError
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import fitz
from PIL import Image

from apps.kitchen.bakes import BakePosts
from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.community import RecipeCommunity
from apps.kitchen.public_sharing import PublicRecipeShares, SharedRecipe, shared_recipe_pdf
from core.media.store import Blobs, MediaStore
from database import Database, reset_current_user_id, set_current_user_id
from fastapi.testclient import TestClient
from unittest.mock import patch


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio309PublicRecipeSharingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "public-sharing.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.recipient = self.db.create_user("recipient@example.com", "Recipient", "x")
        with AsUser(self.owner):
            self.recipe_id = self.db.create_saved_recipe_meal(
                "Synthetic sourdough", "Yield: 2\n500 g flour\nPrivate-looking ingredient",
                "Prep time: 30 minutes\nCook time: 1 hour\nBake it", "private",
            )
            CookbookStore(self.db).save_cooking_note("meal", self.recipe_id, "Never publish this note")
        self.shares = PublicRecipeShares(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_private_by_default_and_only_owner_can_preview_or_publish(self):
        self.assertIsNone(self.shares.lookup(str(self.recipe_id)))
        self.assertIsNone(self.shares.lookup("guessed-token-that-is-long-enough-123456789"))
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.preview(self.recipe_id, "By Recipient"))
            self.assertIsNone(self.shares.publish(self.recipe_id, "By Recipient"))
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", self.recipe_id, self.recipient, "view"))
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.publish(self.recipe_id, "By Recipient"))

    def test_token_is_hashed_and_snapshot_is_immutable_and_allowlisted(self):
        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Shared by Synthetic Cook")
            self.assertTrue(token)
            stored = self.db.connect().execute(
                "SELECT * FROM recipe_public_shares WHERE recipe_id = ?", (self.recipe_id,)
            ).fetchone()
            self.assertNotEqual(token, stored["token_hash"])
            self.assertNotIn(token, stored["snapshot_json"])
            self.assertNotIn("Never publish this note", stored["snapshot_json"])
            self.db.update_recipe_complete_meal_edits(
                self.recipe_id, title="Privately edited title", ingredients_text="Secret edit"
            )
        snapshot = self.shares.lookup(token)
        resolved_snapshot, resolved_recipe_id = self.shares.resolve(token)
        self.assertEqual(self.recipe_id, resolved_recipe_id)
        self.assertEqual(snapshot, resolved_snapshot)
        self.assertEqual("Synthetic sourdough", snapshot.title)
        self.assertIn("500 g flour", snapshot.ingredients)
        self.assertEqual("2", snapshot.yield_text)
        self.assertEqual("30 minutes", snapshot.prep_time)
        self.assertEqual("1 hour", snapshot.cook_time)
        self.assertEqual("Shared by Synthetic Cook", snapshot.attribution)
        self.assertEqual(
            {
                "title", "ingredients", "instructions", "yield_text", "prep_time",
                "cook_time", "attribution", "source_attribution", "source_url",
            },
            set(snapshot.__dataclass_fields__),
        )
        with self.assertRaises(FrozenInstanceError):
            snapshot.title = "Changed"

    def test_replace_and_revoke_immediately_invalidate_old_tokens(self):
        with AsUser(self.owner):
            first = self.shares.publish(self.recipe_id, "First attribution")
            second = self.shares.publish(self.recipe_id, "Second attribution")
            self.assertNotEqual(first, second)
            self.assertIsNone(self.shares.lookup(first))
            self.assertEqual("Second attribution", self.shares.lookup(second).attribution)
            self.assertTrue(self.shares.revoke(self.recipe_id))
            self.assertFalse(self.shares.revoke(self.recipe_id))
            self.assertIsNone(self.shares.lookup(second))

    def test_non_owner_cannot_replace_or_revoke_an_owner_link(self):
        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Owner approved")
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.publish(self.recipe_id, "Cross-account attempt"))
            self.assertFalse(self.shares.revoke(self.recipe_id))
        self.assertEqual("Owner approved", self.shares.lookup(token).attribution)

    def test_active_snapshot_is_owner_only_and_does_not_reveal_token(self):
        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Owner approved")
            active = self.shares.active_snapshot(self.recipe_id)
        self.assertEqual("Owner approved", active.attribution)
        self.assertNotIn(token, repr(active))
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.active_snapshot(self.recipe_id))

    def test_owner_controls_publish_copy_share_replace_and_revoke(self):
        import api

        session = "owner-session"
        self.db.create_session(
            self.owner, api.hash_session_token(session), (datetime.utcnow() + timedelta(days=1)).isoformat()
        )
        client = TestClient(api.app, follow_redirects=False)
        client.cookies.set(api.SESSION_COOKIE_NAME, session)
        with patch.object(api, "db", self.db):
            preview = client.get(f"/apps/recipes/meals/{self.recipe_id}/public-share")
            self.assertEqual(200, preview.status_code)
            self.assertIn("Recipient preview", preview.text)
            self.assertNotIn("Never publish this note", preview.text)

            published = client.post(
                f"/apps/recipes/meals/{self.recipe_id}/public-share/publish",
                data={"attribution": "Synthetic Baker"},
            )
            self.assertEqual(303, published.status_code)
            self.assertIn("token=", published.headers["location"])
            shown = client.get(published.headers["location"])
            self.assertIn("This recipe is public", shown.text)
            self.assertIn("Revoke and replace link", shown.text)
            self.assertIn("navigator.share", shown.text)
            self.assertIn("clipboard.writeText", shown.text)

            revoked = client.post(f"/apps/recipes/meals/{self.recipe_id}/public-share/revoke")
            self.assertEqual(303, revoked.status_code)
            self.assertIsNone(self.shares.active_snapshot(self.recipe_id, self.owner))

    def test_shared_recipient_does_not_get_owner_share_action_or_manage_page(self):
        import api

        with AsUser(self.owner):
            self.db.share_recipe("meal", self.recipe_id, self.recipient, "view")
        session = "recipient-session"
        self.db.create_session(
            self.recipient, api.hash_session_token(session), (datetime.utcnow() + timedelta(days=1)).isoformat()
        )
        client = TestClient(api.app, follow_redirects=False)
        client.cookies.set(api.SESSION_COOKIE_NAME, session)
        with patch.object(api, "db", self.db):
            page = client.get(f"/apps/recipes/meals/{self.recipe_id}")
            self.assertEqual(200, page.status_code)
            self.assertNotIn(f"/apps/recipes/meals/{self.recipe_id}/public-share", page.text)
            manage = client.get(f"/apps/recipes/meals/{self.recipe_id}/public-share")
            self.assertEqual(404, manage.status_code)

    def test_signed_out_public_page_is_complete_minimal_and_noindex(self):
        import api

        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Synthetic Baker")
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            page = client.get(f"/recipes/shared/{token}")
        self.assertEqual(200, page.status_code)
        self.assertEqual("noindex, nofollow, noarchive", page.headers["x-robots-tag"])
        for text in ("Synthetic sourdough", "Synthetic Baker", "Yield", "2", "Prep", "30 minutes",
                     "Cook", "1 hour", "500 g flour", "Bake it"):
            self.assertIn(text, page.text)
        self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', page.text)
        self.assertIn(f'href="/kitchen/signup?return_to=/recipes/shared/{token}"', page.text)
        self.assertIn(f'href="/login?next=/recipes/shared/{token}"', page.text)
        self.assertIn('aria-label="Kitchen signup"', page.text)
        self.assertIn('for="dismiss-signup"', page.text)
        self.assertIn("Dismiss<span", page.text)
        self.assertIn("Sign up with your email", page.text)
        self.assertIn('href="/forgot-password"', page.text)
        self.assertNotIn("owner approves", page.text)
        self.assertNotIn("Never publish this note", page.text)
        self.assertNotIn('class="dock', page.text)
        self.assertNotIn("Ask Deeter", page.text)
        self.assertNotIn("public-share/revoke", page.text)

    def test_shared_page_and_pdf_keep_tips_out_of_numbered_steps(self):
        import api

        instructions = (
            "Tips for fluffy, tender rolls:\n- Weigh the flour.\n- Use ripe starter.\n\n"
            "1. Mix the dough.\n2. Bake the rolls."
        )
        with AsUser(self.owner):
            self.db.update_recipe_complete_meal_edits(self.recipe_id, instructions_text=instructions)
            token = self.shares.publish(self.recipe_id, "Synthetic Baker")
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            page = client.get(f"/recipes/shared/{token}")
        self.assertIn("<summary>Tips for fluffy, tender rolls</summary>", page.text)
        self.assertNotIn("<li>Tips for fluffy, tender rolls:</li>", page.text)

        recipe = SharedRecipe("Rolls", "Flour", instructions, "", "", "", "")
        document = fitz.open(stream=shared_recipe_pdf(recipe), filetype="pdf")
        text = "\n".join(page.get_text() for page in document)
        document.close()
        self.assertIn("Tips for fluffy, tender rolls", text)
        self.assertIn("1. Mix the dough.", text)
        self.assertNotIn("1. Tips for fluffy, tender rolls:", text)

    def test_public_page_escapes_hostile_snapshot_text_and_does_not_write(self):
        import api

        with AsUser(self.owner):
            self.db.update_recipe_complete_meal_edits(
                self.recipe_id,
                title='<script>alert("title")</script>',
                ingredients_text='<img src=x onerror=alert("ingredient")>',
                instructions_text='<b onclick=alert("step")>Step</b>',
            )
            token = self.shares.publish(self.recipe_id, '<svg onload=alert("name")>')
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db), patch.object(self.db, "_commit") as commit:
            page = client.get(f"/recipes/shared/{token}")
        self.assertEqual(200, page.status_code)
        self.assertNotIn("<script>", page.text)
        self.assertNotIn("<img", page.text)
        self.assertNotIn("<svg", page.text)
        self.assertNotIn("<b onclick", page.text)
        self.assertIn("&lt;script&gt;", page.text)
        commit.assert_not_called()

    def test_public_page_hides_guessed_replaced_and_revoked_tokens_the_same_way(self):
        import api

        with AsUser(self.owner):
            replaced = self.shares.publish(self.recipe_id)
            active = self.shares.publish(self.recipe_id)
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            guessed_response = client.get("/recipes/shared/" + "g" * 43)
            replaced_response = client.get(f"/recipes/shared/{replaced}")
            with AsUser(self.owner):
                self.shares.revoke(self.recipe_id)
            revoked_response = client.get(f"/recipes/shared/{active}")
        for response in (guessed_response, replaced_response, revoked_response):
            self.assertEqual(404, response.status_code)
            self.assertEqual({"detail": "Recipe not found"}, response.json())

    def test_public_pdf_matches_snapshot_and_wraps_across_pages(self):
        import api

        long_step = "Fold the synthetic dough gently and evenly. " * 140
        with AsUser(self.owner):
            self.db.update_recipe_complete_meal_edits(
                self.recipe_id,
                title="Synthetic sourdough / test",
                ingredients_text="Yield: 2\n500 g flour\nPrep time: 30 minutes\n" + "10 g salt\n" * 80,
                instructions_text="Cook time: 1 hour\n" + long_step,
            )
            token = self.shares.publish(self.recipe_id, "Synthetic Baker")
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            page = client.get(f"/recipes/shared/{token}")
            response = client.get(f"/recipes/shared/{token}.pdf")
        self.assertEqual(200, response.status_code)
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertEqual("application/pdf", response.headers["content-type"])
        self.assertEqual('attachment; filename="synthetic-sourdough-test.pdf"', response.headers["content-disposition"])
        self.assertIn(f'href="/recipes/shared/{token}.pdf"', page.text)
        document = fitz.open(stream=response.content, filetype="pdf")
        text = "\n".join(page.get_text() for page in document)
        self.assertGreater(len(document), 1)
        for expected in ("Synthetic sourdough / test", "Synthetic Baker", "Yield: 2", "Prep: 30 minutes",
                         "Cook: 1 hour", "500 g flour", "10 g salt", "Fold the synthetic dough"):
            self.assertIn(expected, text)
        self.assertNotIn("Never publish this note", text)

    def test_public_page_projects_only_published_community_content_and_pdf_stays_recipe_only(self):
        import api

        with AsUser(self.owner):
            self.db.share_recipe("meal", self.recipe_id, self.recipient, "view")
            token = self.shares.publish(self.recipe_id, "Synthetic Baker")
        books = CookbookStore(self.db); books.sync()
        community = RecipeCommunity(self.db, books)
        tip = community.create_tip("meal", self.recipe_id, "Use <cold> water", self.owner)
        private_tip = community.create_tip("meal", self.recipe_id, "Private owner note", self.owner)
        proposal = community.create_proposal(
            "meal", self.recipe_id, "instructions_text", "Bake it twice", "A <crisper> crust", self.recipient
        )
        community.set_tip_visibility(tip["id"], "public", self.owner)
        community.publish_proposal(proposal["id"], "public", self.recipient)
        community.react(proposal["id"], self.owner, endorsed=True, helped=True)
        community.add_reply("proposal", proposal["id"], "Thanks <cook>", self.owner)

        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            page = client.get(f"/recipes/shared/{token}")
            pdf = client.get(f"/recipes/shared/{token}.pdf")
            community.set_tip_visibility(tip["id"], "private", self.owner)
            community.moderate("proposal", proposal["id"], self.owner)
            updated = client.get(f"/recipes/shared/{token}")

        self.assertIn("Tips from the recipe author", page.text)
        self.assertIn("Use &lt;cold&gt; water", page.text)
        self.assertIn("Community improvements", page.text)
        self.assertIn("A &lt;crisper&gt; crust", page.text)
        self.assertIn("1 support · 1 tried · 1 helped", page.text)
        self.assertIn("Thanks &lt;cook&gt;", page.text)
        self.assertNotIn("Private owner note", page.text)
        self.assertNotIn(b"Community improvements", pdf.content)
        self.assertNotIn("Tips from the recipe author", updated.text)
        self.assertNotIn("Community improvements", updated.text)
        self.assertEqual("noindex, nofollow, noarchive", page.headers["x-robots-tag"])

    def test_public_pdf_escapes_markup_and_fails_after_replace_or_revoke(self):
        import api

        with AsUser(self.owner):
            self.db.update_recipe_complete_meal_edits(
                self.recipe_id,
                title="<script>synthetic</script>",
                ingredients_text="<img src=x> flour",
                instructions_text="<b>Fold</b>",
            )
            replaced = self.shares.publish(self.recipe_id, "<svg>Cook</svg>")
            active = self.shares.publish(self.recipe_id, "Approved")
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            old_pdf = client.get(f"/recipes/shared/{replaced}.pdf")
            active_pdf = client.get(f"/recipes/shared/{active}.pdf")
            with AsUser(self.owner):
                self.shares.revoke(self.recipe_id)
            revoked_pdf = client.get(f"/recipes/shared/{active}.pdf")
        self.assertEqual(200, active_pdf.status_code)
        extracted = "\n".join(page.get_text() for page in fitz.open(stream=active_pdf.content, filetype="pdf"))
        self.assertIn("<script>synthetic</script>", extracted)
        self.assertIn("<img src=x> flour", extracted)
        self.assertIn("<b>Fold</b>", extracted)
        for response in (old_pdf, revoked_pdf):
            self.assertEqual(404, response.status_code)
            self.assertEqual({"detail": "Recipe not found"}, response.json())

    def test_public_bake_gallery_and_image_are_reauthorized_without_changing_pdf(self):
        import api

        media = MediaStore(self.db, Blobs(Path(self.tmp.name) / "media"))
        picture = io.BytesIO()
        Image.new("RGB", (40, 30), (120, 70, 20)).save(
            picture, "JPEG", exif=b"private camera metadata"
        )
        with AsUser(self.owner):
            item = media.add(picture.getvalue(), "Synthetic loaf", "you")
            post = BakePosts(self.db, CookbookStore(self.db), media).create(
                "meal", self.recipe_id, item["id"], self.owner, '<script>alert("caption")</script>', "public"
            )
            BakePosts(self.db, CookbookStore(self.db), media).select_header(post["id"], self.owner)
            token = self.shares.publish(self.recipe_id, "Synthetic Baker")
        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db), patch.object(api.media_connector, "store", return_value=media):
            page = client.get(f"/recipes/shared/{token}")
            image = client.get(f"/recipes/shared/{token}/bakes/{post['id']}/image")
            pdf = client.get(f"/recipes/shared/{token}.pdf")
            self.assertEqual(200, page.status_code)
            self.assertIn("Made from this recipe", page.text)
            self.assertNotIn("<script>", page.text)
            self.assertIn("&lt;script&gt;", page.text)
            self.assertEqual("public, max-age=60, must-revalidate", image.headers["cache-control"])
            self.assertNotIn(b"private camera metadata", image.content)
            self.assertNotIn(b"Synthetic loaf", pdf.content)
            with AsUser(self.owner):
                self.shares.revoke(self.recipe_id)
            self.assertEqual(404, client.get(f"/recipes/shared/{token}/bakes/{post['id']}/image").status_code)

    def test_complete_synthetic_owner_to_signed_out_security_gate(self):
        """One gate proves the public boundary from opt-in through revocation."""
        import api

        owner_session = "synthetic-owner-session"
        self.db.create_session(
            self.owner,
            api.hash_session_token(owner_session),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        owner_client = TestClient(api.app, follow_redirects=False)
        owner_client.cookies.set(api.SESSION_COOKIE_NAME, owner_session)
        anonymous_client = TestClient(api.app, follow_redirects=False)

        with patch.object(api, "db", self.db):
            preview = owner_client.get(f"/apps/recipes/meals/{self.recipe_id}/public-share")
            self.assertEqual(200, preview.status_code)
            self.assertIn("Synthetic sourdough", preview.text)
            self.assertNotIn("Never publish this note", preview.text)

            published = owner_client.post(
                f"/apps/recipes/meals/{self.recipe_id}/public-share/publish",
                data={"attribution": "Synthetic Baker"},
            )
            self.assertEqual(303, published.status_code)
            token = parse_qs(urlparse(published.headers["location"]).query)["token"][0]
            self.assertNotEqual(str(self.recipe_id), token)

            public_page = anonymous_client.get(f"/recipes/shared/{token}")
            public_pdf = anonymous_client.get(f"/recipes/shared/{token}.pdf")
            self.assertEqual(200, public_page.status_code)
            self.assertEqual(200, public_pdf.status_code)
            self.assertIn("Synthetic sourdough", public_page.text)
            self.assertIn("Synthetic Baker", public_page.text)
            self.assertNotIn("Never publish this note", public_page.text)
            pdf_text = "\n".join(
                page.get_text() for page in fitz.open(stream=public_pdf.content, filetype="pdf")
            )
            for approved in ("Synthetic sourdough", "Synthetic Baker", "500 g flour", "Bake it"):
                self.assertIn(approved, pdf_text)
            self.assertNotIn("Never publish this note", pdf_text)

            with AsUser(self.recipient):
                self.assertIsNone(self.shares.publish(self.recipe_id, "Cross-account"))
                self.assertFalse(self.shares.revoke(self.recipe_id))
            self.assertIsNone(self.shares.lookup(str(self.recipe_id)))
            self.assertEqual(404, anonymous_client.get("/recipes/shared/" + "x" * 43).status_code)
            self.assertEqual(200, anonymous_client.get(f"/recipes/shared/{token}").status_code)

            revoked = owner_client.post(f"/apps/recipes/meals/{self.recipe_id}/public-share/revoke")
            self.assertEqual(303, revoked.status_code)
            self.assertEqual(404, anonymous_client.get(f"/recipes/shared/{token}").status_code)
            self.assertEqual(404, anonymous_client.get(f"/recipes/shared/{token}.pdf").status_code)


if __name__ == "__main__":
    unittest.main()
