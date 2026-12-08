"""Structured, private injury evidence (Studio #98 phase 1)."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import injuries, recovery
from database import Database


class InjuryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "injuries.db"))
        self.db.init()

    def tearDown(self):
        self.tmp.cleanup()

    def test_observed_and_reported_time_are_distinct_and_raw_words_survive(self):
        oid, created = injuries.record(
            self.db, 1, "It was sore when I woke up", "assistant", source_id="message-1",
            reported_at="2026-12-07T09:00:00-07:00", observed_start="2026-12-06",
            observed_precision="day", body_location="arch", laterality="left", severity=3.5)
        row = injuries.get(self.db, 1, oid)
        self.assertTrue(created)
        self.assertEqual(row["original_text"], "It was sore when I woke up")
        self.assertEqual(row["observed_start"], "2026-12-06")
        self.assertEqual(row["reported_at"], "2026-12-07T09:00:00-07:00")
        self.assertEqual(row["severity"], 3.5)

    def test_repeated_source_and_fingerprint_do_not_duplicate(self):
        values = dict(reported_at="2026-12-07", observed_start="2026-12-06", observed_precision="day")
        first = injuries.record(self.db, 1, "Shin feels better", "assistant", source_id="same", **values)
        second = injuries.record(self.db, 1, "Different parser output", "assistant", source_id="same", **values)
        self.assertEqual((first[1], second[1], first[0], second[0]), (True, False, first[0], first[0]))
        no_id = injuries.record(self.db, 1, "Arch sore", "assistant", **values)
        repeat = injuries.record(self.db, 1, " Arch   sore ", "assistant", **values)
        self.assertEqual((no_id[0], no_id[1]), (repeat[0], True))
        self.assertFalse(repeat[1])

    def test_similar_statements_and_people_stay_separate(self):
        kw = dict(reported_at="2026-12-07", observed_precision="unknown")
        a = injuries.record(self.db, 1, "Left arch sore", "assistant", **kw)[0]
        b = injuries.record(self.db, 1, "Left arch a little sore", "assistant", **kw)[0]
        c = injuries.record(self.db, 2, "Left arch sore", "assistant", **kw)[0]
        self.assertEqual(len({a, b, c}), 3)
        self.assertIsNone(injuries.get(self.db, 2, a))

    def test_episode_and_correction_cannot_cross_people(self):
        episode = injuries.create_episode(self.db, 1, "Left arch soreness", "arch", "left")
        first = injuries.record(self.db, 1, "Sore", "assistant", episode_id=episode)[0]
        corrected = injuries.record(self.db, 1, "Correction: that was the right arch", "assistant",
                                    supersedes_id=first)[0]
        self.assertEqual(injuries.get(self.db, 1, corrected)["supersedes_id"], first)
        # An undated observation must not erase known episode bounds.
        dated = injuries.record(self.db, 1, "Started yesterday", "assistant", episode_id=episode,
                                observed_start="2026-12-06", observed_precision="day")[0]
        injuries.record(self.db, 1, "Still noticeable", "assistant", episode_id=episode)
        row = self.db.connect().execute("SELECT * FROM tr_injury_episodes WHERE id=?", (episode,)).fetchone()
        self.assertEqual((row["first_observed"], row["last_observed"]), ("2026-12-06", "2026-12-06"))
        self.assertIsNotNone(dated)
        with self.assertRaises(injuries.Invalid):
            injuries.record(self.db, 2, "Sore", "assistant", episode_id=episode)
        with self.assertRaises(injuries.Invalid):
            injuries.record(self.db, 2, "Correction", "assistant", supersedes_id=first)

    def test_symptom_recovery_answer_is_adapted_once(self):
        checkin = recovery.save(self.db, None, 1, "My calf is sore", "sore", "calf")
        recovery_answer = self.db.connect().execute(
            "SELECT * FROM tr_injury_observations WHERE user_id=1").fetchall()
        self.assertEqual(len(recovery_answer), 1)
        self.assertEqual(recovery_answer[0]["source_id"], str(checkin))
        self.assertEqual(recovery_answer[0]["original_text"], "My calf is sore")
        # Running the adapter's capture again finds the same evidence.
        self.assertFalse(injuries.record(self.db, 1, "My calf is sore", "recovery_checkin",
                                         source_id=str(checkin))[1])


if __name__ == "__main__":
    unittest.main()
