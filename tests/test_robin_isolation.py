"""A made-up second person, Robin, next to a made-up "first" person in one database (Studio #55, step 3).

Checks that neither sees the other's notes, access log or conversations, that Robin's chat opens with Robin's persona,
and that an app that isn't on for Robin is off. Invented data only; Robin never exists on the live site.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import conversations, persona
from core.memory import crypto, store as memory_store
from core.memory.store import Invalid, MemoryStore
from database import Database, reset_current_user_id, set_current_user_id
from tests.fixtures import robin

ROBIN, OTHER = 11, 12


class RobinIsolationTests(unittest.TestCase):
    def setUp(self):
        key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        key.start()
        self.addCleanup(key.stop)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "robin.db"))
        self.db.init()
        self.store = MemoryStore(self.db)
        self.ids = {}
        with self.as_user(ROBIN):
            for kind, text, level in robin.NOTES:
                self.ids[text] = self.store.remember(text, kind=kind, source="you", level=level)["id"]
        with self.as_user(OTHER):
            self.store.remember("The other person collects stamps", kind="about", source="you")
            self.store.remember("The other person is secretly learning the banjo", kind="about", source="you",
                                level="private")

    def as_user(self, user_id):
        class Ctx:
            def __enter__(s):
                s.token = set_current_user_id(user_id)

            def __exit__(s, *exc):
                reset_current_user_id(s.token)
        return Ctx()

    def test_robin_has_forty_notes_and_the_other_person_does_not_see_them(self):
        self.assertEqual(len(robin.NOTES), 40)
        with self.as_user(ROBIN):
            self.assertEqual(sum(self.store.counts().values()), 40)
        with self.as_user(OTHER):
            texts = " ".join(n["text"] for n in self.store.notes(searching=True))
            self.assertNotIn("Robin", texts)
            self.assertEqual(self.store.search("cello bees honey allergic"), [])
            self.assertNotIn("Robin", self.store.context())

    def test_robin_never_sees_the_other_persons_notes(self):
        with self.as_user(ROBIN):
            texts = " ".join(n["text"] for n in self.store.notes(searching=True))
            self.assertNotIn("stamps", texts)
            self.assertNotIn("banjo", " ".join(n["text"] for n in self.store.search("secretly banjo")))
            self.assertNotIn("stamps", self.store.context())

    def test_robins_chat_leaves_out_private_and_restricted_notes(self):
        with self.as_user(ROBIN):
            context = self.store.context()
        self.assertIn("bees", context)
        for hidden in ("walnuts", "physiotherapist", "blue flowerpot", "Dr Marlow"):
            self.assertNotIn(hidden, context)

    def test_the_other_person_cannot_change_or_forget_robins_notes(self):
        note_id = self.ids["Robin keeps bees on a rooftop"]
        with self.as_user(OTHER):
            with self.assertRaises(Invalid):
                self.store.forget(note_id)
            with self.assertRaises(Invalid):
                self.store.edit(note_id, "Changed by someone else")
            with self.assertRaises(Invalid):
                self.store.note(note_id)
        with self.as_user(ROBIN):
            self.assertEqual(self.store.note(note_id)["text"], "Robin keeps bees on a rooftop")

    def test_access_log_and_unlock_belong_to_one_person(self):
        with self.as_user(ROBIN):
            self.store.search("walnuts")
            self.assertTrue(self.store.access_log())
        with self.as_user(OTHER):
            self.assertEqual(self.store.access_log(), [])

    def test_conversations_belong_to_one_person(self):
        conversations.add(self.db, user_id=ROBIN, said="Plan my long run", reply="Saturday, 12 km.")
        conversations.add(self.db, user_id=OTHER, said="Hello", reply="Hi.")
        mine = conversations.recent(self.db, user_id=ROBIN)
        self.assertEqual([c["said"] for c in mine], ["Plan my long run"])
        self.assertEqual([c["said"] for c in conversations.recent(self.db, user_id=OTHER)], ["Hello"])

    def test_robins_chat_opens_with_robins_persona(self):
        robin_persona = persona.from_dict(robin.PERSONA)
        text = robin_persona.render()
        self.assertIn("You are Juniper, the assistant in Robin's household app", text)
        self.assertIn("calm, brief and dry", text)
        self.assertNotIn("Curtis", text)
        self.assertNotIn("sassy", text)
        self.assertIn("Curtis", persona.load("curtis").render())

    def test_an_app_that_is_off_for_robin_is_off(self):
        robin_persona = persona.from_dict(robin.PERSONA)
        self.assertTrue(robin_persona.app_enabled("kitchen"))
        self.assertTrue(robin_persona.app_enabled("trainer"))
        for app in ("music", "studio", "assistant"):
            self.assertFalse(robin_persona.app_enabled(app))


if __name__ == "__main__":
    unittest.main()
