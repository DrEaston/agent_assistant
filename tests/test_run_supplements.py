"""Missed watch time remains independent of imported data (Studio #434)."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from database import Database, reset_current_user_id, set_current_user_id
from apps.trainer import analysis, connector, routes, runpage, shoes, speed, strava
from apps.trainer import run_supplements as additions


class SupplementTests(unittest.TestCase):
    day = date(2026, 3, 2)
    steady = {"placement": "prepend", "miles": 2, "pace": "9:30"}
    intervals = {"reps": 4, "metres": 400, "seconds": 80, "rest_seconds": 60}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "trainer.db"))
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.user = self.db.create_user("test@example.com", "Test", "x", "admin")
        self.other = self.db.create_user("other@example.com", "Other", "x", "member")
        self.addCleanup(reset_current_user_id, set_current_user_id(self.user))
        self.enterContext(patch.dict(routes._state, db=self.db))
        strava.Sync(self.db)._conn()
        speed.ensure(self.db)
        self.workout = self.insert("s1", "strava")

    def insert(self, key, source="coros", link="", time="07:00"):
        cur = self.conn.execute("""INSERT INTO trainer_imported_workouts
            (user_id, source, external_id, strava_external_id, activity_type, workout_category,
             started_at, distance_meters, moving_time_seconds, elapsed_time_seconds, average_heartrate)
            VALUES (?,?,?,?,'Run','run',?,1609.344,600,650,145)""",
            (self.user, source, key, link, f"{self.day}T{time}:00"))
        self.conn.commit()
        return cur.lastrowid

    def test_replacement_resync_load_and_shoes(self):
        additions.save(self.db, self.user, "s1", [self.steady])
        total = additions.totals_for_run(self.db, self.user, "s1")
        self.assertAlmostEqual(total["metres"], 3218.688)
        self.assertEqual(total["seconds"], 1140)
        self.assertFalse(additions.totals_for_run(self.db, self.other, "s1"))
        live = self.insert("c1", link="s1")
        self.assertEqual([r["miles"] for r in strava.log(self.db, self.user)], [3])
        self.conn.execute("UPDATE trainer_imported_workouts SET strava_deleted_at='replaced' WHERE source='strava'")
        self.conn.commit()
        store = shoes.ShoeStore(self.db)
        pair = store.add("Test")
        store.replace(live, [{"shoe_id": pair}])
        self.assertEqual(store.shoes()[0]["miles"], 3)
        self.assertEqual(list(additions.totals_by_external_id(self.db, self.user, ["s1", "c1"])), ["c1"])
        self.conn.execute("UPDATE trainer_imported_workouts SET distance_meters=3218.688 WHERE id=?", (live,))
        self.conn.commit()
        shoes.assign_import(self.db, self.user, "coros", "c1")
        self.assertEqual(store.shoes()[0]["miles"], 4)
        week = strava.summary(self.db, self.user, today=self.day)["weeks"][0]
        self.assertEqual((week["runs"], week["run_miles"], week["minutes"]), (1, 4, 29))
        row, = analysis._rows(self.db, self.user, self.day)
        self.assertAlmostEqual(analysis.load(row, 190),
            analysis.load(dict(moving_time_seconds=600, average_heartrate=145), 190) +
            analysis.load(dict(moving_time_seconds=1140, workout_category="run"), 190))
        self.assertEqual(routes.store().week_view(self.day)["totals"]["miles_run"], 4)
        for bad in [dict(self.steady, km=1), dict(self.steady, pace="1:60"), dict(self.steady, miles=float("nan")),
                    dict(self.intervals, reps=0), dict(self.intervals, rest_seconds=-1)]:
            with self.assertRaises(ValueError):
                additions.save(self.db, self.user, "c1", [self.steady, bad], replace=True)
        self.assertEqual(additions.totals_for_run(self.db, self.user, "c1"), total)
        additions.save(self.db, self.user, "s1", [], clear=True)
        self.assertEqual(store.shoes()[0]["miles"], 2)

    def test_load_without_stream_and_fit_isolation(self):
        self.insert("c1")
        before = speed._rows(self.db, self.user, self.day)
        model = speed.model_at(before, self.day)
        additions.save(self.db, self.user, "c1", [self.intervals])
        known = dict(model, cs=4, vmax=5.5, d_prime=150)
        with patch.object(speed, "model_at", return_value=known):
            week = speed.weekly(self.db, self.user, [self.day])[self.day]
            self.assertEqual((week["speed_work"], week["near_top"]), (320, 1600))
            self.assertEqual(speed.recent(self.db, self.user, fast_only=True)[0]["points"], 320)
            page = runpage.explore(self.db, self.user, "c1")
            self.assertEqual((page["moving"], page["added_elapsed"]), ("15:20", "8:20"))
            self.assertEqual(page["speed_work"], 320)
            self.assertTrue(all(e["manual"] for e in page["efforts"]))
            self.assertFalse(page["bests"])
        self.assertEqual(speed.model_at(speed._rows(self.db, self.user, self.day), self.day), model)
        self.assertEqual(speed._rows(self.db, self.user, self.day), before)

    def test_measured_bests_and_default_shoe(self):
        store = shoes.ShoeStore(self.db)
        pair = store.add("Default")
        store.set_default(pair, "2026-01-01")
        live = self.insert("c3", time="18:00")
        shoes.assign_import(self.db, self.user, "coros", "c3")
        self.conn.execute("""INSERT INTO tr_run_speed
            (user_id,external_id,day,version,efforts_json,hist_json,bests_json,best5_mps)
            VALUES (?,'c3',?,14,'[]','{"fast":[20,100]}','{"1000":210,"5000":1150}',5.5)""",
            (self.user, str(self.day)))
        self.conn.commit()
        before = speed.model_at(speed._rows(self.db, self.user, self.day), self.day)
        original = runpage.detail(self.db, self.user, "c3")
        additions.save(self.db, self.user, "c3", [dict(self.intervals, seconds=40)])
        self.assertEqual(store.shoes()[0]["miles"], 2)
        self.assertEqual(before, speed.model_at(speed._rows(self.db, self.user, self.day), self.day))
        page = runpage.detail(self.db, self.user, "c3")
        self.assertEqual(page["bests"], original["bests"])
        self.assertEqual(page["near_sprint_metres"], 1700)
        other = store.add("Other")
        store.replace(live, [{"shoe_id": pair, "distance_meters": 800},
                             {"shoe_id": other, "distance_meters": 800}])
        self.assertEqual([r["miles"] for r in store.shoes()], [0.5, 0.5])

    def test_chat_and_removal(self):
        with self.assertRaises(connector.ToolError):
            connector.supplement_run(dict(self.steady, run_id="s1"))
        self.insert("c1")
        self.insert("c2", time="12:00")
        choices = connector.supplement_run(dict(self.steady, date=str(self.day)))
        self.assertFalse(choices["saved"])
        self.assertEqual(len(choices["choices"]), 2)
        saved = connector.supplement_run(dict(self.steady, date=str(self.day), time="12:00"))
        self.assertEqual((saved["run_id"], saved["total_miles"], saved["pace_per_mile"]), ("c2", 3, "9:40"))
        read = connector.run({"run_id": "c2"})["runs"][0]
        self.assertEqual(read["added_miles"], 2)
        changed = connector.supplement_run(dict(latest=True, segments=[self.intervals], replace=True))
        item, = changed["added_segments"]
        html = routes.run_page("c2").body.decode()
        for text in ("Combined", "Manual intervals", "8:20 elapsed", "Remove"):
            self.assertIn(text, html)
        with patch.object(routes, "_viewing") as viewing:
            viewing.get.return_value = {"coach": True}
            with self.assertRaises(routes.HTTPException):
                routes.remove_supplement("c2", "all")
        with self.assertRaises(routes.HTTPException):
            routes.remove_supplement("c1", str(item["id"]))
        self.assertEqual(routes.remove_supplement("c2", str(item["id"])).status_code, 303)
        self.assertEqual(runpage.detail(self.db, self.user, "c2")["miles"], 1)
