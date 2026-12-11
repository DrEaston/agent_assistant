"""Studio #143's synthetic gate for the invited-athlete pilot."""

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from apps.trainer import baseline, coach, coros, onboarding, source_policy, strava
from database import Database, reset_current_user_id, set_current_user_id


class As:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio143PilotGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "pilot.db"))
        self.db.init()
        self.coros_athlete = self._user("coros-athlete", "runner")
        self.strava_athlete = self._user("strava-athlete", "runner")
        self.control = self._user("control-athlete", "runner")
        self.coach_one = self._user("coach-one", "member")
        self.coach_two = self._user("coach-two", "member")
        strava.Sync(self.db)._conn()

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _user(self, name, role):
        return self.db.create_user(f"{name}@example.com", name.replace("-", " ").title(), "x", role)

    def _consent_and_callback(self, user_id, invite_id, provider, account_id):
        records = onboarding.Onboarding(self.db)
        records.invited(user_id, invite_id)
        self.assertFalse(records.consented(user_id, provider))
        with self.assertRaisesRegex(ValueError, "Consent"):
            records.begin_oauth(user_id, provider)
        accepted = records.accept(user_id, provider, True, True)
        self.assertEqual(accepted["privacy_version"], onboarding.PRIVACY_VERSION)
        self.assertEqual(accepted["terms_version"], onboarding.TERMS_VERSION)
        nonce = records.begin_oauth(user_id, provider)
        self.assertFalse(records.consume_oauth(self.control, provider, nonce))
        self.assertTrue(records.consume_oauth(user_id, provider, nonce))
        self.assertFalse(records.consume_oauth(user_id, provider, nonce))
        return records.connected(user_id, provider, account_id)

    def _activities(self, user_id, source, prefix, start, heart_rate):
        for offset in range(5):
            day = start + timedelta(days=offset)
            self.db.add_trainer_imported_workout(
                source=source, external_id=f"{prefix}-{offset}", activity_type="Run", workout_category="run",
                title=f"Synthetic run {offset}", started_at=day.isoformat(), distance_meters=5000 + offset * 500,
                moving_time_seconds=1800 + offset * 30, average_speed_mps=3.0 + offset / 10,
                max_speed_mps=4.0 + offset / 10, average_heartrate=heart_rate - 35 + offset,
                max_heartrate=heart_rate + offset,
                user_id=user_id,
            )
        self.db._commit()

    def _link(self, athlete, coach_id):
        store = coach.CoachStore(self.db)
        with As(athlete):
            token = store.invite()
        with As(coach_id):
            store.accept(token)
        return store

    def test_studio_143_synthetic_coros_and_strava_pilot_gate(self):
        coros_record = self._consent_and_callback(self.coros_athlete, 14301, "coros", "coros-synthetic-1")
        strava_record = self._consent_and_callback(self.strava_athlete, 14302, "strava", "strava-synthetic-1")
        self.assertEqual((coros_record["connection_state"], strava_record["connection_state"]),
                         ("connected", "connected"))
        records = onboarding.Onboarding(self.db)
        records.invited(self.control, 14303)
        records.accept(self.control, "strava", True, True)
        with self.assertRaisesRegex(ValueError, "already linked"):
            records.connected(self.control, "strava", "strava-synthetic-1")

        start = date(2026, 11, 1)
        self._activities(self.coros_athlete, "coros", "coros", start, 170)
        self._activities(self.strava_athlete, "strava", "strava", start, 180)
        # The same dates in unrelated accounts are distinct, not duplicates.
        self._activities(self.control, "strava", "control", start, 160)
        coros_facts = baseline.refresh(self.db, self.coros_athlete, today=date(2026, 11, 30))
        strava_facts = baseline.refresh(self.db, self.strava_athlete, today=date(2026, 11, 30))
        control_facts = baseline.refresh(self.db, self.control, today=date(2026, 11, 30))
        self.assertEqual((coros_facts["sources"], strava_facts["sources"], control_facts["sources"]),
                         (["coros"], ["strava"], ["strava"]))
        self.assertEqual([f["usable_activity_count"] for f in (coros_facts, strava_facts, control_facts)], [5, 5, 5])
        self.assertNotEqual(coros_facts["zones"], strava_facts["zones"])

        # A COROS copy can replace only this athlete's nearby Strava row.
        local = datetime(2026, 11, 1, 6, 0)
        conn = self.db.connect()
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local=? WHERE user_id=? AND external_id=?",
                     (local.isoformat(), self.strava_athlete, "strava-0"))
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local=? WHERE user_id=? AND external_id=?",
                     (local.isoformat(), self.control, "control-0"))
        self.db._commit()
        self.assertEqual(coros.strava_copy(self.db, self.strava_athlete, local, "Run")["external_id"], "strava-0")
        self.assertIsNone(coros.strava_copy(self.db, self.coros_athlete, local, "Run"))

        self.assertTrue(source_policy.user_allows(self.db, self.coros_athlete, "ai"))
        self.assertFalse(source_policy.user_allows(self.db, self.strava_athlete, "ai"))
        self.assertFalse(source_policy.allows("unknown-future-source", "store"))
        self.assertFalse(source_policy.allows("strava", "coach"))

        store = self._link(self.coros_athlete, self.coach_one)
        self._link(self.strava_athlete, self.coach_two)
        with As(self.coach_one):
            self.assertEqual([row["athlete_id"] for row in store.my_athletes()], [self.coros_athlete])
            self.assertFalse(store.full_view(self.coros_athlete))
            with self.assertRaises(PermissionError):
                store.coaches_athlete(self.strava_athlete)  # guessed athlete ID
        with As(self.coros_athlete):
            link_id = store.my_coaches()[0]["link_id"]
            store.end(link_id)
        with As(self.coach_one):
            with self.assertRaises(PermissionError):
                store.prescribe(self.coros_athlete, "2026-12-01", "Too late", [{"reps": 1, "metres": 5000}])

        # Provider revocation is independent, durable, and removes the credential used by future jobs.
        sync = strava.Sync(self.db, call=lambda *args, **kwargs: {})
        with As(self.strava_athlete):
            self.db.update_trainer_strava_tokens("strava-synthetic-1", "access", "refresh", 9999999999,
                                                 "read,activity:read_all")
            sync.disconnect(self.strava_athlete)
        onboarding.Onboarding(self.db).revoked(self.strava_athlete, "strava")
        profile = dict(self.db.get_trainer_profile(self.strava_athlete))
        self.assertFalse(profile["strava_refresh_token"])
        self.assertEqual(onboarding.Onboarding(self.db).get(self.strava_athlete)["connection_state"], "revoked")

