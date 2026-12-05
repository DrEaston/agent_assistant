"""core/connector/lookup.py: read-only look-ups over the owner's own rows, with secrets and other people left out."""

import tempfile
import unittest
from pathlib import Path

from database import Database, reset_current_user_id, set_current_user_id

from core.connector import lookup
from core.connector.tools import ToolError


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "data.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Curtis", "x", "admin")
        self.friend = self.db.create_user("friend@example.com", "Friend", "x", "member")
        conn = self.db.connect()
        conn.execute("UPDATE users SET status = 'active'")
        conn.execute("CREATE TABLE gear (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, miles REAL, "
                     "api_token TEXT)")
        conn.execute("CREATE TABLE gear_notes (id INTEGER PRIMARY KEY, gear_id INTEGER, note TEXT)")
        conn.execute("CREATE TABLE loose (id INTEGER PRIMARY KEY, text TEXT)")
        conn.executemany("INSERT INTO gear (id, user_id, name, miles, api_token) VALUES (?, ?, ?, ?, 'secret')",
                         [(1, self.owner, "Vaporfly", 120.5), (2, self.owner, "Pegasus", 410.0),
                          (3, self.friend, "Friend's shoe", 99.0)])
        conn.executemany("INSERT INTO gear_notes (gear_id, note) VALUES (?, ?)",
                         [(1, "race only"), (3, "friend's note")])
        conn.commit()
        lookup.configure(self.db)
        self.token = set_current_user_id(self.owner)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_his_tables_and_rows_only(self):
        listed = {t["table"]: t for t in lookup.tables({})["tables"]}
        self.assertEqual(listed["gear"]["rows"], 2)
        self.assertNotIn("api_token", listed["gear"]["columns"])          # secrets left out
        self.assertEqual(listed["gear_notes"]["rows"], 1)                 # through the gear he owns
        self.assertNotIn("loose", listed)                                 # not tied to anyone: not offered
        self.assertNotIn("users", listed)
        found = lookup.query({"sql": "SELECT name, miles FROM gear ORDER BY miles DESC"})
        self.assertEqual([r["name"] for r in found["rows"]], ["Pegasus", "Vaporfly"])
        joined = lookup.query({"sql": "SELECT n.note FROM gear_notes n JOIN gear g ON g.id = n.gear_id"})
        self.assertEqual([r["note"] for r in joined["rows"]], ["race only"])

    def test_owner_column_that_is_the_row_number_still_counts(self):
        conn = self.db.connect()
        conn.execute("CREATE TABLE prefs (user_id INTEGER PRIMARY KEY, units TEXT)")
        conn.executemany("INSERT INTO prefs VALUES (?, ?)", [(self.owner, "mi"), (self.friend, "km")])
        conn.commit()
        listed = {t["table"]: t for t in lookup.tables({})["tables"]}
        self.assertEqual(listed["prefs"]["rows"], 1)
        self.assertEqual(lookup.query({"sql": "SELECT COUNT(*) AS n FROM prefs"})["rows"][0]["n"], 1)
        with self.assertRaises(ToolError):
            lookup.query({"sql": "SELECT COUNT(*) FROM main.prefs"})

    def test_read_only_and_no_way_around_the_views(self):
        for sql in ("SELECT * FROM main.gear", "SELECT api_token FROM gear", "SELECT * FROM users",
                    "SELECT * FROM sqlite_master", "DELETE FROM gear", "SELECT 1; DELETE FROM gear",
                    "WITH x AS (SELECT * FROM main.gear) SELECT * FROM x", "SELECT * FROM loose"):
            with self.assertRaises(ToolError, msg=sql):
                lookup.query({"sql": sql})
        self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM gear").fetchone()[0], 3)

    def test_owner_only(self):
        reset_current_user_id(self.token)
        self.token = set_current_user_id(self.friend)
        with self.assertRaises(ToolError):
            lookup.tables({})
        with self.assertRaises(ToolError):
            lookup.query({"sql": "SELECT * FROM gear"})


if __name__ == "__main__":
    unittest.main()
