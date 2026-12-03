"""Dieter's memory store (core/memory/store.py): one person's notes, saved, changed, forgotten and searched."""

import tempfile
import unittest
from pathlib import Path

from core.memory.store import MAX_NOTES, Invalid, MemoryStore
from database import Database, reset_current_user_id, set_current_user_id


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "memory.db"))
        self.db.init()
        self.store = MemoryStore(self.db)
        self.token = set_current_user_id(1)

    def tearDown(self):
        reset_current_user_id(self.token)
        self.tmp.cleanup()

    def as_user(self, user_id):
        reset_current_user_id(self.token)
        self.token = set_current_user_id(user_id)

    def test_remember_change_and_forget(self):
        note = self.store.remember("  Prefers   300s faster than the target ", "about")
        self.assertEqual(note["text"], "Prefers 300s faster than the target")
        self.assertEqual(note["source_label"], "Ask Dieter")
        again = self.store.remember("prefers 300s faster than the target.", "about")
        self.assertTrue(again["already"])
        self.assertEqual(len(self.store.notes()), 1)

        changed = self.store.edit(note["id"], "Runs his 300s at 55 s", "ongoing")
        self.assertEqual((changed["text"], changed["kind"]), ("Runs his 300s at 55 s", "ongoing"))
        self.store.forget(note["id"])
        self.assertEqual(self.store.notes(), [])
        with self.assertRaises(Invalid):
            self.store.note(note["id"])
        self.assertEqual(self.store.context(), "")

    def test_notes_are_grouped_about_then_ongoing_then_moments(self):
        self.store.remember("Turkey ran late", "moment")
        self.store.remember("Painting the hallway", "ongoing")
        self.store.remember("Doesn't like cilantro", "about")
        self.assertEqual([n["kind"] for n in self.store.notes()], ["about", "ongoing", "moment"])
        block = self.store.context()
        self.assertTrue(block.startswith("What you remember about them"))
        self.assertLess(block.index("cilantro"), block.index("hallway"))
        self.assertLess(block.index("hallway"), block.index("Turkey"))

    def test_secrets_and_bad_notes_are_refused(self):
        for text in ("My card is 4111 1111 1111 1111", "wifi password is hunter2", "key sk-abcdefghijklmnop1234",
                     "", "x" * 301):
            with self.assertRaises(Invalid, msg=text):
                self.store.remember(text)
        with self.assertRaises(Invalid):
            self.store.remember("fine", kind="secret")
        self.assertEqual(self.store.notes(), [])

    def test_search_finds_the_best_match(self):
        self.store.remember("Likes long runs on Sunday")
        self.store.remember("Ragnar van smelled like sunscreen", "moment")
        found = self.store.search("what about the ragnar van")
        self.assertEqual(found[0]["text"], "Ragnar van smelled like sunscreen")
        self.assertEqual(len(found), 1)
        with self.assertRaises(Invalid):
            self.store.search("a")

    def test_one_persons_notes_never_reach_another(self):
        mine = self.store.remember("Curtis's own note")
        self.as_user(2)
        self.assertEqual(self.store.notes(), [])
        self.assertEqual(self.store.context(), "")
        self.assertEqual(self.store.search("note"), [])
        for change in (lambda: self.store.edit(mine["id"], "hijacked"), lambda: self.store.forget(mine["id"]),
                       lambda: self.store.note(mine["id"])):
            with self.assertRaises(Invalid):
                change()
        theirs = self.store.remember("Someone else's note")
        self.as_user(1)
        self.assertEqual([n["text"] for n in self.store.notes()], ["Curtis's own note"])
        with self.assertRaises(Invalid):
            self.store.forget(theirs["id"])

    def test_no_one_signed_in_sees_nothing(self):
        self.as_user(None)
        with self.assertRaises(Invalid):
            self.store.remember("anything")
        self.assertEqual(self.store.context(), "")

    def test_the_context_stays_short(self):
        for i in range(60):
            self.store.remember(f"Note number {i} " + "about something fairly long " * 4, "moment")
        block = self.store.context(max_chars=2000)
        self.assertLess(len(block), 2400)
        self.assertTrue(block.endswith("(more in memory_search)"))

    def test_oldest_moments_make_room(self):
        conn = self.db.connect()
        conn.executemany("INSERT INTO dieter_memory (user_id, kind, text, created_at, updated_at) VALUES (1, ?, ?, ?, ?)",
                         [("moment" if i < 10 else "about", f"n{i}", i, i) for i in range(MAX_NOTES)])
        conn.commit()
        self.store.remember("one more")
        texts = {n["text"] for n in self.store.notes()}
        self.assertEqual(len(texts), MAX_NOTES)
        self.assertNotIn("n0", texts)
        self.assertIn("n10", texts)


if __name__ == "__main__":
    unittest.main()
