"""Capstone (docs/capstone_plan.md): the frozen v13 detector and the blind run-labelling page."""

import hashlib
import tempfile
import unittest
import warnings
from pathlib import Path

from database import Database, reset_current_user_id, set_current_user_id

from apps.trainer import capstone_v13, labels
from core import project_prompts

ROOT = Path(__file__).resolve().parent.parent
FROZEN_SHA256 = "ac1ee27f376ff607c9f742867a8edb355abe0a93070255ad64718acc2c62e62f"


def stream(segments):
    times, speeds, dists, t, d = [], [], [], 0, 0.0
    for seconds, mps in segments:
        for i in range(int(seconds)):
            v = mps + (0.1 if i % 7 < 3 else -0.1) if mps < 4 else mps
            times.append(t); speeds.append(v); dists.append(round(d, 1)); t += 1; d += v
    return times, speeds, dists


class FrozenDetectorTests(unittest.TestCase):
    def test_the_frozen_copy_is_unchanged(self):
        digest = hashlib.sha256((ROOT / "apps/trainer/capstone_v13.py").read_bytes()).hexdigest()
        self.assertEqual(digest, FROZEN_SHA256, "apps/trainer/capstone_v13.py is frozen for the capstone: "
                         "change apps/trainer/speed.py instead")
        self.assertEqual(capstone_v13.VERSION, 13)

    def test_frozen_detector_finds_strides_and_reps(self):
        strides = stream([(50 * 60, 2.8)] + [(20, 5.3), (60, 2.2)] * 6)
        found, _ = capstone_v13.find_efforts(*strides)
        self.assertEqual([e["kind"] for e in found], ["stride"] * 6)
        reps = stream([(900, 2.9)] + [(79, 400 / 79), (90, 2.2)] * 8 + [(600, 2.8)])
        self.assertEqual([e["kind"] for e in capstone_v13.find_efforts(*reps)[0]], ["400"] * 8)
        self.assertEqual(capstone_v13.find_efforts(*stream([(3000, 2.8)]))[0], [])


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "labels.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.other = self.db.create_user("other@example.com", "Other", "x", "member")
        self.token = set_current_user_id(self.user)
        self.store = labels.LabelStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def run_on(self, day, external_id, user=None, kind="Run", title="Morning Run"):
        conn = self.db.connect()
        cur = conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, "
                           "started_at, distance_meters, moving_time_seconds) VALUES ('strava', ?, ?, ?, ?, ?, ?, ?)",
                           (external_id, user or self.user, kind, title, f"{day}T07:00:00", 8046.72, 2700))
        conn.commit()
        return cur.lastrowid

    def test_queue_label_and_edit_keeps_history(self):
        a = self.run_on("2026-01-15", "111", title="Easy run with strides")
        b = self.run_on("2026-02-12", "222")
        self.run_on("2026-02-12", "999", user=self.other)
        result = self.store.queue_runs(["222", "111", "111", "999", "nope"], "title mentions strides")
        self.assertEqual(result, {"added": 2, "already": 1, "missing": ["999", "nope"]})
        page = self.store.page()
        self.assertEqual([r["workout_id"] for r in page["waiting"]], [a, b])   # oldest first
        self.assertEqual(page["waiting"][0]["miles"], 5.0)
        self.assertEqual(page["waiting"][0]["minutes"], 45)
        self.store.save(a, "strides", "6", "", False, "")
        self.store.save(a, "strides", "8", "100", False, "recounted from laps")
        self.assertEqual(self.store.current(a)["reps"], 8)
        rows = self.db.connect().execute("SELECT reps FROM tr_run_labels WHERE workout_id = ? ORDER BY id", (a,)).fetchall()
        self.assertEqual([r["reps"] for r in rows], [6, 8])                    # the edit is kept, not overwritten
        page = self.store.page()
        self.assertEqual([r["workout_id"] for r in page["waiting"]], [b])
        self.assertEqual(page["done"][0]["label"]["rep_metres"], 100)

    def test_the_page_shows_no_dieter_numbers(self):
        a = self.run_on("2026-01-15", "111")
        self.store.queue_runs(["111"])
        run = self.store.page()["waiting"][0]
        self.assertEqual(set(run), {"workout_id", "day", "day_label", "title", "start_time", "miles", "minutes",
                                    "time", "avg_pace", "chart", "map", "laps"})
        text = (ROOT / "apps/trainer/templates/trainer_labels.html").read_text() + \
            (ROOT / "apps/trainer/templates/trainer_label_form.html").read_text()
        for word in ("effort", "speed points", "marks", "cs_y", "suffer", "score"):
            self.assertNotIn(word, text.lower())
        self.assertIsNone(self.store.current(a))
        self.assertIsNone(run["chart"])                                        # no streams kept for this run

    def test_the_chart_is_raw_speed_with_no_marks(self):
        from apps.trainer import speed
        self.run_on("2026-01-15", "111")
        t, v, d = stream([(50 * 60, 2.8)] + [(20, 5.3), (60, 2.2)] * 6)
        speed.ensure(self.db)
        packed = speed.pack({"time": {"data": t}, "velocity_smooth": {"data": v}, "distance": {"data": d}})
        conn = self.db.connect()
        conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, series) VALUES (?, '111', '2026-01-15', ?)",
                     (self.user, packed))
        conn.commit()
        self.store.queue_runs(["111"])
        chart = self.store.page()["waiting"][0]["chart"]
        self.assertTrue(chart["points"])
        self.assertEqual(chart["marks"], [])                                   # Dieter's efforts aren't drawn
        self.assertIsNone(chart["cs_y"])

    def test_checks(self):
        a = self.run_on("2026-01-15", "111")
        with self.assertRaises(labels.Invalid):
            self.store.save(a, "strides", "6")                                 # not queued yet
        self.store.queue_runs(["111"])
        for bad in (("sprinting", "6"), ("strides", ""), ("strides", "-1"), ("strides", "500")):
            with self.assertRaises(labels.Invalid):
                self.store.save(a, *bad)
        self.store.save(a, "easy", "", reps_unsure=True)                       # unsure is allowed without a count
        self.assertTrue(self.store.current(a)["reps_unsure"])

    def test_add_a_day(self):
        self.run_on("2026-03-03", "1")
        self.run_on("2026-03-03", "2")
        self.run_on("2026-03-03", "3", kind="Ride")
        self.assertEqual(self.store.queue_day("2026-03-03"), 2)
        self.assertEqual(len(self.store.page()["waiting"]), 2)
        with self.assertRaises(labels.Invalid):
            self.store.queue_day("2026-03-04")

    def test_prompts_for_new_runs_only_and_stops_at_target(self):
        from datetime import date, timedelta
        from unittest import mock
        from core.notify.store import NotifyStore
        notify = NotifyStore(self.db)
        today = date.today()
        old = self.run_on((today - timedelta(days=30)).isoformat(), "old")
        backlog = self.run_on(today.isoformat(), "backlog")
        self.store.queue_runs(["backlog"])
        self.run_on(today.isoformat(), "ride", kind="Ride")
        self.assertEqual(self.store.prompt_new(notify), [])
        a = self.run_on(today.isoformat(), "a")
        self.assertEqual(self.store.prompt_new(notify), [a])
        posted = notify.posted(self.user)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["url"], f"/apps/trainer/labels?runs={a}#run-{a}")
        self.assertEqual(self.store.prompt_new(notify), [])  # same run: not again
        b = self.run_on(today.isoformat(), "b")
        c = self.run_on(today.isoformat(), "c")
        self.assertEqual(sorted(self.store.prompt_new(notify)), sorted([b, c]))  # one prompt for both
        self.assertEqual(len(notify.posted(self.user)), 1)
        with mock.patch.object(labels, "TARGET_LABELS", 1):
            self.store.save(backlog, "easy", "0")
            self.run_on(today.isoformat(), "d")
            self.assertEqual(self.store.prompt_new(notify), [])
        self.assertNotIn(old, self.store.prompt_new(notify))

    def test_capstone_project_prompt_counts_runs_still_waiting(self):
        a = self.run_on("2026-01-15", "111")
        self.run_on("2026-02-12", "222")
        self.store.queue_runs(["111", "222"])
        self.store.save(a, "easy", "0")

        prompt = project_prompts.for_project(self.db, {"name": "Dieter Capstone"})

        self.assertEqual(prompt["message"], "1 run needs labelling for the capstone.")
        self.assertEqual(prompt["url"], "/apps/trainer/labels")
        self.assertIsNone(project_prompts.for_project(self.db, {"name": "Another project"}))

    def test_capstone_project_prompt_is_hidden_when_labels_are_finished(self):
        a = self.run_on("2026-01-15", "111")
        self.store.queue_runs(["111"])
        self.store.save(a, "easy", "0")

        self.assertIsNone(project_prompts.for_project(self.db, {"name": "Dieter Capstone"}))


