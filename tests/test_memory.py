"""Dieter's memory store (core/memory/store.py): one person's notes, saved, changed, forgotten and searched."""

import tempfile
import unittest
from pathlib import Path

import json

from core.memory.store import MAX_NOTES, Invalid, MemoryStore, read_export
from database import Database, reset_current_user_id, set_current_user_id


class StoreCase(unittest.TestCase):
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


class MemoryStoreTests(StoreCase):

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



# A made-up export (never a real one: exports stay out of the repo).
EXPORT = json.dumps({"notes": [
    {"id": "m-1", "kind": "about", "text": "Prefers trail runs to the track"},
    {"id": "m-2", "kind": "ongoing", "text": "Learning to bake sourdough", "date": "2025-06", "current": False},
    {"id": "m-3", "kind": "about", "text": "Maybe allergic to cats", "uncertain": True},
    {"id": "m-4", "kind": "moment", "text": "Ran a relay with friends", "date": "2025-09-14"},
    {"kind": "about", "text": "No id on this one"},
    {"id": "m-6", "kind": "about", "text": "Bank PIN code is 1234"},
    {"id": "m-7", "kind": "feeling", "text": "Wrong kind"},
]})


class MemoryImportTests(StoreCase):
    def test_preview_saves_nothing_then_import_sorts_everything(self):
        records = read_export(EXPORT.encode())
        preview = {r["row"]: r["action"] for r in self.store.preview(records)}
        self.assertEqual(preview, {1: "new", 2: "new", 3: "to_check", 4: "new", 5: "problem", 6: "problem",
                                   7: "problem"})
        self.assertEqual(self.store.notes(), [])

        self.store.import_notes(records)
        notes = {n["text"]: n for n in self.store.notes()}
        self.assertEqual(set(notes), {"Prefers trail runs to the track", "Learning to bake sourdough",
                                      "Ran a relay with friends"})
        sourdough = notes["Learning to bake sourdough"]
        self.assertEqual((sourdough["as_of"], sourdough["historical"], sourdough["source_label"]),
                         ("Jun 2025", 1, "ChatGPT (imported)"))
        self.assertEqual(sourdough["external_id"], "m-2")
        self.assertEqual(sourdough["conversation_ids"], "")
        self.assertIn("as of Jun 2025, true then, may have changed", self.store.context())

        # The uncertain one waits: not in a chat, not in search, until he keeps it.
        waiting = self.store.notes(to_check=True)
        self.assertEqual([n["text"] for n in waiting], ["Maybe allergic to cats"])
        self.assertNotIn("cats", self.store.context())
        self.assertEqual(self.store.search("cats"), [])
        with self.assertRaises(Invalid):
            self.store.note(waiting[0]["id"])
        self.store.keep(waiting[0]["id"])
        self.assertIn("cats", self.store.context())

    def test_reimport_adds_nothing_and_deleted_notes_stay_deleted(self):
        self.store.import_notes(read_export(EXPORT))
        trail = next(n for n in self.store.notes() if n["external_id"] == "m-1")
        self.store.forget(trail["id"])
        again = {r["external_id"]: r["action"] for r in self.store.import_notes(read_export(EXPORT))}
        self.assertEqual((again["m-1"], again["m-2"], again["m-3"]), ("deleted", "already", "already"))
        self.assertEqual(len(self.store.notes()) + len(self.store.notes(to_check=True)), 3)
        self.assertNotIn("trail", self.store.context())

    def test_imports_belong_to_whoever_imports(self):
        self.store.import_notes(read_export(EXPORT))
        self.as_user(2)
        self.assertEqual(self.store.notes() + self.store.notes(to_check=True), [])
        actions = {r["external_id"]: r["action"] for r in self.store.preview(read_export(EXPORT))}
        self.assertEqual(actions["m-1"], "new")

    def test_unreadable_exports(self):
        for bad in (b"not json", b"[]", b'{"other": 1}', json.dumps([{"id": str(i), "text": "x"} for i in range(401)])):
            with self.assertRaises(Invalid):
                read_export(bad)
        self.assertEqual(read_export('[{"id": "a", "text": "A bare list works"}]')[0]["kind"], "about")
        self.assertIn("date", read_export('[{"id": "a", "text": "x", "date": "June"}]')[0]["problem"])

    def test_a_table_from_step_one_gets_the_new_columns(self):
        conn = self.db.connect()
        conn.execute("DROP TABLE dieter_memory")
        conn.execute("CREATE TABLE dieter_memory (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
                     "kind TEXT NOT NULL DEFAULT 'about', text TEXT NOT NULL, source TEXT DEFAULT '', conversation_ids "
                     "TEXT DEFAULT '', created_at REAL, updated_at REAL, last_used_at REAL, deleted INTEGER DEFAULT 0, "
                     "deleted_at REAL)")
        conn.execute("INSERT INTO dieter_memory (user_id, text, created_at, updated_at) VALUES (1, 'Old note', 1, 1)")
        conn.commit()
        store = MemoryStore(self.db)
        self.assertEqual([n["text"] for n in store.notes()], ["Old note"])
        store.import_notes(read_export(EXPORT))
        self.assertEqual(len(store.notes()), 4)

    def test_saying_remember_keeps_a_note_waiting_for_a_check(self):
        self.store.import_notes(read_export(EXPORT))
        self.store.remember("maybe allergic to cats")
        self.assertEqual(self.store.notes(to_check=True), [])


if __name__ == "__main__":
    unittest.main()
