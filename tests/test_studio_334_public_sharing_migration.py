"""Regression coverage for Studio #334's existing-database schema upgrade."""

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from apps.kitchen.public_sharing import PublicRecipeShares
from database import Database


class PublicSharingMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "existing.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_recipe_read_upgrades_old_share_table_and_preserves_legacy_link(self):
        token = "l" * 43
        snapshot = json.dumps({
            "title": "Existing recipe",
            "ingredients": "Flour",
            "instructions": "Bake",
            "yield_text": "",
            "prep_time": "",
            "cook_time": "",
            "attribution": "",
        })
        conn = self.db.connect()
        conn.executescript("""
            CREATE TABLE recipe_public_shares (
                recipe_id INTEGER PRIMARY KEY,
                owner_user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                snapshot_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                revoked_at TEXT
            );
        """)
        shares = PublicRecipeShares(self.db, secret_key="synthetic-secret")
        conn.execute(
            """INSERT INTO recipe_public_shares
                   (recipe_id, owner_user_id, token_hash, snapshot_json)
               VALUES (?, ?, ?, ?)""",
            (74605, self.owner, shares._token_hash(token), snapshot),
        )
        self.db._commit()

        shares.ensure_schema()
        self.assertEqual([], shares.shared_forks(74605))
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(recipe_public_shares)")}
        self.assertIn("encrypted_token", columns)
        self.assertIn("snapshot_updated_at", columns)
        self.assertEqual("Existing recipe", shares.lookup(token).title)

    def test_fork_read_of_old_share_table_fails_closed_without_writing(self):
        conn = self.db.connect()
        conn.executescript("""
            CREATE TABLE recipe_public_shares (
                recipe_id INTEGER PRIMARY KEY, owner_user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE, snapshot_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked_at TEXT
            );
        """)
        shares = PublicRecipeShares(self.db, secret_key="synthetic-secret")
        with mock.patch.object(self.db, "_commit", wraps=self.db._commit) as commit:
            self.assertEqual([], shares.shared_forks(74606))
        commit.assert_not_called()
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(recipe_public_shares)")}
        self.assertNotIn("encrypted_token", columns)


if __name__ == "__main__":
    unittest.main()
