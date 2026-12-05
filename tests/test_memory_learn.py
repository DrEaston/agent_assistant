"""Dieter learns notes from his chats by itself (core/memory/learn.py, step 2 of docs/dieter_memory_plan.md).
A fake model stands in for Claude; conversations and notes are made up."""

import json
import time
from datetime import datetime, timezone

from core import conversations
from core.memory import learn
from tests.test_memory import StoreCase


def at(seconds_ago):
    return datetime.fromtimestamp(time.time() - seconds_ago, tz=timezone.utc).replace(tzinfo=None) \
        .isoformat(timespec="seconds")


class FakeModel:
    """Records what it was shown; answers with the next decision."""

    def __init__(self, *decisions):
        self.decisions, self.seen = list(decisions), []

    def __call__(self, system, messages):
        self.seen.append(messages[0]["content"])
        return self.decisions.pop(0) if self.decisions else {"add": [], "update": [], "retire": []}


def nothing(**extra):
    return dict({"add": [], "update": [], "retire": []}, **extra)


class MemoryLearnTests(StoreCase):
    def say(self, said, reply="", minutes_ago=60, user_id=1):
        conversations.add(self.db, user_id=user_id, said=said, reply=reply, answered_by="claude")
        conn = self.db.connect()
        conn.execute("UPDATE dieter_conversations SET at = ? WHERE id = (SELECT MAX(id) FROM dieter_conversations)",
                     (at(minutes_ago * 60),))
        conn.commit()

    def test_learns_from_a_quiet_conversation_once(self):
        self.say("my sister Ana is visiting from Denver next week", "Fun! Want a dinner plan?", minutes_ago=90)
        self.say("yes, she's vegetarian", "Noted.", minutes_ago=88)
        model = FakeModel({"add": [{"text": "Sister Ana lives in Denver", "kind": "about", "level": "private"},
                                   {"text": "Ana is vegetarian", "kind": "about", "level": "private"}],
                           "update": [], "retire": []})
        results = learn.run(self.db, self.store, 1, model_call=model)
        self.assertEqual([(r["added"], r["exchanges"]) for r in results], [(2, 2)])
        self.assertIn("He: my sister Ana is visiting", model.seen[0])
        self.assertIn("Dieter: Noted.", model.seen[0])
        with self.page():
            notes = {n["text"]: n for n in self.store.notes()}
        self.assertEqual(notes["Ana is vegetarian"]["level"], "private")
        self.assertEqual(notes["Ana is vegetarian"]["source_label"], "Dieter (learned from a chat)")
        self.assertEqual(learn.run(self.db, self.store, 1, model_call=model), [])  # already learned
        self.assertEqual(len(model.seen), 1)

    def test_a_conversation_still_going_waits(self):
        self.say("we're doing hill repeats tomorrow", minutes_ago=5)
        model = FakeModel()
        self.assertEqual(learn.run(self.db, self.store, 1, model_call=model), [])
        self.assertEqual(model.seen, [])

    def test_conversations_split_at_long_gaps(self):
        self.say("first chat", minutes_ago=300)
        self.say("second chat", minutes_ago=120)
        model = FakeModel()
        results = learn.run(self.db, self.store, 1, model_call=model)
        self.assertEqual([r["exchanges"] for r in results], [1, 1])
        self.assertIn("first chat", model.seen[0])
        self.assertNotIn("second chat", model.seen[0])

    def test_updates_and_retires_but_never_relearns_a_deleted_note(self):
        old = self.store.remember("Training for a half marathon", "ongoing")
        gone = self.store.remember("Lives in Tempe", "about")
        with self.page():
            self.store.forget(gone["id"])
        self.say("I switched to training for a 5K, and I moved", minutes_ago=60)
        model = FakeModel({"add": [{"text": "lives in tempe", "kind": "about", "level": "standard"}],
                           "update": [{"note_id": old["id"], "text": "Training for a fast 5K"}],
                           "retire": [9999]})
        result = learn.run(self.db, self.store, 1, model_call=model)[0]
        self.assertEqual((result["added"], result["updated"], result["retired"], result["skipped"]), (0, 1, 0, 1))
        self.assertIn(f"#{old['id']} (ongoing, standard) Training for a half marathon", model.seen[0])
        self.assertNotIn("Tempe", model.seen[0])
        self.assertEqual([n["text"] for n in self.store.notes()], ["Training for a fast 5K"])

    def test_secrets_and_restricted_notes_from_ordinary_chats(self):
        self.store.remember("Takes a daily medication", level="restricted")
        self.say("my door code is 4417 and I started a new medication", minutes_ago=60)
        model = FakeModel({"add": [{"text": "Door code is 4417", "kind": "about", "level": "standard"},
                                   {"text": "Started a new medication", "kind": "about", "level": "restricted"}],
                           "update": [], "retire": []})
        learn.run(self.db, self.store, 1, model_call=model)
        self.assertNotIn("daily medication", model.seen[0])  # an ordinary chat's pass never sees restricted notes
        with self.page():
            notes = {n["text"]: n["level"] for n in self.store.notes()}
        self.assertEqual(notes, {"Takes a daily medication": "restricted", "Started a new medication": "restricted"})

    def test_unlocked_chats_are_learned_from_encrypted_and_saved_as_restricted(self):
        self.store.remember("Sees a cardiologist", level="restricted")
        learn.record_private(self.db, 1, "the cardiologist says my heart looks fine", "That's great news.")
        stored = self.db.connect().execute("SELECT secret FROM dieter_memory_pending").fetchone()["secret"]
        self.assertNotIn("cardiologist", stored)
        conn = self.db.connect()
        conn.execute("UPDATE dieter_memory_pending SET at = ?", (time.time() - 3600,))
        conn.commit()
        model = FakeModel({"add": [{"text": "Heart checkup came back fine", "kind": "moment", "level": "standard"}],
                           "update": [], "retire": []})
        result = learn.run(self.db, self.store, 1, model_call=model)[0]
        self.assertTrue(result["private"])
        self.assertIn("Sees a cardiologist", model.seen[0])  # he had them unlocked in that chat
        self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM dieter_memory_pending").fetchone()[0], 0)
        with self.page():
            learned = next(n for n in self.store.notes() if n["text"] == "Heart checkup came back fine")
        self.assertEqual(learned["level"], "restricted")
        self.assertNotIn("Heart checkup", self.store.context())

    def test_a_failed_call_is_tried_again_later(self):
        self.say("I'm learning the cello", minutes_ago=60)

        def broken(system, messages):
            raise RuntimeError("model down")
        self.assertEqual(learn.run(self.db, self.store, 1, model_call=broken), [])
        model = FakeModel({"add": [{"text": "Learning the cello", "kind": "ongoing", "level": "standard"}],
                           "update": [], "retire": []})
        self.assertEqual(learn.run(self.db, self.store, 1, model_call=model)[0]["added"], 1)

    def test_one_persons_chats_never_reach_anothers_memory(self):
        self.say("my partner's name is Sam", minutes_ago=60, user_id=2)
        self.say("I like rye bread", minutes_ago=60, user_id=1)
        model = FakeModel(nothing())
        learn.run(self.db, self.store, 1, model_call=model)
        self.assertNotIn("Sam", json.dumps(model.seen))
        self.as_user(2)
        self.assertEqual(self.store.notes(), [])

    def test_private_chats_left_in_the_log_are_skipped(self):
        conversations.add(self.db, user_id=1, said="(private: restricted memories were unlocked; not saved)",
                          answered_by="claude")
        conn = self.db.connect()
        conn.execute("UPDATE dieter_conversations SET at = ?", (at(3600),))
        conn.commit()
        self.assertEqual(learn.ready(self.db, 1), [])
