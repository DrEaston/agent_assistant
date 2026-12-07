"""Recovery check-ins (apps/trainer/recovery.py): after big efforts and every couple of days, as a chat."""

import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from apps.trainer import recovery
from core.notify.store import NotifyStore
from database import Database

# Real today, not a fixed date: recovery.check dates its last question from the real clock (time.time()),
# so a fixed date stopped matching it the day after this test was written.
TODAY = date.today()


def run(run_id, days_ago, kinds=(), points=0, summary=""):
    return {"id": run_id, "day": (TODAY - timedelta(days=days_ago)).isoformat(), "summary": summary,
            "efforts": [{"kind": k} for k in kinds], "points": points}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "recovery.db"))
        self.db.init()
        self.notify = NotifyStore(self.db)
        self.runs = []
        patcher = mock.patch.object(recovery.speed, "recent", side_effect=lambda *a, **k: list(self.runs))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, now=None):
        return recovery.check(self.db, self.notify, 1, today=TODAY, now=now or time.time())

    def test_what_counts_as_a_big_effort(self):
        self.assertTrue(recovery.is_big([{"kind": "1K"}] * 8, 191))           # 8 x 1K at threshold
        self.assertTrue(recovery.is_big([{"kind": "200"}, {"kind": "200"}], 90))  # reps, few points
        self.assertTrue(recovery.is_big([{"kind": "tempo"}], 60))             # one tempo
        self.assertTrue(recovery.is_big([{"kind": "5K"}], 0))                 # a race
        self.assertTrue(recovery.is_big([], 160))                             # lots of speed points
        self.assertFalse(recovery.is_big([{"kind": "stride"}] * 6, 105))      # strides alone
        self.assertFalse(recovery.is_big([{"kind": "rep"}], 40))              # one surge
        self.assertFalse(recovery.is_big([], 0))

    def test_asks_right_after_a_big_effort_once(self):
        self.runs = [run("r2", 1, ["1K"] * 8, 191, "8 × 1K avg 3:36"), run("r1", 2, ["stride"] * 6, 105)]
        question = self.check()
        self.assertEqual(question, "How are you recovering from yesterday's 8 × 1K avg 3:36?")
        posted = self.notify.posted(1)
        self.assertEqual(len(posted), 1)
        self.assertTrue(posted[0]["url"].startswith("/apps/trainer?dieter_asks=How%20are%20you"))
        self.assertEqual(posted[0]["push"], 1)
        self.assertIsNone(self.check())  # same run: not again

    def test_every_couple_of_days_if_he_ran(self):
        self.runs = [run("e1", 0)]
        self.assertEqual(self.check(), "How's your body feeling the last couple of days?")
        self.assertIsNone(self.check(now=time.time() + 3600))  # one waiting already
        recovery.save(self.db, self.notify, 1, "Legs feel good", "fresh")
        self.assertIsNone(self.check(now=time.time() + 86400))  # answered a day ago: not yet
        self.assertIsNotNone(self.check(now=time.time() + 3 * 86400))
        self.runs = []
        self.assertIsNone(recovery.check(self.db, self.notify, 2, today=TODAY))  # no runs: no question

    def test_answering_an_old_question_resets_the_two_days(self):
        # Dec 7: he answered a 4-day-old question, and the 2-day one came 18 minutes later.
        self.runs = [run("big", 4, ["1K"] * 8, 191, "8 × 1K")]
        self.check(now=time.time() - 4 * 86400)
        self.runs = [run("e1", 0)]
        recovery.save(self.db, self.notify, 1, "Legs are fine", "fresh")
        self.assertIsNone(self.check(now=time.time() + 18 * 60))
        self.assertIsNone(recovery.open_checkin(self.db, 1))
        self.assertIsNotNone(self.check(now=time.time() + 2 * 86400 + 60))
        self.assertIsNotNone(recovery.open_checkin(self.db, 1))

    def test_a_big_effort_replaces_an_unanswered_question(self):
        self.runs = [run("e1", 0)]
        self.check()
        self.runs = [run("big", 0, ["tempo"], 80, "tempo 3.0 mi at 5:50/mi")]
        self.check(now=time.time() + 60)
        self.assertEqual([i["title"] for i in self.notify.posted(1)],
                         ["How are you recovering from today's tempo 3.0 mi at 5:50/mi?"])

    def test_his_answer_is_saved_and_the_card_goes(self):
        self.runs = [run("r2", 1, ["1K"] * 8, 191, "8 × 1K")]
        self.check()
        recovery.save(self.db, self.notify, 1, "Calves are a bit tight but OK", "a bit tired", "calves")
        self.assertEqual(self.notify.posted(1), [])
        saved = recovery.recent(self.db, 1)[0]
        self.assertEqual((saved["answer"], saved["read"], saved["where"], saved["runs"]),
                         ("Calves are a bit tight but OK", "a bit tired", "calves", ["r2"]))
        with self.assertRaises(recovery.Invalid):
            recovery.save(self.db, self.notify, 1, "", "")
        with self.assertRaises(recovery.Invalid):
            recovery.save(self.db, self.notify, 1, "fine", "great")
        recovery.save(self.db, self.notify, 1, "Feeling fresh today", "fresh")  # unprompted: its own check-in
        self.assertEqual(len(recovery.recent(self.db, 1)), 2)
        self.assertEqual(recovery.recent(self.db, 2), [])


if __name__ == "__main__":
    unittest.main()


class ShoesFromStravaTests(unittest.TestCase):
    def setUp(self):
        from database import reset_current_user_id, set_current_user_id
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "shoes.db"))
        self.db.init()
        token = set_current_user_id(1)
        self.addCleanup(reset_current_user_id, token)

    def tearDown(self):
        self.tmp.cleanup()

    def workout(self, external_id, gear, kind="Run", days_ago=1):
        when = (date.today() - timedelta(days=days_ago)).isoformat() + "T12:00:00Z"
        conn = self.db.connect()
        cur = conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, "
                           "started_at, distance_meters, gear_name) VALUES ('strava', ?, 1, ?, 'Run', ?, 8000, ?)",
                           (external_id, kind, when, gear))
        conn.commit()
        return cur.lastrowid

    def test_strava_shoes_go_on_runs(self):
        from apps.trainer import shoes
        store = shoes.ShoeStore(self.db)
        store.add("Endorphin Speed 4")
        first = self.workout("a", "endorphin speed 4")
        second = self.workout("b", "Novablast 5")
        self.workout("c", "Novablast 5", kind="Ride")
        self.workout("d", "")
        self.assertEqual(store.from_strava(), 2)
        self.assertEqual(store.from_strava(), 0)  # once
        self.assertEqual(store.for_run(first)["shoe"], "Endorphin Speed 4")
        self.assertEqual(store.for_run(second)["shoe"], "Novablast 5")
        self.assertEqual(sorted(s["name"] for s in store.shoes()), ["Endorphin Speed 4", "Novablast 5"])
