"""Studio #315 phase 1: recipe bake-post and image security contract."""

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from apps.kitchen.bakes import BakeError, BakePosts, REMOVED_SOURDOUGH_MEDIA_ID, SOURDOUGH_MEDIA
from core.media.store import Blobs, MediaStore
from database import Database, reset_current_user_id, set_current_user_id


def photo(color=(20, 100, 180), *, metadata=False):
    output = io.BytesIO()
    image = Image.new("RGB", (40, 30), color)
    image.save(output, "JPEG", exif=b"private camera metadata" if metadata else b"")
    return output.getvalue()


class CookbookPolicy:
    def owner(self, kind, recipe_id):
        return {"owner_user_id": 1} if kind == "meal" and recipe_id in {74605, 74606} else None

    def can_view(self, kind, recipe_id, user_id=None):
        return kind == "meal" and recipe_id in {74605, 74606} and user_id in {1, 2, 4}

    def is_owner(self, kind, recipe_id, user_id=None):
        return kind == "meal" and recipe_id == 74605 and user_id == 1


class RecipeBakeContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "bakes.db"))
        self.db.init()
        self.media = MediaStore(self.db, Blobs(Path(self.tmp.name) / "media"))
        self.bakes = BakePosts(self.db, CookbookPolicy(), self.media)
        self.token = set_current_user_id(2)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def kept(self, color=(20, 100, 180), metadata=False):
        return self.media.add(photo(color, metadata=metadata), "My loaf", "you")

    def test_private_is_default_and_public_requires_both_choices(self):
        post = self.bakes.create("meal", 74605, self.kept()["id"], 2)
        self.assertEqual(post["visibility"], "private")
        self.assertEqual([], self.bakes.list_for_user("meal", 74605, 4))
        with self.assertRaises(BakeError):
            self.bakes.image(post["id"], 4)
        self.assertEqual([post["id"]], [p["id"] for p in self.bakes.list_for_user("meal", 74605, 1)])
        self.assertEqual([], self.bakes.list_public("meal", 74605, True))
        self.bakes.edit(post["id"], 2, "First loaf", "public")
        self.assertEqual([], self.bakes.list_public("meal", 74605, False))
        self.assertEqual([post["id"]], [p["id"] for p in self.bakes.list_public("meal", 74605, True)])

    def test_daily_post_cap_blocks_members_but_not_recipe_owner(self):
        self.bakes.DAILY_LIMIT = 1
        self.bakes.create("meal", 74605, self.kept()["id"], 2)
        with self.assertRaisesRegex(BakeError, "today's bake post limit"):
            self.bakes.create("meal", 74605, self.kept((30, 40, 50))["id"], 2)
        owner_token = set_current_user_id(1)
        try:
            owner_media = self.kept((60, 70, 80))["id"]
        finally:
            reset_current_user_id(owner_token)
        self.bakes.create("meal", 74605, owner_media, 1)

    def test_pending_cross_account_and_guessed_ids_are_denied(self):
        pending = self.media.add(photo((1, 2, 3)), "Pending", "chatgpt", status="waiting")
        with self.assertRaises(BakeError):
            self.bakes.create("meal", 74605, pending["id"], 2)
        other = set_current_user_id(1)
        try:
            owned_by_other = self.media.add(photo((3, 2, 1)), "Other", "you")
        finally:
            reset_current_user_id(other)
        with self.assertRaises(BakeError):
            self.bakes.create("meal", 74605, owned_by_other["id"], 2)
        with self.assertRaises(BakeError):
            self.bakes.image("bake-guessed", public_share_active=True)

    def test_author_owner_and_unrelated_user_boundaries(self):
        post = self.bakes.create("meal", 74605, self.kept()["id"], 2, "<script>x</script>")
        self.assertEqual(post["caption"], "<script>x</script>")  # templates escape it; storage does not interpret it
        with self.assertRaises(BakeError):
            self.bakes.edit(post["id"], 1, "changed", "public")
        with self.assertRaises(BakeError):
            self.bakes.moderate(post["id"], 2)
        with self.assertRaises(BakeError):
            self.bakes.list_for_user("meal", 74605, 3)
        self.bakes.moderate(post["id"], 1)
        self.assertEqual([], self.bakes.list_public("meal", 74605, True))
        with self.assertRaises(BakeError):
            self.bakes.image(post["id"], 2)

    def test_delete_releases_reference_and_duplicate_create_is_safe(self):
        media = self.kept()
        first = self.bakes.create("meal", 74605, media["id"], 2)
        again = self.bakes.create("meal", 74605, media["id"], 2)
        self.assertEqual(first["id"], again["id"])
        count = self.db.connect().execute("SELECT COUNT(*) FROM media_references").fetchone()[0]
        self.assertEqual(count, 1)
        with self.assertRaisesRegex(Exception, "still in use"):
            self.media.discard(media["id"])
        self.bakes.delete(first["id"], 2)
        self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM media_references").fetchone()[0], 0)
        self.media.discard(media["id"])

    def test_image_is_reauthorized_and_metadata_is_removed(self):
        post = self.bakes.create("meal", 74605, self.kept(metadata=True)["id"], 2, visibility="public")
        with self.assertRaises(BakeError):
            self.bakes.image(post["id"])
        data, mime = self.bakes.image(post["id"], public_share_active=True)
        self.assertEqual(mime, "image/jpeg")
        self.assertNotIn(b"private camera metadata", data)
        self.bakes.edit(post["id"], 2, "", "private")
        with self.assertRaises(BakeError):
            self.bakes.image(post["id"], public_share_active=True)

    def test_only_owner_can_select_header_and_removal_clears_it(self):
        post = self.bakes.create("meal", 74605, self.kept()["id"], 2)
        with self.assertRaises(BakeError):
            self.bakes.select_header(post["id"], 2)
        self.bakes.select_header(post["id"], 1)
        owner_gallery = self.bakes.gallery_for_user("meal", 74605, 1)
        self.assertTrue(owner_gallery[0]["is_header"])
        self.assertTrue(owner_gallery[0]["can_select_header"])
        self.assertTrue(owner_gallery[0]["can_moderate"])
        self.assertFalse(owner_gallery[0]["is_author"])
        self.assertEqual(post["id"], self.bakes.header_for_user("meal", 74605, 1)["id"])
        self.bakes.moderate(post["id"], 1)
        self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM recipe_bake_headers").fetchone()[0], 0)
        self.assertIsNone(self.bakes.header_for_user("meal", 74605, 1))

    def test_public_gallery_uses_token_scoped_urls_and_only_public_kept_header(self):
        public = self.bakes.create("meal", 74605, self.kept()["id"], 2, "Golden <loaf>", "public")
        private = self.bakes.create("meal", 74605, self.kept((80, 20, 10))["id"], 2)
        self.bakes.select_header(public["id"], 1)
        gallery = self.bakes.public_gallery("meal", 74605, "public-token")
        self.assertEqual([public["id"]], [post["id"] for post in gallery])
        self.assertTrue(gallery[0]["is_header"])
        self.assertEqual(
            f"/recipes/shared/public-token/bakes/{public['id']}/image", gallery[0]["image_url"]
        )
        self.bakes.select_header(private["id"], 1)
        self.assertFalse(any(post["is_header"] for post in self.bakes.public_gallery("meal", 74605, "token")))

    def test_sourdough_seed_links_only_kept_media_and_is_idempotent(self):
        owner = set_current_user_id(1)
        try:
            for index, (wanted, _caption, _header) in enumerate(SOURDOUGH_MEDIA[:2]):
                item = self.media.add(photo((20 + index, 100, 180)), "Real sourdough", "you")
                self.db.connect().execute("UPDATE media_items SET id=? WHERE id=?", (wanted, item["id"]))
            pending = self.media.add(photo((1, 2, 3)), "Pending angle", "chatgpt", status="waiting")
            self.db.connect().execute(
                "UPDATE media_items SET id=? WHERE id=?", (REMOVED_SOURDOUGH_MEDIA_ID, pending["id"])
            )
            self.db._commit()
        finally:
            reset_current_user_id(owner)

        self.assertEqual([row[0] for row in SOURDOUGH_MEDIA[:2]], self.bakes.ensure_sourdough_setup())
        self.assertEqual([row[0] for row in SOURDOUGH_MEDIA[:2]], self.bakes.ensure_sourdough_setup())
        posts = self.db.connect().execute(
            "SELECT recipe_id,media_id,caption,visibility FROM recipe_bake_posts ORDER BY media_id"
        ).fetchall()
        self.assertEqual(3, len(posts))
        self.assertTrue(all(row["visibility"] == "public" for row in posts))
        sourdough = [row for row in posts if row["recipe_id"] == 74605]
        self.assertEqual({row[0] for row in SOURDOUGH_MEDIA}, {row["media_id"] for row in sourdough})
        self.assertTrue(all(row["caption"] == "" for row in sourdough))
        self.assertNotIn(REMOVED_SOURDOUGH_MEDIA_ID, [row["media_id"] for row in posts])
        header = self.db.connect().execute(
            "SELECT post_id FROM recipe_bake_headers WHERE recipe_id=74605"
        ).fetchone()
        self.assertIn(SOURDOUGH_MEDIA[0][0][4:], header["post_id"])
        self.assertEqual(3, self.db.connect().execute("SELECT COUNT(*) FROM media_references").fetchone()[0])
        olive = self.db.connect().execute(
            "SELECT media_id,caption FROM recipe_bake_posts WHERE recipe_id=74606"
        ).fetchone()
        self.assertEqual(SOURDOUGH_MEDIA[0][0], olive["media_id"])
        self.assertEqual("Representative sourdough photo", olive["caption"])
        alternate = self.db.connect().execute(
            "SELECT id FROM recipe_bake_posts WHERE media_id=?", (SOURDOUGH_MEDIA[1][0],)
        ).fetchone()["id"]
        self.bakes.select_header(alternate, 1)
        self.bakes.ensure_sourdough_setup()
        selected = self.db.connect().execute(
            "SELECT post_id FROM recipe_bake_headers WHERE recipe_id=74605"
        ).fetchone()["post_id"]
        self.assertEqual(alternate, selected)

    def test_sourdough_setup_unlinks_retired_seed_without_discarding_media(self):
        owner = set_current_user_id(1)
        try:
            item = self.media.add(photo(), "Retired gallery photo", "you")
            self.db.connect().execute(
                "UPDATE media_items SET id=? WHERE id=?", (REMOVED_SOURDOUGH_MEDIA_ID, item["id"])
            )
            self.db._commit()
            self.bakes._conn().execute(
                """INSERT INTO recipe_bake_posts
                   (id,recipe_kind,recipe_id,author_user_id,media_id,caption,visibility,created_at,updated_at)
                   VALUES(?,'meal',74605,1,?,'Two sourdough loaves','public',1,1)""",
                (f"bake-seed-sourdough-{REMOVED_SOURDOUGH_MEDIA_ID[4:]}", REMOVED_SOURDOUGH_MEDIA_ID),
            )
            self.media.retain(
                REMOVED_SOURDOUGH_MEDIA_ID, "recipe_bake",
                f"bake-seed-sourdough-{REMOVED_SOURDOUGH_MEDIA_ID[4:]}", 1,
            )
        finally:
            reset_current_user_id(owner)

        self.bakes.ensure_sourdough_setup()

        self.assertIsNone(self.db.connect().execute(
            "SELECT id FROM recipe_bake_posts WHERE media_id=?", (REMOVED_SOURDOUGH_MEDIA_ID,)
        ).fetchone())
        self.assertEqual("kept", self.db.connect().execute(
            "SELECT status FROM media_items WHERE id=?", (REMOVED_SOURDOUGH_MEDIA_ID,)
        ).fetchone()["status"])

    def test_related_recipes_obey_signed_in_and_public_access(self):
        self.bakes.ensure_sourdough_setup()
        conn = self.db.connect()
        conn.execute(
            """INSERT INTO recipe_complete_meals(id,source_group_id,source_kind,title,ingredients_text,
               instructions_text,status,quality_notes_json,updated_at,user_id,visibility)
               VALUES(74605,1,'saved','Sourdough','','','ready','[]',CURRENT_TIMESTAMP,1,'private')"""
        )
        conn.execute(
            """INSERT INTO recipe_complete_meals(id,source_group_id,source_kind,title,ingredients_text,
               instructions_text,status,quality_notes_json,updated_at,user_id,visibility)
               VALUES(74606,2,'saved','Olive and rosemary sourdough','','','ready','[]',CURRENT_TIMESTAMP,1,'private')"""
        )
        self.db._commit()
        related = self.bakes.related_for_user("meal", 74605, 1)
        self.assertEqual("Olive and rosemary sourdough", related[0]["title"])
        self.assertEqual([], self.bakes.related_for_user("meal", 74605, 3))

        class Shares:
            def active_recipe(self, recipe_id):
                return (type("Recipe", (), {"title": "Olive and rosemary sourdough"})(), "olive-token")

        self.assertEqual("/recipes/shared/olive-token", self.bakes.related_for_public("meal", 74605, Shares())[0]["url"])

        class PrivateShares:
            def active_recipe(self, recipe_id):
                return None

        self.assertEqual([], self.bakes.related_for_public("meal", 74605, PrivateShares()))

    def test_complete_public_lifecycle_reauthorizes_every_change(self):
        first = self.bakes.create(
            "meal", 74605, self.kept(metadata=True)["id"], 2, "First loaf", "public"
        )
        replacement = self.bakes.create(
            "meal", 74605, self.kept((90, 40, 10))["id"], 2, "Second loaf", "public"
        )
        self.bakes.select_header(first["id"], 1)

        public_gallery = self.bakes.public_gallery("meal", 74605, "public-token")
        self.assertEqual([first["id"]], [post["id"] for post in public_gallery if post["is_header"]])
        public_bytes, _ = self.bakes.image(first["id"], public_share_active=True)
        self.assertNotIn(b"private camera metadata", public_bytes)

        self.bakes.edit(first["id"], 2, "Now private", "private")
        self.assertFalse(
            any(post["is_header"] for post in self.bakes.public_gallery("meal", 74605, "public-token"))
        )
        with self.assertRaises(BakeError):
            self.bakes.image(first["id"], public_share_active=True)

        self.bakes.select_header(replacement["id"], 1)
        public_gallery = self.bakes.public_gallery("meal", 74605, "public-token")
        self.assertEqual(
            [replacement["id"]], [post["id"] for post in public_gallery if post["is_header"]]
        )
        with self.assertRaises(BakeError):
            self.bakes.image(replacement["id"], public_share_active=False)

        self.bakes.moderate(replacement["id"], 1)
        self.assertFalse(
            any(post["is_header"] for post in self.bakes.public_gallery("meal", 74605, "public-token"))
        )
        with self.assertRaises(BakeError):
            self.bakes.image(replacement["id"], public_share_active=True)

        self.bakes.delete(first["id"], 2)
        with self.assertRaises(BakeError):
            self.bakes.image(first["id"], 2)


if __name__ == "__main__":
    unittest.main()
