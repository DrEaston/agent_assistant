"""Studio #153 regression coverage for complete, resumable COROS history."""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from apps.trainer import coros, fit, strava
from tests.test_trainer_coros import EPOCH, CorosTests, fit_file


class Studio153CorosHistoryTests(CorosTests):
    def test_studio_153_walks_complete_coros_history_and_repairs_dates(self):
        self.connect()
        now = datetime.utcnow().replace(tzinfo=timezone.utc, minute=0, second=0, microsecond=0)
        for days_ago in range(5, 550, 25):
            self.add(f"H{days_ago}", now - timedelta(days=days_ago), seconds=600)

        # A summary date can be unusable while the already-saved FIT still contains the authoritative start.
        repaired_start = now - timedelta(days=200)
        data = fit_file(repaired_start, seconds=700)
        key = f"coros/{self.user}/REPAIR.fit"
        self.blobs.put(key, data)
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities "
            "(user_id,label_id,sport_type,day,started_at,fit_key,fit_bytes,fit_at) "
            "VALUES (?, 'REPAIR', 100, '', '', ?, ?, ?)",
            (self.user, key, len(data), now.replace(tzinfo=None).isoformat(timespec="seconds")),
        )
        self.db._commit()

        for _ in range(60):
            self.c.bring_in(self.user, today=now.date())
            if self.c.status(self.user)["history_state"] == "complete":
                break

        status = self.c.status(self.user)
        self.assertEqual(status["history_state"], "complete")
        self.assertTrue(status["history_completed_at"])
        self.assertFalse(status["history_left"])
        rows = self.db.connect().execute(
            "SELECT external_id FROM trainer_imported_workouts WHERE user_id=? AND source='coros'", (self.user,)
        ).fetchall()
        ids = {row[0] for row in rows}
        self.assertIn("H530", ids)
        self.assertIn("REPAIR", ids)
        repaired = self.c._conn().execute(
            "SELECT day, started_at FROM tr_coros_activities WHERE user_id=? AND label_id='REPAIR'", (self.user,)
        ).fetchone()
        self.assertEqual(repaired["day"], (repaired_start - timedelta(hours=7)).date().isoformat())
        self.assertTrue(repaired["started_at"])

        downloaded = len(self.fake.files)
        self.c.bring_in(self.user, today=now.date())
        self.assertEqual(len(self.fake.files), downloaded)


class Studio153CorosLocalTimeTests(CorosTests):
    """A FIT file whose local time is nothing like a time zone (a Zwift ride passed on by COROS) once landed in the
    log on 30 Dec 1989, next to Strava's copy of the same ride, and pulled the history's start back to 1989."""

    def zwift_file(self, start, seconds=1200):
        t0 = int((start - EPOCH).total_seconds())
        return fit_file(start, seconds=seconds, sport=2, sub_sport=58, offset=1000 - (t0 + seconds))

    def test_studio_153_an_unbelievable_fit_offset_is_ignored(self):
        start = datetime(2026, 12, 8, 1, 8, 26, tzinfo=timezone.utc)
        self.assertIsNone(fit.read(self.zwift_file(start))["local_offset"])
        self.assertEqual(fit.read(fit_file(start, offset=0))["local_offset"], 0)
        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            self.assertEqual(coros._local(fit.read(self.zwift_file(start))), datetime(2026, 12, 7, 18, 8, 26))

    def test_studio_153_a_ride_saved_on_1989_is_put_back_and_replaces_stravas_copy(self):
        self.connect()
        since = datetime.fromisoformat(self.c.since(self.user)).replace(tzinfo=timezone.utc)
        start = since + timedelta(hours=2)
        local = (start - timedelta(hours=7)).replace(tzinfo=None)
        # Strava's copy of the same Zwift ride, at the right local time
        self.db.add_trainer_imported_workout(external_id="ZWIFT", activity_type="VirtualRide", title="Zwift - Watopia",
                                             started_at=local.date().isoformat(), user_id=self.user)
        conn = strava.Sync(self.db)._conn()
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local = ? WHERE external_id = 'ZWIFT'",
                     (local.isoformat(),))
        # What an earlier pass saved: the FIT file is kept, but the activity sits on 1989-12-30
        data = self.zwift_file(start)
        key = f"coros/{self.user}/RIDE.fit"
        self.blobs.put(key, data)
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities (user_id,label_id,sport_type,day,started_at,distance_m,seconds,fit_key,"
            "fit_bytes,fit_at) VALUES (?, 'RIDE', 200, '2026-12-07', '1989-12-30T23:19:54', 3600, 1200, ?, ?, ?)",
            (self.user, key, len(data), since.replace(tzinfo=None).isoformat(timespec="seconds")))
        self.db.add_trainer_imported_workout(source="coros", external_id="RIDE", activity_type="VirtualRide",
                                             title="Evening Workout", started_at="1989-12-30", user_id=self.user)
        self.db._commit()

        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            self.c.bring_in(self.user, today=(since + timedelta(days=1)).date())

        rows = {r["external_id"]: r for r in conn.execute(
            "SELECT * FROM trainer_imported_workouts WHERE user_id = ?", (self.user,)).fetchall()}
        self.assertEqual(rows["RIDE"]["started_at"], local.date().isoformat())
        self.assertEqual(rows["RIDE"]["started_at_local"], local.isoformat(timespec="seconds"))
        self.assertEqual(rows["RIDE"]["title"], "Zwift - Watopia")
        self.assertEqual(rows["ZWIFT"]["strava_deleted_at"], coros.REPLACED)   # counted once, not twice
        saved = self.c._conn().execute("SELECT day, started_at FROM tr_coros_activities WHERE label_id = 'RIDE'").fetchone()
        self.assertEqual(saved["day"], local.date().isoformat())
        self.assertFalse(any(r["started_at"] < "2000" for r in rows.values()))
        before = len(self.blobs.files)
        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            self.c.bring_in(self.user, today=(since + timedelta(days=1)).date())
        self.assertEqual(len(self.blobs.files), before)   # read once; nothing else changes
