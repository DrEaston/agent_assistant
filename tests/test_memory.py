"""Dieter's memory store (core/memory/store.py): one person's notes, saved, changed, forgotten and searched."""

import contextlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.memory import crypto, store as memory_store
from core.memory.store import MAX_NOTES, Invalid, MemoryStore, read_export
from database import Database, reset_current_user_id, set_current_user_id


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        self.key.start()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "memory.db"))
        self.db.init()
        self.store = MemoryStore(self.db)
        self.token = set_current_user_id(1)

    def tearDown(self):
        reset_current_user_id(self.token)
        self.tmp.cleanup()
        self.key.stop()

    @contextlib.contextmanager
    def page(self):
        """As his own Memory page (what core/memory/routes.py sets)."""
        token = memory_store.VIA.set("page")
        try:
            yield
        finally:
            memory_store.VIA.reset(token)

    @contextlib.contextmanager
    def unlocked(self):
        """As Ask Dieter after he tapped Unlock."""
        via, unlocked = memory_store.VIA.set("chat"), memory_store.UNLOCKED.set(True)
        try:
            yield
        finally:
            memory_store.UNLOCKED.reset(unlocked)
            memory_store.VIA.reset(via)

    def raw(self, note_id):
        return dict(self.db.connect().execute("SELECT * FROM dieter_memory WHERE id = ?", (note_id,)).fetchone())

    def as_user(self, user_id):
        reset_current_user_id(self.token)
        self.token = set_current_user_id(user_id)


