"""Structured, private injury evidence (Studio #98 phase 1)."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import connector, injuries, recovery, shoes
from database import Database, reset_current_user_id, set_current_user_id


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

    def test_page_correction_and_grouping_keep_the_original_audit_record(self):
        first = injuries.record(self.db, 1, "It was the left calf", "assistant",
                                observed_start="2026-12-06", observed_precision="day",
                                workout_ids=["run-12"], link_basis="stated")[0]
        episode = injuries.create_episode(self.db, 1, "Right calf tightness", "calf", "right")
        injuries.assign_episode(self.db, 1, first, episode)
        corrected, created = injuries.correct(
            self.db, 1, first, "Correction: it was the right calf", body_location="calf", laterality="right",
            symptom="tightness", trend="improving", episode_id=episode)
        current = injuries.history(self.db, 1)
        self.assertTrue(created)
        self.assertEqual([row["id"] for row in current["observations"]], [corrected])
        self.assertEqual(injuries.get(self.db, 1, corrected)["supersedes_id"], first)
        self.assertEqual(injuries.get(self.db, 1, first)["original_text"], "It was the left calf")
        self.assertEqual(current["observations"][0]["workout_links"],
                         [{"workout_id": "run-12", "link_basis": "stated"}])
        self.assertEqual(current["episodes"][0]["first_observed"], "2026-12-06")
        with self.assertRaises(injuries.Invalid):
            injuries.assign_episode(self.db, 2, first, episode)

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

    def test_studio_125_after_run_reflection_reaches_injury_history_once(self):
        self._activity("page-run", "2026-12-08T08:00:00Z", kind="Run")
        workout = self.db.connect().execute(
            "SELECT id FROM trainer_imported_workouts WHERE external_id='page-run'").fetchone()[0]
        token = set_current_user_id(1)
        try:
            store = shoes.ShoeStore(self.db)
            store.save(workout, feel=6, note="Ankle felt tight near the end")
            store.save(workout, feel=6, note="Ankle felt tight near the end")
        finally:
            reset_current_user_id(token)
        rows = injuries.history(self.db, 1)["observations"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_kind"], "run_reflection")
        self.assertEqual(rows[0]["workout_links"][0]["workout_id"], str(workout))

    def test_new_statements_fill_explicit_structured_fields(self):
        observation = injuries.record(
            self.db, 1, "My left calf tightness was worse near the end, 4/10", "assistant")[0]
        row = injuries.get(self.db, 1, observation)
        self.assertEqual(
            (row["body_location"], row["laterality"], row["symptom"], row["trend"], row["context"]),
            ("calf", "left", "tightness", "worsening", "end"))
        self.assertEqual((row["severity"], row["severity_min"], row["severity_max"], row["severity_unit"]),
                         (4.0, 0.0, 10.0, "rating"))

    def test_checkin_with_two_locations_creates_two_observations(self):
        recovery.save(self.db, None, 1, "Left calf is tight and right ankle is sore", "sore")
        rows = injuries.history(self.db, 1)["observations"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({(row["body_location"], row["laterality"], row["symptom"]) for row in rows},
                         {("calf", "left", "tightness"), ("ankle", "right", "soreness")})
        self.assertEqual({row["source_id"] for row in rows}, {"1:1", "1:2"})

    def test_existing_blank_rows_are_normalized_when_injury_store_reopens(self):
        observation = injuries.record(self.db, 1, "Right knee pain was better after the run", "assistant")[0]
        conn = self.db.connect()
        conn.execute("UPDATE tr_injury_observations SET body_location='',laterality='',symptom='',trend='',context='' "
                     "WHERE id=?", (observation,))
        conn.execute("DELETE FROM tr_injury_migrations WHERE name='structured-observations-v6'")
        self.db._commit()
        self.db._injuries_ready = False
        row = injuries.get(self.db, 1, observation)
        self.assertEqual((row["body_location"], row["laterality"], row["symptom"], row["trend"], row["context"]),
                         ("knee", "right", "pain", "improving", "after"))
        self.assertEqual(row["original_text"], "Right knee pain was better after the run")

    def test_existing_unknowns_are_reparsed_and_compound_rows_are_split_once(self):
        original = injuries.record(
            self.db, 1, "Left calf was tight and right ankle was sore after the run", "run_reflection",
            source_id="old-7", workout_ids=["run-7"], interpretation_status="needs_review")[0]
        conn = self.db.connect()
        conn.execute(
            "UPDATE tr_injury_observations SET body_location='',laterality='unknown',symptom='',"
            "trend='unknown',context='unknown' WHERE id=?", (original,))
        conn.execute("DELETE FROM tr_injury_migrations WHERE name='structured-observations-v6'")
        self.db._commit()
        self.db._injuries_ready = False

        current = injuries.history(self.db, 1)["observations"]
        self.assertEqual(len(current), 2)
        self.assertEqual(
            {(row["body_location"], row["laterality"], row["symptom"], row["context"]) for row in current},
            {("calf", "left", "tightness", "unknown"), ("ankle", "right", "soreness", "after")})
        self.assertEqual({row["original_text"] for row in current},
                         {"Left calf was tight and right ankle was sore after the run"})
        self.assertEqual({row["workout_links"][0]["workout_id"] for row in current}, {"run-7"})
        self.assertTrue(any(row["supersedes_id"] == original for row in current))

        self.db._injuries_ready = False
        self.assertEqual(len(injuries.history(self.db, 1)["observations"]), 2)

    def test_shared_symptom_shorthand_splits_locations_and_preserves_statement(self):
        injuries.record_symptom_statement(
            self.db, 1, "Left calf and right ankle soreness after the run, 3/10",
            "recovery_checkin", "shared-1")

        rows = injuries.history(self.db, 1)["observations"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {(row["body_location"], row["laterality"], row["symptom"]) for row in rows},
            {("calf", "left", "soreness"), ("ankle", "right", "soreness")})
        self.assertEqual({row["original_text"] for row in rows},
                         {"Left calf and right ankle soreness after the run, 3/10"})
        self.assertEqual(
            {(row["severity"], row["severity_min"], row["severity_max"], row["severity_unit"]) for row in rows},
            {(3.0, 0.0, 10.0, "rating")})

    def test_existing_numeric_severity_is_filled_during_final_normalization(self):
        observation = injuries.record(
            self.db, 1, "Left calf soreness was 3/10", "assistant", source_id="old-severity")[0]
        conn = self.db.connect()
        conn.execute(
            "UPDATE tr_injury_observations SET severity=NULL,severity_min=NULL,severity_max=NULL,severity_unit='' "
            "WHERE id=?", (observation,))
        conn.execute("DELETE FROM tr_injury_migrations WHERE name='structured-observations-v6'")
        self.db._commit()
        self.db._injuries_ready = False

        row = injuries.get(self.db, 1, observation)
        self.assertEqual((row["severity"], row["severity_min"], row["severity_max"], row["severity_unit"]),
                         (3.0, 0.0, 10.0, "rating"))

    def test_new_migration_repairs_unrated_split_companion_after_v4_completed(self):
        first = injuries.record(
            self.db, 1, "Left calf and right ankle soreness after the run", "run_reflection",
            source_id="old-split:normalized:1", severity=3, severity_min=0, severity_max=10,
            severity_unit="rating")[0]
        second = injuries.record(
            self.db, 1, "Left calf and right ankle soreness after the run", "run_reflection",
            source_id="old-split:normalized:2")[0]
        conn = self.db.connect()
        conn.execute("INSERT OR IGNORE INTO tr_injury_migrations (name,completed_at) VALUES (?,?)",
                     ("structured-observations-v4", "2026-12-09T00:00:00Z"))
        conn.execute("DELETE FROM tr_injury_migrations WHERE name='structured-observations-v6'")
        self.db._commit()
        self.db._injuries_ready = False

        rows = {row["id"]: row for row in injuries.history(self.db, 1)["observations"]}
        self.assertEqual(rows[first]["severity"], 3.0)
        self.assertEqual(
            (rows[second]["severity"], rows[second]["severity_min"], rows[second]["severity_max"],
             rows[second]["severity_unit"]),
            (3.0, 0.0, 10.0, "rating"))

    def test_severity_repair_includes_current_row_that_supersedes_original(self):
        original = injuries.record(
            self.db, 1, "Left calf and right ankle soreness after the run", "run_reflection",
            source_id="old-split")[0]
        first = injuries.record(
            self.db, 1, "Left calf and right ankle soreness after the run", "run_reflection",
            source_id="old-split:normalized:1", supersedes_id=original)[0]
        second = injuries.record(
            self.db, 1, "Left calf and right ankle soreness after the run", "run_reflection",
            source_id="old-split:normalized:2", severity=4.5, severity_min=0, severity_max=10,
            severity_unit="rating")[0]
        conn = self.db.connect()
        conn.execute("DELETE FROM tr_injury_migrations WHERE name='structured-observations-v6'")
        self.db._commit()
        self.db._injuries_ready = False

        rows = {row["id"]: row for row in injuries.history(self.db, 1)["observations"]}
        self.assertNotIn(original, rows)
        self.assertEqual(
            (rows[first]["severity"], rows[first]["severity_min"], rows[first]["severity_max"],
             rows[first]["severity_unit"]),
            (4.5, 0.0, 10.0, "rating"))
        self.assertEqual(rows[second]["severity"], 4.5)

    def _activity(self, external_id, started_at, seconds=3600, kind="Ride"):
        self.db.connect().execute(
            "INSERT INTO trainer_imported_workouts "
            "(source,external_id,user_id,activity_type,title,started_at,moving_time_seconds,elapsed_time_seconds,"
            "distance_meters) VALUES ('strava',?,?,?,?,?,?,?,?)",
            (external_id, 1, kind, kind, started_at, seconds, seconds, 20000))
        self.db._commit()

    def test_history_uses_observed_time_and_hides_superseded_evidence(self):
        first = injuries.record(self.db, 1, "Wrong side", "assistant", reported_at="2026-12-07T12:00:00Z",
                                observed_start="2026-12-06T08:00:00Z")[0]
        correction = injuries.record(self.db, 1, "Right side", "assistant", reported_at="2026-12-07T13:00:00Z",
                                     observed_start="2026-12-06T08:00:00Z", supersedes_id=first)[0]
        result = injuries.history(self.db, 1)
        self.assertEqual([row["id"] for row in result["observations"]], [correction])
        self.assertNotEqual(result["observations"][0]["observed_start"],
                            result["observations"][0]["reported_at"])

    def test_exposures_exclude_later_same_day_activity_and_include_prior_one(self):
        self._activity("before", "2026-11-27T18:00:00Z", 3600)
        self._activity("after", "2026-11-28T16:00:00Z", 3600)
        observation = injuries.record(self.db, 1, "Sore in the morning", "assistant",
                                      reported_at="2026-11-28T18:00:00Z",
                                      observed_start="2026-11-28T08:00:00Z", observed_precision="instant")[0]
        window = injuries.exposures(self.db, 1, observation)["windows"][1]
        self.assertEqual([a["activity_id"] for a in window["activities"]], ["before"])
        self.assertEqual(window["coverage"], "partial")

    def test_activity_crossing_observation_is_boundary_uncertain(self):
        self._activity("crossing", "2026-12-06T07:30:00Z", 3600)
        observation = injuries.record(self.db, 1, "Shin hurt", "assistant",
                                      observed_start="2026-12-06T08:00:00Z", observed_precision="instant")[0]
        window = injuries.exposures(self.db, 1, observation)["windows"][0]
        self.assertEqual(window["activities"], [])
        self.assertEqual(window["boundary_uncertain"][0]["activity_id"], "crossing")

    def test_no_activities_is_missing_coverage_not_zero(self):
        observation = injuries.record(self.db, 1, "Arch sore", "assistant",
                                      observed_start="2026-12-06T08:00:00Z", observed_precision="instant")[0]
        window = injuries.exposures(self.db, 1, observation)["windows"][0]
        self.assertEqual(window["coverage"], "partial")
        self.assertEqual(window["by_sport"], {})

    def test_backfill_dry_run_then_commit_is_reviewable_and_idempotent(self):
        conn = recovery.ensure(self.db)
        conn.execute("INSERT INTO tr_recovery_checkins "
                     "(user_id,asked_at,answered_at,answer,read,sore_where) VALUES (1,1,2,?,?,?)",
                     ("My arch was sore", "sore", "arch"))
        self.db._commit()
        preview = injuries.backfill(self.db, 1)
        self.assertEqual((preview["dry_run"], preview["candidates"], preview["created"]), (True, 1, 0))
        self.assertEqual(injuries.history(self.db, 1)["observations"], [])
        committed = injuries.backfill(self.db, 1, dry_run=False)
        repeated = injuries.backfill(self.db, 1, dry_run=False)
        self.assertEqual((committed["created"], repeated["created"], repeated["duplicates"]), (1, 0, 1))
        row = injuries.history(self.db, 1)["observations"][0]
        self.assertEqual((row["original_text"], row["interpretation_status"]),
                         ("My arch was sore", "needs_review"))

    def test_backfill_only_uses_current_person_and_symptom_reflections(self):
        conn = self.db.connect()
        self._activity("run-one", "2026-12-01T08:00:00Z", kind="Run")
        workout = conn.execute("SELECT id FROM trainer_imported_workouts WHERE external_id='run-one'").fetchone()[0]
        conn.execute("INSERT INTO trainer_run_reflections "
                     "(imported_workout_id,user_id,notes,body_flags_json) VALUES (?,?,?,?)",
                     (workout, 1, "Calf felt tight", '["calf tightness"]'))
        conn.execute("INSERT INTO trainer_run_reflections "
                     "(imported_workout_id,user_id,notes) VALUES (?,?,?)", (workout, 1, "Felt strong"))
        conn.execute("INSERT INTO trainer_run_reflections "
                     "(imported_workout_id,user_id,notes) VALUES (?,?,?)", (workout, 2, "Knee pain"))
        self.db._commit()
        result = injuries.backfill(self.db, 1, dry_run=False)
        self.assertEqual((result["candidates"], result["created"]), (1, 1))
        row = injuries.history(self.db, 1)["observations"][0]
        self.assertEqual(row["source_kind"], "run_reflection")
        self.assertEqual(row["observed_start"], "2026-12-01T08:00:00Z")

    def test_sparse_comparison_stays_descriptive_and_shows_missingness(self):
        observation = injuries.record(
            self.db, 1, "Arch was worse", "assistant", observed_start="2026-12-06T08:00:00Z",
            observed_precision="instant", body_location="arch", laterality="left", symptom="soreness",
            trend="worsening")[0]
        result = injuries.correlations(self.db, 1)
        self.assertEqual(result["comparison"], "descriptive_only")
        self.assertFalse(result["sample_is_comparable"])
        self.assertEqual(result["groups"]["worsening"]["observation_count"], 1)
        self.assertEqual(result["groups"]["worsening"]["examples"][0]["coverage"], "partial")
        self.assertNotIn("coefficient", result)
        self.assertEqual(result["groups"]["worsening"]["examples"][0]["observation_id"], observation)

    def test_comparison_preserves_counterexamples_competing_exposures_and_interventions(self):
        first = injuries.create_episode(self.db, 1, "First arch episode", "arch", "left")
        second = injuries.create_episode(self.db, 1, "Second arch episode", "arch", "left")
        self._activity("ride-before", "2026-12-01T06:00:00Z", kind="Ride")
        self._activity("run-before", "2026-12-02T06:00:00Z", kind="Run")
        rows = [
            ("Worse after riding", "2026-12-01T12:00:00Z", "worsening", first, "ice"),
            ("Worse the next day", "2026-12-02T12:00:00Z", "worsening", first, ""),
            ("Improving despite training", "2026-12-02T10:00:00Z", "improving", second, "stretch"),
            ("Still improving", "2026-12-03T10:00:00Z", "improving", second, ""),
        ]
        for text, observed, trend, episode, intervention in rows:
            injuries.record(self.db, 1, text, "assistant", observed_start=observed,
                            observed_precision="instant", body_location="arch", laterality="left",
                            symptom="soreness", trend=trend, episode_id=episode,
                            intervention_text=intervention)
        result = injuries.correlations(self.db, 1, hours=72)
        self.assertTrue(result["sample_is_comparable"])
        self.assertEqual(result["competing_exposures"], ["Ride", "Run"])
        self.assertTrue(any(item["trend"] == "improving" for item in result["counterexamples"]))
        self.assertEqual(len(result["interventions"]), 2)
        patterns = injuries.patterns(self.db, 1)
        self.assertEqual(patterns["patterns"][0]["observation_count"], 4)
        self.assertEqual(patterns["patterns"][0]["episode_count"], 2)

    def test_patterns_enforce_minimum_observations_and_episodes(self):
        episode = injuries.create_episode(self.db, 1, "One episode", "calf", "right")
        for index in range(2):
            injuries.record(self.db, 1, f"Calf update {index}", "assistant",
                            observed_start=f"2026-12-0{index + 1}T08:00:00Z", trend="unchanged",
                            body_location="calf", laterality="right", symptom="tightness", episode_id=episode)
        self.assertEqual(injuries.patterns(self.db, 1)["patterns"], [])

    def test_studio_124_connector_requires_history_first_and_non_causal_wording(self):
        injury_tools = connector.tools().tools
        comparison = injury_tools["trainer_injury_correlations"].description.lower()
        patterns = injury_tools["trainer_injury_patterns"].description.lower()
        self.assertIn("after calling trainer_injury_history", comparison)
        self.assertIn("counterexamples", comparison)
        self.assertIn("non-causal", comparison)
        self.assertIn("missing coverage", comparison)
        self.assertIn("as a diagnosis", patterns)
        self.assertIn("caused", patterns)


if __name__ == "__main__":
    unittest.main()