class LabelPageTests(unittest.TestCase):
    def test_page_renders(self):
        warnings.simplefilter("ignore", DeprecationWarning)
        from apps.trainer import routes
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Database(str(Path(tmp.name) / "page.db"))
        db.init()
        user = db.create_user("runner@example.com", "Runner", "x", "admin")
        old = routes._state.get("db")
        routes.configure(db)
        self.addCleanup(routes.configure, old)
        token = set_current_user_id(user)
        self.addCleanup(reset_current_user_id, token)
        conn = db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, "
                     "started_at, distance_meters, moving_time_seconds) VALUES ('strava', '111', ?, 'Run', "
                     "'Easy run with strides', '2026-01-15T07:00:00', 4889, 1729)", (user,))
        conn.commit()
        labels.LabelStore(db).queue_runs(["111"])
        html = routes.labels_page(None).body.decode()
        self.assertIn("Easy run with strides", html)
        self.assertIn("Strides or reps", html)


    def test_named_runs_only_with_map_and_basics_and_no_scores(self):
        warnings.simplefilter("ignore", DeprecationWarning)
        import json
        from apps.trainer import routes, speed
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Database(str(Path(tmp.name) / "named.db"))
        db.init()
        user = db.create_user("runner@example.com", "Runner", "x", "admin")
        old = routes._state.get("db")
        routes.configure(db)
        self.addCleanup(routes.configure, old)
        token = set_current_user_id(user)
        self.addCleanup(reset_current_user_id, token)
        conn = db.connect()
        laps = json.dumps([{"distance": 1609, "elapsed_time": 480}, {"distance": 1609, "elapsed_time": 470}])
        ids = []
        for ext, title in (("1", "Lunch Run"), ("2", "Evening Jog"), ("3", "Old Slog")):
            cur = conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, "
                               "title, started_at, distance_meters, moving_time_seconds, laps_json) VALUES "
                               "('strava', ?, ?, 'Run', ?, '2026-01-15T07:30:00', 3218, 950, ?)",
                               (ext, user, title, laps))
            ids.append(cur.lastrowid)
        speed.ensure(db)
        t = list(range(0, 600, 3))
        packed = speed.pack({"time": {"data": t}, "velocity_smooth": {"data": [3.0] * len(t)},
                             "distance": {"data": [3.0 * x for x in t]},
                             "latlng": {"data": [[40 + i * 1e-4, -75 + i * 1e-4] for i in range(len(t))]}})
        conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, series) VALUES (?, '1', '2026-01-15', ?)",
                     (user, packed))
        conn.commit()
        labels.LabelStore(db).queue_runs(["1", "2", "3"])
        html = routes.labels_page(None, runs=f"{ids[0]},{ids[1]}").body.decode()
        self.assertIn("Lunch Run", html)
        self.assertIn("Evening Jog", html)
        self.assertNotIn("Old Slog", html)
        self.assertIn("Older runs to catch up on (1)", html)
        self.assertIn("route-path", html)                  # the map
        self.assertIn("07:30", html)                       # start time
        self.assertIn("7:55 /mi average", html)            # average pace
        self.assertIn("Laps (2)", html)
        for word in ("speed points", "leg load", "detected", "cs_y", "route-fast", "route-heat", "suffer"):
            self.assertNotIn(word, html.lower())
        self.assertIn("Old Slog", routes.labels_page(None).body.decode())   # no runs given: the whole queue


if __name__ == "__main__":
    unittest.main()
