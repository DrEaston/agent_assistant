"""Studio #153 regression coverage for complete, resumable COROS history."""

from datetime import datetime, timedelta, timezone

from tests.test_trainer_coros import CorosTests, fit_file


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
