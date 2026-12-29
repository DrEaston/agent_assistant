"""Shoes and the after-run check-in (apps/trainer/shoes.py)."""

import tempfile
import unittest
import warnings
from datetime import date, timedelta
from pathlib import Path

from database import Database, reset_current_user_id, set_current_user_id

from apps.trainer import coros, shoes, strava


class ShoeStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "shoes.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.other = self.db.create_user("other@example.com", "Other", "x", "member")
        self.token = set_current_user_id(self.user)
        self.store = shoes.ShoeStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def run_on(self, days_ago, metres=10000, external_id=None, user=None, kind="Run"):
        day = (date.today() - timedelta(days=days_ago)).isoformat()
        conn = self.db.connect()
        cur = conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, "
                           "started_at, distance_meters) VALUES ('strava', ?, ?, ?, ?, ?, ?)",
                           (external_id or f"{days_ago}{metres}{kind}", user or self.user, kind, f"Run {days_ago}",
                            f"{day}T07:00:00", metres))
        conn.commit()
        return cur.lastrowid

    def test_new_runs_wait_for_the_check_in_until_answered_or_skipped(self):
        old = self.run_on(30)
        ride = self.run_on(1, kind="Ride")
        a, b = self.run_on(2), self.run_on(0, metres=1609.344 * 6)
        self.run_on(0, user=self.other, external_id="theirs")
        self.assertEqual([r["workout_id"] for r in self.store.waiting()], [b, a])   # newest first; not old, not rides
        self.assertNotIn(old, [r["workout_id"] for r in self.store.waiting()])
        self.assertNotIn(ride, [r["workout_id"] for r in self.store.waiting()])
        self.assertEqual(self.store.waiting()[0]["miles"], 6.0)
        peg = self.store.add("Pegasus 41", "Nike", "Pegasus", "100")
        fly = self.store.add("Vaporfly")
        self.store.save(b, peg, "7", "Calf a bit tight")
        self.store.skip(a)
        self.assertEqual(self.store.waiting(), [])
        self.assertEqual(self.store.count_waiting(), 0)
        # How it felt alone (no shoes) also counts as checked in: the box goes away
        c = self.run_on(1)
        self.assertEqual([r["workout_id"] for r in self.store.waiting()], [c])
        self.store.save(c, None, "3", "")
        self.assertEqual(self.store.waiting(), [])
        saved = self.store.for_run(b)
        self.assertEqual((saved["shoe"], saved["feel"], saved["feel_label"], saved["note"]),
                         ("Pegasus 41", 7, "hard", "Calf a bit tight"))
        # Saving again moves the run to the other pair, keeps how it felt
        self.store.save(b, fly, "", "")
        self.assertEqual(self.store.for_run(b)["shoe"], "Vaporfly")
        self.assertEqual(self.store.for_run(b)["feel"], 7)
        miles = {s["name"]: s["miles"] for s in self.store.shoes()}
        self.assertEqual(miles, {"Vaporfly": 6.0, "Pegasus 41": 100.0})
        self.assertEqual(self.store.shoes()[0]["name"], "Vaporfly")          # the pair worn last comes first

    def test_dated_defaults_retries_exceptions_and_retirement(self):
        a, b = self.store.add("Blue"), self.store.add("Red")
        sync = strava.Sync(self.db)
        def send(key, at, metres=5000, kind="Run", user=self.user):
            sync._store(user, {"id": key, "sport_type": kind, "start_date_local": "2025-05-01T" + at,
                               "distance": metres, "gear": {"name": "Blue"}})
            return self.store.workout_id(key)

        explicit = send("a", "10:00")
        self.store.save(explicit, b)
        self.store.set_default(a, "2025-05-01T09:00")
        send("a", "10:00")
        self.assertEqual(self.store.for_run(explicit)["shoe_id"], b)
        self.assertIsNone(self.store.for_run(send("b", "08:59"))["shoe_id"])
        self.assertIsNone(self.store.for_run(send("c", "09:01", kind="Ride"))["shoe_id"])
        run = send("d", "09:00", kind="TrailRun")
        send("d", "09:00", 6000)
        send("d", "09:00", user=self.other)
        self.assertEqual(self.store.for_run(run)["shoe_id"], a)
        self.assertEqual(self.db.connect().execute(
            "SELECT COUNT(*) FROM trainer_workout_shoes WHERE user_id=?", (self.other,)).fetchone()[0], 0)
        self.assertEqual({s["name"]: s["miles"] for s in self.store.shoes()}, {"Blue": 3.7, "Red": 3.1})
        self.store.save(run, b, 6, "Rolling hills")
        send("d", "09:00", 6000)
        self.assertEqual({s["name"]: s["runs"] for s in self.store.shoes()}, {"Blue": 0, "Red": 2})
        self.store.save(run, clear=True)
        send("d", "09:00")
        self.store.from_strava(days=30000)
        self.assertEqual(self.store.for_run(run)["note"], "Rolling hills")
        self.assertIsNone(self.store.for_run(run)["shoe_id"])
        strava.add_manual(self.db, self.user, "2025-05-02", "Run", miles=4)
        self.assertEqual(next(s for s in self.store.shoes() if s["id"] == a)["runs"], 2)  # includes earlier Strava gear
        self.store.retire(a)
        self.assertFalse(any(s["default_since"] for s in self.store.shoes()))
        with self.assertRaises(shoes.Invalid):
            self.store.set_default(a)
        retired_run = send("e", "12:00")
        self.store.from_strava(days=30000)
        self.assertIsNone(self.store.for_run(retired_run)["shoe_id"])
        token = set_current_user_id(self.other)
        try:
            with self.assertRaises(shoes.Invalid):
                self.store.set_default(b)
        finally:
            reset_current_user_id(token)

    def test_default_keeps_feedback_and_uses_local_time_for_utc_only_imports(self):
        from unittest.mock import patch
        pair = self.store.add("Road")
        self.store.set_default(pair, "2025-07-03")
        with patch.dict("os.environ", APP_TIMEZONE="America/Phoenix"):
            for key, hour in [(10, "06"), (11, "07")]:
                strava.Sync(self.db)._store(self.user, {"id": key, "sport_type": "Run", "distance": 1000,
                                                       "start_date": f"2025-07-03T{hour}:00:00Z"})
        self.assertIsNone(self.store.for_run(self.store.workout_id(10))["shoe_id"])
        assigned = self.store.workout_id(11)
        self.assertEqual(self.store.waiting(today=date(2025, 7, 3))[0]["assigned"]["shoe_id"], pair)
        self.store.save(assigned, feel=3)
        self.assertEqual(self.store.for_run(assigned)["shoe_id"], pair)
        self.assertNotIn(assigned, [r["workout_id"] for r in self.store.waiting(today=date(2025, 7, 3))])

    def test_watch_takeover_held_copy_and_split(self):
        from datetime import datetime, timezone
        a, b = self.store.add("First"), self.store.add("Second")
        self.store.set_default(a, "2025-04-01")
        sync = strava.Sync(self.db)
        start = "2025-04-01T09:00:00"
        activity = {"id": 42, "sport_type": "Run", "distance": 5000, "start_date_local": start}
        sync._store(self.user, activity, hold=True)
        self.assertEqual(self.store.shoes()[0]["runs"], 0)
        sync.speed_analyzer = lambda *args: None
        sync.release_held(self.user)
        old = coros.strava_copy(self.db, self.user, datetime.fromisoformat(start), "Run")
        self.assertEqual(self.store.for_run(old["id"])["shoe_id"], a)
        run = dict(start=datetime.fromisoformat(start).replace(tzinfo=timezone.utc), local_offset=0,
                   sport=1, distance_m=5500, elapsed_s=1300, moving_s=1200, ascent_m=2,
                   avg_hr=122, max_hr=150, records=[])
        coros.add_to_log(self.db, self.user, "watch", "", run, replaces=old)
        sync._store(self.user, activity)
        self.assertEqual([(s["runs"], s["miles"]) for s in self.store.shoes()], [(1, 3.4), (0, 0)])
        workout = self.store.workout_id("watch")
        self.store.replace(workout, [{"shoe_id": a, "distance_meters": 1500},
                                     {"shoe_id": b, "distance_meters": 4000}])
        coros.add_to_log(self.db, self.user, "watch", "", run)
        self.assertEqual(sorted(s["miles"] for s in self.store.shoes()), [0.9, 2.5])

    def test_connector_changes_only_one_run_and_rejects_ambiguous_requests(self):
        from unittest.mock import patch
        from apps.trainer import connector, routes
        from core.connector.tools import ToolError

        pair, other = self.store.add("Daily"), self.store.add("Track")
        tools = connector.tools()
        with patch.dict(routes._state, db=self.db), patch.object(connector, "ai_allowed", return_value=True):
            tools.call("trainer_set_default_shoe", {"shoe_id": pair, "effective_at": "2025-03-01"})
            inventory = tools.call("trainer_shoes", {})["shoes"]
            self.assertEqual(inventory[0]["default_since"], "2025-03-01T00:00:00")
            self.assertNotIn("miles", inventory[0])
            day = "2025-03-03"
            first = strava.add_manual(self.db, self.user, day, "Run", miles=4)
            second = strava.add_manual(self.db, self.user, day, "Run", miles=5)
            with self.assertRaises(ToolError):
                tools.call("trainer_set_run_shoes", {"date": day, "shoe_id": other})
            for _ in range(2):
                tools.call("trainer_set_run_shoes", {"run_id": first, "shoe_id": other})
            self.assertEqual({s["name"]: s["miles"] for s in self.store.shoes()}, {"Daily": 5, "Track": 4})
            tools.call("trainer_set_run_shoes", {"run_id": first, "segments": [
                {"shoe_id": pair, "miles": 1}, {"shoe_id": other, "miles": 3}]})
            self.assertEqual(self.store.for_run(self.store.workout_id(first))["shoe"], "Daily, Track")
            with self.assertRaises(ToolError):
                tools.call("trainer_set_run_shoes", {"run_id": first, "segments": [
                    {"shoe_id": pair, "miles": 3}, {"shoe_id": other, "miles": 3}]})
            self.assertEqual({s["name"]: s["miles"] for s in self.store.shoes()}, {"Daily": 6, "Track": 3})
            tools.call("trainer_set_run_shoes", {"run_id": second, "clear": True})
            self.assertTrue(self.store.for_run(self.store.workout_id(second))["no_shoes"])
            later = strava.add_manual(self.db, self.user, "2025-03-04", "Run", miles=7)
            self.assertEqual(self.store.for_run(self.store.workout_id(later))["shoe_id"], pair)
            tools.call("trainer_set_default_shoe", {"shoe_id": other, "effective_at": "2025-03-05"})
            new = strava.add_manual(self.db, self.user, "2025-03-06", "Run", miles=1)
            self.assertEqual(self.store.for_run(self.store.workout_id(new))["shoe_id"], other)
            self.assertEqual(self.store.for_run(self.store.workout_id(later))["shoe_id"], pair)

    def test_duplicate_zepp_import_uses_local_start_and_one_assignment(self):
        from unittest.mock import patch
        from apps.trainer.zepp import ZeppImporter

        self.store.set_default(self.store.add("Green"), "2025-03-02")
        files = [("SPORT.csv", b"type,startTime,sportTime(s),distance(m)\n"
                  b"1,2025-03-02 06:01:02+0000,1200,3200\n1,2025-03-02 14:01:02+0000,1200,3200\n")]
        with patch.dict("os.environ", APP_TIMEZONE="America/Phoenix"):
            strava.Sync(self.db)._store(self.user, {"id": 52, "sport_type": "Run", "distance": 3200,
                                                   "start_date_local": "2025-03-02T07:01:02Z"})
            for _ in range(2):
                ZeppImporter(self.db).import_files(self.user, files)
            self.assertEqual(self.store.shoes()[0]["runs"], 1)
            self.assertEqual(self.store.find_run("2025-03-02"), self.store.workout_id(52))

    def test_shoe_rules(self):
        peg = self.store.add("Pegasus 41", start_miles="395")
        with self.assertRaises(shoes.Invalid):
            self.store.add("Pegasus 41")
        with self.assertRaises(shoes.Invalid):
            self.store.add("")
        run = self.run_on(0, metres=1609.344 * 6)
        self.store.save(run, peg)
        self.assertTrue(self.store.shoes()[0]["replace"])                     # past REPLACE_MILES
        self.store.retire(peg)
        self.assertEqual(self.store.shoes(include_retired=False), [])
        self.assertFalse(self.store.shoes()[0]["replace"])
        with self.assertRaises(shoes.Invalid):
            self.store.save(run, peg, "11")
        theirs = self.run_on(0, user=self.other, external_id="theirs")
        with self.assertRaises(shoes.Invalid):
            self.store.save(theirs, peg)                                      # not his run
        token = set_current_user_id(self.other)
        try:
            with self.assertRaises(shoes.Invalid):
                self.store.retire(peg)                                        # not their pair
        finally:
            reset_current_user_id(token)


class ShoePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def test_the_shoes_page_and_a_one_tap_check_in(self):
        import secrets
        import uuid
        from datetime import datetime
        from fastapi.testclient import TestClient
        db = self.api.db
        user = db.create_user(f"shoes-{uuid.uuid4().hex[:8]}@example.com", "Shoe Runner", "x", "member")
        conn = db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user,))
        cur = conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, "
                           "started_at, distance_meters) VALUES ('strava', ?, ?, 'Run', 'Easy loop', ?, 8000)",
                           (uuid.uuid4().hex[:10], user, date.today().isoformat() + "T07:00:00"))
        conn.commit()
        workout = cur.lastrowid
        session = secrets.token_urlsafe(16)
        db.create_session(user, self.api.hash_session_token(session), (datetime.utcnow() + timedelta(days=1)).isoformat())
        client = TestClient(self.api.app)
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        client.post("/apps/trainer/shoes/add", data={"name": "Ghost 16", "start_miles": "20"})
        page = client.get("/apps/trainer/shoes").text
        self.assertIn("Ghost 16", page)
        self.assertNotIn("Which shoes?", page)
        self.assertIn("Save feedback", page)
        self.assertIn("Easy loop", page)                                       # waiting for the check-in
        self.assertNotIn("After your run", client.get("/apps/trainer").text)  # no more after-run prompt (Dec 2026)
        shoe_id = page.split('name="shoe_id" value="')[1].split('"')[0]
        updated = client.post("/apps/trainer/shoes/default", data={"pair": shoe_id, "effective_at": "2025-01-01T05:30"})
        self.assertIn("Default since 2025-01-01 05:30", updated.text)
        client.post(f"/apps/trainer/after-run/{workout}", data={"shoe_id": shoe_id, "feel": "3", "next": "/apps/trainer/shoes"})
        page = client.get("/apps/trainer/shoes").text
        self.assertNotIn("Easy loop", page)
        self.assertIn("25.0 mi", page)                                         # 20 + 5.0 (8 km)
        self.assertEqual(client.get("/apps/trainer/history").status_code, 404)   # the old pages are gone
        self.assertEqual(client.get("/apps/trainer/imports").status_code, 404)


if __name__ == "__main__":
    unittest.main()