class MemoryStoreTests(StoreCase):

    def test_stores_wait_for_the_restored_database(self):
        """Studio #57: live, the real database is restored from Cloud Storage after the code loads. Loading a store
        must not make its tables (they'd be made in the file the restore replaces); first use makes them."""
        from apps.assistant.board import Board
        from core.notify.push import Push
        from core.notify.store import NotifyStore
        fresh = Database(str(Path(self.tmp.name) / "restored.db"))
        fresh.init()
        notify = NotifyStore(fresh)
        stores = [MemoryStore(fresh), notify, Push(fresh, notify), Board(fresh)]
        tables = lambda: {r[0] for r in fresh.connect().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertFalse({"dieter_memory", "dieter_notifications", "dieter_push_subscriptions",
                          "assistant_board"} & tables())
        for store in stores:
            store._conn()
        self.assertTrue({"dieter_memory", "dieter_notifications", "dieter_push_subscriptions",
                         "assistant_board"} <= tables())

    def test_remember_change_and_forget(self):
        note = self.store.remember("  Prefers   300s faster than the target ", "about")
        self.assertEqual(note["text"], "Prefers 300s faster than the target")
        self.assertEqual(note["source_label"], "Ask Dieter")
        again = self.store.remember("prefers 300s faster than the target.", "about")
        self.assertTrue(again["already"])
        self.assertEqual(len(self.store.notes()), 1)

        with self.assertRaises(Invalid):  # only his page changes notes
            self.store.edit(note["id"], "hijacked")
        with self.page():
            changed = self.store.edit(note["id"], "Runs his 300s at 55 s", "ongoing")
        self.assertEqual((changed["text"], changed["kind"]), ("Runs his 300s at 55 s", "ongoing"))
        self.store.forget(note["id"])
        self.assertEqual((self.raw(note["id"])["text"], self.raw(note["id"])["secret_text"]), ("", ""))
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
                     "Garage code is 4417",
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
        with self.page():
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
        conn = self.store._conn()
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
    def test_studio_053_preview_saves_nothing_then_import_sorts_everything(self):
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
        self.assertEqual(self.store.notes(to_check=True), [])  # only his page lists them
        with self.page():
            waiting = self.store.notes(to_check=True)
        self.assertEqual([(n["text"], n["level"]) for n in waiting], [("Maybe allergic to cats", "restricted")])
        self.assertNotIn("cats", self.store.context())
        self.assertEqual(self.store.search("cats"), [])
        with self.assertRaises(Invalid):
            self.store.note(waiting[0]["id"])
        with self.page():
            self.store.keep(waiting[0]["id"])
        self.assertNotIn("cats", self.store.context())  # kept, but restricted: still hidden
        with self.unlocked():
            self.assertIn("cats", self.store.context())

    def test_reimport_adds_nothing_and_deleted_notes_stay_deleted(self):
        self.store.import_notes(read_export(EXPORT))
        trail = next(n for n in self.store.notes() if n["external_id"] == "m-1")
        self.store.forget(trail["id"])
        again = {r["external_id"]: r["action"] for r in self.store.import_notes(read_export(EXPORT))}
        self.assertEqual((again["m-1"], again["m-2"], again["m-3"]), ("deleted", "already", "already"))
        with self.page():
            self.assertEqual(len(self.store.notes()) + len(self.store.notes(to_check=True)), 3)
        self.assertNotIn("trail", self.store.context())

    def test_imports_belong_to_whoever_imports(self):
        self.store.import_notes(read_export(EXPORT))
        self.as_user(2)
        with self.page():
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
        conn = self.store._conn()
        conn.execute("DROP TABLE dieter_memory")
        conn.execute("CREATE TABLE dieter_memory (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
                     "kind TEXT NOT NULL DEFAULT 'about', text TEXT NOT NULL, source TEXT DEFAULT '', conversation_ids "
                     "TEXT DEFAULT '', created_at REAL, updated_at REAL, last_used_at REAL, deleted INTEGER DEFAULT 0, "
                     "deleted_at REAL)")
        conn.execute("INSERT INTO dieter_memory (user_id, text, created_at, updated_at) VALUES (1, 'Old note', 1, 1)")
        conn.commit()
        conn.execute("INSERT INTO dieter_memory (user_id, text, deleted, created_at, updated_at) "
                     "VALUES (1, 'Deleted before tombstones', 1, 1, 1)")
        conn.commit()
        store = MemoryStore(self.db)
        self.assertEqual([n["text"] for n in store.notes()], ["Old note"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM dieter_memory WHERE text = 'Deleted before tombstones'")
                         .fetchone()[0], 0)
        store.import_notes(read_export(EXPORT))
        with self.page():
            self.assertEqual(len(store.notes()), 4)

    def test_saying_remember_keeps_a_note_waiting_for_a_check(self):
        self.store.import_notes(read_export(EXPORT))
        self.store.remember("maybe allergic to cats")
        with self.page():
            self.assertEqual(self.store.notes(to_check=True), [])
        with self.unlocked():
            self.assertEqual(self.store.search("cats")[0]["level"], "restricted")  # remembering never lowers a level



class MemoryLevelTests(StoreCase):
    """Studio #54: standard, private and restricted notes, enforced by the store whatever a model asks for."""

    def setUp(self):
        super().setUp()
        self.standard = self.store.remember("Likes trail runs", "about")
        self.private = self.store.remember("Sister lives in Denver", "about", level="private")
        self.restricted = self.store.remember("Takes a daily medication", "about", level="restricted")

    def test_studio_054_each_level_reaches_only_where_it_should(self):
        block = self.store.context()
        self.assertIn("trail runs", block)
        self.assertNotIn("Denver", block)
        self.assertNotIn("medication", block)
        self.assertEqual([n["text"] for n in self.store.notes()], ["Likes trail runs"])
        self.assertEqual([n["text"] for n in self.store.search("sister denver")], ["Sister lives in Denver"])
        self.assertEqual(self.store.search("medication"), [])
        with self.assertRaises(Invalid):
            self.store.note(self.restricted["id"])
        with self.assertRaises(Invalid):
            self.store.forget(self.restricted["id"])

        with self.unlocked():
            self.assertIn("medication", self.store.context())
            self.assertNotIn("Denver", self.store.context())  # private still only by search
            self.assertEqual(self.store.search("medication")[0]["text"], "Takes a daily medication")
        with self.page():
            self.assertEqual(len(self.store.notes()), 3)

    def test_restricted_text_is_encrypted_and_needs_the_key(self):
        raw = self.raw(self.restricted["id"])
        self.assertEqual(raw["text"], "")
        self.assertNotIn("medication", raw["secret_text"])
        self.assertNotIn("medication", raw["text_hash"])
        with mock.patch.dict(os.environ, {crypto.ENV: ""}):
            with self.page():
                locked = next(n for n in self.store.notes() if n["id"] == self.restricted["id"])
            self.assertTrue(locked["locked"])
            self.assertNotIn("medication", locked["text"])
            with self.unlocked():
                self.assertNotIn("medication", self.store.context())
            with self.assertRaises(Invalid):
                self.store.remember("Another sensitive thing", level="restricted")
        with mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()}):  # the wrong key opens nothing
            with self.unlocked():
                self.assertNotIn("medication", self.store.context())

    def test_unlocking_is_his_own_short_grant(self):
        grant = self.store.unlock()
        self.assertTrue(self.store.is_unlocked(grant["token"]))
        self.assertFalse(self.store.is_unlocked("made-up"))
        self.assertFalse(self.store.is_unlocked(""))
        self.as_user(2)
        self.assertFalse(self.store.is_unlocked(grant["token"]))
        self.as_user(1)
        with mock.patch.object(memory_store.time, "time", return_value=time.time() + 31 * 60):
            self.assertFalse(self.store.is_unlocked(grant["token"]))
        self.store.lock(grant["token"])
        self.assertFalse(self.store.is_unlocked(grant["token"]))
        stored = self.db.connect().execute("SELECT token_hash FROM dieter_memory_unlocks").fetchall()
        self.assertTrue(all(grant["token"] not in r["token_hash"] for r in stored))

    def test_reads_of_private_and_restricted_notes_are_logged_without_text(self):
        self.store.search("denver")
        with self.unlocked():
            self.store.context()
        with self.page():
            self.store.notes()  # his own page isn't a read by a model
            log = self.store.access_log()
        self.assertEqual({(a["level"], a["action"]) for a in log}, {("private", "search"), ("restricted", "list")})
        columns = [r[1] for r in self.db.connect().execute("PRAGMA table_info(dieter_memory_access)")]
        self.assertNotIn("text", columns)

    def test_a_deleted_note_leaves_only_a_fingerprint(self):
        with self.page():
            self.store.forget(self.restricted["id"])
        raw = self.raw(self.restricted["id"])
        self.assertEqual((raw["text"], raw["secret_text"], raw["deleted"]), ("", "", 1))
        self.assertTrue(raw["text_hash"])
        again = self.store.preview(read_export('[{"id": "new-id", "text": "takes a daily medication"}]'))
        self.assertEqual(again[0]["action"], "deleted")

    def test_levels_can_change_on_his_page(self):
        with self.page():
            self.store.edit(self.private["id"], "Sister lives in Denver", level="standard")
            self.store.edit(self.standard["id"], "Likes trail runs", level="restricted")
        self.assertIn("Denver", self.store.context())
        self.assertNotIn("trail", self.store.context())
        self.assertEqual(self.raw(self.standard["id"])["text"], "")

    def test_imports_make_sensitive_notes_restricted(self):
        records = read_export(json.dumps([
            {"id": "a", "text": "Started therapy last spring"},
            {"id": "b", "text": "Likes hiking", "sensitive": True},
            {"id": "c", "text": "Salary talk went well", "level": "private"},
            {"id": "d", "text": "Plays guitar"}]))
        self.assertEqual([r["level"] for r in records], ["restricted", "restricted", "private", "standard"])
        with mock.patch.dict(os.environ, {crypto.ENV: ""}):
            skipped = read_export('[{"id": "a", "text": "Started therapy last spring"}]')
        self.assertIn("memory key", skipped[0]["problem"])

if __name__ == "__main__":
    unittest.main()
