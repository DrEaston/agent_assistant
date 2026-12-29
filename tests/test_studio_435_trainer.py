import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from apps.trainer import multiweek, plan
from database import Database, reset_current_user_id, set_current_user_id


def draft(**changes):
    args = dict(start="2027-01-04", goal="5K", race_date="2027-03-29", weeks="auto",
                profile="5k_10k", trailing_4=19, trailing_12=31, annual_miles=1600,
                proven_peak=40, recent_run_weeks=12, recent_ride_weeks=3,
                available_days=plan.DAYS, long_run_minutes=120)
    return multiweek.draft(**dict(args, **changes))


class RebuildTest(unittest.TestCase):
    def test_return_after_dip(self):
        weeks = draft()["weeks"]
        runs = [w["target_miles"] for w in weeks]
        self.assertEqual(len(runs), 13)
        self.assertEqual(runs[:3], [24, 28, 32])
        self.assertEqual(weeks[0]["long_run_miles"], 6)
        self.assertLess(runs[3], runs[2])
        self.assertEqual(runs[5], 40)
        self.assertTrue(41 <= runs[10] <= 43)
        self.assertTrue(runs[10] > runs[11] > runs[12])
        for change in (dict(progression_pace="conservative"), dict(recent_run_weeks=4),
                       dict(annual_miles=400), dict(recent_ride_weeks=1)):
            self.assertEqual(draft(**change)["weeks"][0]["target_miles"], 19)
        mild = draft(symptom_status="mild_manageable", proven_peak=39)["weeks"]
        self.assertEqual([w["target_miles"] for w in mild[:2]], [20, 23])
        self.assertEqual(mild[10]["target_miles"], 39)
        capped = draft(baseline_override=70, peak_miles=90)
        self.assertEqual(capped["peak_miles"], 55)
        self.assertEqual(capped["weeks"][0]["target_miles"], 40)

    def test_ambitious_boundary_and_forced_submissions(self):
        args = dict(progression_pace="ambitious", trailing_4=30, recent_run_weeks=8)
        self.assertEqual(draft(**args)["progression_pace"], "ambitious")
        for change in (dict(trailing_4=29.9), dict(recent_run_weeks=7), dict(proven_peak=0),
                       dict(injury_trend="worsening"), dict(symptom_status="mild_manageable"),
                       dict(constraints="pain"), dict(symptom_status="active")):
            result = draft(**dict(args, **change), baseline_override=50)
            self.assertEqual(result["progression_pace"], "standard")
            self.assertIn("Using Standard", result["notes"][0])
        held = draft(symptom_status="active", baseline_override=50, peak_miles=70)
        for w in held["weeks"]:
            self.assertLessEqual(w["target_miles"], 19)
            self.assertFalse(any(s["kind"] in ("race", "workout") or s["strides"] for s in w["sessions"]))

    def test_no_ride_slot_and_legacy_drafts(self):
        limited = draft(cross_training_mode="hybrid_bike", target_bike_miles=60,
                        available_days=("tue", "thu", "sat"), tuneup_races="2027-01-07")
        self.assertEqual(limited["weeks"][0]["bike_miles"], 0)
        self.assertTrue(any("could not fit" in note for note in limited["notes"]))
        old = draft()
        for key in ("progression_pace", "cross_training_mode", "target_bike_miles"):
            old.pop(key)
        for row in old["weeks"] + old["macrocycle"]:
            row.pop("bike_miles")
            row.pop("run_eq_miles")
        restored = multiweek.deserialize(multiweek.serialize(old))
        self.assertEqual(multiweek.adjust_week(restored["weeks"][0])["bike_miles"], 0)

    def test_form_and_preview_use_server_evidence(self):
        from apps.trainer import routes
        anchors = dict(trailing_4=20, trailing_12=30, proven_peak=40, recent_run_weeks=10,
                       annual_miles=1500, recent_bike_miles=24)
        with patch.object(routes, "_multiweek_anchors", side_effect=lambda *args: anchors.copy()), \
                patch.object(routes, "store") as store, patch.object(routes, "coaching"), \
                patch.object(routes, "render", side_effect=lambda name, **kw: routes._templates.get_template(name).render(**kw)):
            store.return_value.settings.return_value = plan.DEFAULTS
            store.return_value.sessions.return_value = []
            form = routes.multiweek_page()
            self.assertIn('value="ambitious" disabled', form)
            self.assertIn('value="24"', form)
            self.assertIn('1500 mi', form)
            preview = routes.multiweek_preview(
                goal="5K", start="2027-01-04", race_date="", baseline_miles="40", available_days=plan.DAYS,
                minutes_per_day="80", long_run_minutes="120", peak_miles="", tuneup_races="", down_weeks="",
                preserve_speed_reserve="", symptom_status="", progression_pace="ambitious",
                cross_training_mode="hybrid_bike", target_bike_miles="45", block="automatic",
                mode="self_coached", constraints="", profile="5k_10k", weeks="4")
            self.assertIn("Using Standard", preview)
            self.assertIn("<th>Bike</th><th>Run-Eq</th>", preview)
            store.return_value.add_session.assert_not_called()

    def test_hybrid_and_impact_protected(self):
        hybrid = draft(cross_training_mode="hybrid_bike", target_bike_miles=60)
        self.assertTrue(hybrid["requires_approval"])
        self.assertEqual([w["bike_miles"] for w in hybrid["weeks"][8:]], [60, 55, 45, 30, 15])
        for w, row in zip(hybrid["weeks"], hybrid["macrocycle"]):
            blocked = {s["day"] for s in w["sessions"] if s["kind"] in ("workout", "long", "race", "rest")}
            self.assertFalse(any(s["day"] in blocked for s in w["sessions"] if s["kind"] == "ride"))
            self.assertEqual(row["run_eq_miles"], round(w["target_miles"] + w["bike_miles"]/4, 1))
        peak = hybrid["weeks"][6]
        self.assertAlmostEqual(peak["run_eq_miles"], 50, delta=.5)
        adjusted = multiweek.adjust_week(peak, "tired")
        self.assertLess(adjusted["run_eq_miles"], peak["run_eq_miles"])
        self.assertEqual(adjusted["bike_miles"], 54)
        self.assertEqual(multiweek.scheduled_distances([dict(kind="ride", miles=30, ride_effort="indoor")])["run_eq_miles"], 10)
        protected = draft(cross_training_mode="impact_protected", recent_bike_miles=60)
        self.assertLess(protected["peak_miles"], hybrid["peak_miles"])
        self.assertFalse(draft(target_bike_miles=60)["weeks"][0]["bike_miles"])


class CalendarTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.db = Database(str(Path(folder.name) / "test.db"))
        self.db.init()
        self.addCleanup(self.db.connect().close)
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.addCleanup(reset_current_user_id, set_current_user_id(self.user))

    def test_completed_weeks_and_permitted_sources(self):
        monday = date(2027, 1, 4)
        conn = self.db.connect()
        def add(days, miles, source="coros", category="run", activity="Run", user=None):
            day = monday - timedelta(days=days)
            conn.execute("INSERT INTO trainer_imported_workouts "
                         "(external_id,user_id,source,started_at,distance_meters,workout_category,activity_type) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (str(conn.total_changes), user or self.user, source, day.isoformat(),
                          miles * 1609.344, category, activity))
        for week in (24, 25, 26):
            add(7 * week, 40)
        add(1, 12)
        add(7, 4, "fit")
        add(14, 4, "dieter")
        add(0, 90)
        add(1, 90, "strava")
        add(1, 90, "zepp")
        add(1, 90, user=self.user+1)
        add(1, 12, category="bike", activity="VirtualRide")
        add(2, 12, category="", activity="Ride")
        add(3, 12, category="", activity="cycling")
        add(4, 12, category="", activity="VirtualRide")
        add(4, 90, "strava", "bike", "Ride")
        self.db._commit()
        with patch.object(plan.clock, "today", return_value=monday + timedelta(days=2)):
            a = multiweek.history_anchors(self.db, self.user, monday + timedelta(weeks=4))
            older = multiweek.history_anchors(self.db, self.user, monday - timedelta(weeks=1))
        self.assertEqual((a["annual_miles"], a["trailing_4"], a["trailing_12"]), (140, 5, 1.7))
        self.assertEqual((a["proven_peak"], a["recent_run_weeks"], a["recent_bike_miles"]), (40, 2, 12))
        self.assertEqual(older["trailing_4"], 1)
        evidence = multiweek.ride_week_evidence(self.db, self.user, monday - timedelta(days=7))
        self.assertEqual(evidence["ride_miles"], 48)

    def test_accept_preflight_and_independent_checkoff(self):
        store = plan.PlanStore(self.db)
        block = draft(cross_training_mode="hybrid_bike", target_bike_miles=60)
        saved = multiweek.deserialize(multiweek.serialize(block))
        first, second = saved["weeks"][:2]
        second["sessions"][-1]["kind"] = "invalid"
        with self.assertRaises(multiweek.Invalid):
            multiweek.accept(saved, store)
        self.assertFalse(store.sessions(first["start"]))
        self.assertEqual(multiweek.accept(saved, store, weeks_limit=1), 1)
        self.assertFalse(store.sessions(second["start"]))
        sessions = store.sessions(first["start"])
        rides = [s for s in sessions if s["kind"] == "ride"]
        self.assertEqual(sum(s["miles"] for s in rides), 40)
        store.update_session(rides[0]["id"], status="done")
        self.assertTrue(store.session(rides[0]["id"])["done"])
        self.assertFalse(any(s["done"] for s in store.sessions(first["start"]) if s["is_run"]))
        self.assertEqual(store.week_view(first["start"])["totals"]["miles_planned"], first["target_miles"])
