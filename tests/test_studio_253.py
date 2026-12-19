"""Studio #253: a new COROS activity is never stuck behind the past year's files, a misread list date never decides
what waits, sync status says what's waiting and why, held Strava copies still come in, and each athlete's daily
files are their own."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from apps.trainer import coros, routes, strava
from tests.test_trainer_coros import CorosTests, fit_file


class Studio253CorosTests(CorosTests):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def now(self):
        return datetime.utcnow().replace(tzinfo=timezone.utc, second=0, microsecond=0)

    def past(self, user, count, used_files):
        """`count` past activities still to read (the year coming in) and `used_files` files read in the last day."""
        conn, stamp = self.c._conn(), datetime.utcnow() - timedelta(hours=2)
        for k in range(count):
            conn.execute("INSERT INTO tr_coros_activities (user_id, label_id, sport_type, day) VALUES (?, ?, 100, ?)",
                         (user, f"PAST{user}-{k}", f"2025-06-{(k % 28) + 1:02d}"))
            self.fake.files[f"PAST{user}-{k}"] = fit_file(datetime(2025, 6, (k % 28) + 1, 14, tzinfo=timezone.utc))
        for k in range(used_files):
            conn.execute("INSERT INTO tr_coros_activities (user_id, label_id, sport_type, day, started_at, fit_at) "
                         "VALUES (?, ?, 100, '2025-07-01', '2025-07-01T07:00:00', ?)",
                         (user, f"READ{user}-{k}", (stamp + timedelta(minutes=k)).isoformat(timespec="seconds")))
        self.db._commit()

    def first_coros(self, user):
        row = self.db.connect().execute("SELECT external_id FROM trainer_imported_workouts WHERE user_id = ? AND "
                                        "source = 'coros' ORDER BY id LIMIT 1", (user,)).fetchone()
        return row[0] if row else None

    def coros_ids(self, user):
        return {r[0] for r in self.db.connect().execute(
            "SELECT external_id FROM trainer_imported_workouts WHERE user_id = ? AND source = 'coros'", (user,))}

    def test_studio_253_the_past_never_takes_the_files_kept_for_new_runs(self):
        self.connect()
        self.past(self.user, 30, used_files=coros.FIT_PER_DAY - coros.NEW_RESERVE)
        self.add("TODAY", self.now() - timedelta(hours=1), seconds=1200)
        self.assertEqual(self.c.bring_in(self.user, today=self.now().date()), 1)
        self.assertEqual(self.coros_ids(self.user), {"TODAY"})       # no past file was fetched
        self.assertEqual(self.c.used_today(self.user), coros.FIT_PER_DAY - coros.NEW_RESERVE + 1)
        self.assertEqual(self.c.status(self.user)["waiting_new"], 0)

    def test_studio_253_a_misread_list_date_does_not_put_a_new_run_behind_the_past(self):
        self.connect()
        self.past(self.user, 5, used_files=0)
        # Past rows with no list date used to go first; Dec 15's run was listed as Dec 2.
        self.c._conn().execute("UPDATE tr_coros_activities SET day = '' WHERE user_id = ? AND label_id LIKE 'PAST%'",
                               (self.user,))
        self.db._commit()
        start = self.now() - timedelta(hours=1)
        self.fake.activities.append({"labelId": "482479168657850469", "sportType": 100,
                                     "date": int((start - timedelta(days=13)).strftime("%Y%m%d"))})
        self.fake.files["482479168657850469"] = fit_file(start, seconds=1500)
        self.c.bring_in(self.user, limit=1, today=self.now().date())
        self.assertEqual(self.first_coros(self.user), "482479168657850469")   # read before any past one
        row = self.c._conn().execute("SELECT day, started_at FROM tr_coros_activities WHERE label_id = "
                                     "'482479168657850469'").fetchone()
        self.assertEqual(row["day"], (start - timedelta(hours=7)).date().isoformat())   # the FIT's own date wins

    def test_studio_253_used_up_files_are_reported_honestly_and_the_run_comes_in_later(self):
        self.connect()
        self.past(self.user, 3, used_files=coros.FIT_PER_DAY)
        self.add("WAITS", self.now() - timedelta(hours=1), seconds=1200)
        self.assertEqual(self.c.bring_in(self.user, today=self.now().date()), 0)
        status = self.c.status(self.user)
        self.assertEqual(status["waiting_new"], 1)
        oldest = self.c._conn().execute("SELECT MIN(fit_at) FROM tr_coros_activities WHERE user_id = ? AND "
                                        "fit_at != ''", (self.user,)).fetchone()[0]
        self.assertEqual(status["limit_frees_at"],
                         (datetime.fromisoformat(oldest) + timedelta(hours=24)).isoformat(timespec="seconds"))
        # A day later the files free up: the new run is read first, before the past.
        self.c._conn().execute("UPDATE tr_coros_activities SET fit_at = '2026-01-01T00:00:00' WHERE user_id = ? AND "
                               "label_id LIKE 'READ%'", (self.user,))
        self.db._commit()
        self.c.bring_in(self.user, limit=1, today=self.now().date())
        self.assertEqual(self.first_coros(self.user), "WAITS")
        self.assertEqual(self.c.status(self.user)["waiting_new"], 0)

    def test_studio_253_held_strava_copy_comes_in_then_the_late_coros_copy_replaces_it_once(self):
        self.connect()
        self.past(self.user, 1, used_files=coros.FIT_PER_DAY)
        start = self.now() - timedelta(hours=4)
        local = (start - timedelta(hours=7)).replace(tzinfo=None)
        self.add("LATE", start, seconds=1500)
        self.c.bring_in(self.user, today=self.now().date())   # COROS can't read it today
        sync = strava.Sync(self.db)
        conn = sync._conn()
        self.db.add_trainer_imported_workout(external_id="S253", activity_type="Run", workout_category="run",
                                             title="Afternoon Run", started_at=local.date().isoformat(),
                                             user_id=self.user)
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local = ?, strava_deleted_at = ?, "
                     "strava_held_until = ? WHERE external_id = 'S253'",
                     (local.isoformat(timespec="seconds"), strava.HELD,
                      (datetime.utcnow() - timedelta(minutes=1)).isoformat(timespec="seconds")))
        self.db._commit()
        self.assertEqual(sync.release_held(self.user), 1)    # the wait ended: Strava's copy is in his log
        row = conn.execute("SELECT strava_deleted_at FROM trainer_imported_workouts WHERE external_id = 'S253'").fetchone()
        self.assertEqual(row["strava_deleted_at"], "")
        self.c._conn().execute("UPDATE tr_coros_activities SET fit_at = '2026-01-01T00:00:00' WHERE user_id = ? AND "
                               "label_id LIKE 'READ%'", (self.user,))
        self.db._commit()
        self.c.bring_in(self.user, limit=1, today=self.now().date())
        rows = {r["external_id"]: r for r in conn.execute(
            "SELECT external_id, strava_deleted_at FROM trainer_imported_workouts WHERE user_id = ? AND "
            "external_id IN ('S253', 'LATE')", (self.user,))}
        self.assertEqual(rows["S253"]["strava_deleted_at"], coros.REPLACED)   # counted once
        self.assertIn("LATE", rows)

    def test_studio_253_each_athletes_daily_files_and_activities_are_their_own(self):
        self.connect()
        first = self.user
        self.past(first, 3, used_files=coros.FIT_PER_DAY)
        self.add("FIRST", self.now() - timedelta(hours=2), seconds=1200)
        self.user = self.db.create_user("second@example.com", "Second", "x", "member")
        self.connect()
        second = self.user
        self.c.bring_in(first, today=self.now().date())
        self.add("SECOND", self.now() - timedelta(hours=1), seconds=1300)
        # The fake COROS lists one account's activities; keep only the second athlete's for their pass.
        self.fake.activities = [a for a in self.fake.activities if a["labelId"] == "SECOND"]
        self.assertEqual(self.c.bring_in(second, today=self.now().date()), 1)
        self.assertEqual(self.coros_ids(second), {"SECOND"})
        self.assertEqual(self.coros_ids(first), set())            # the first is still waiting on their own files
        self.assertEqual(self.c.status(first)["waiting_new"], 1)
        self.assertEqual(self.c.status(second)["waiting_new"], 0)

    def test_studio_253_each_strava_signal_retries_coros_without_the_page_throttle(self):
        event = {"object_type": "activity", "object_id": 253, "aspect_type": "create", "owner_id": "athlete"}
        request = SimpleNamespace(json=AsyncMock(return_value=event))
        sync = SimpleNamespace(receive=lambda value: value == event, process=lambda limit: 1,
                               _user_for_athlete=lambda athlete: self.user if athlete == "athlete" else None)
        calls = []
        client = SimpleNamespace(sync=lambda user, force=False: calls.append((user, force)))
        with patch.object(routes, "sync", return_value=sync), patch.object(routes, "coros_client", return_value=client):
            answer = asyncio.run(routes.strava_webhook(request))
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(calls, [(self.user, True)])

    def test_studio_253_activity_found_before_it_finishes_is_retried_when_fit_appears(self):
        self.connect()
        start = self.now() - timedelta(hours=1)
        self.fake.activities.append({"labelId": "STILL-RUNNING", "sportType": 100,
                                     "date": int(start.strftime("%Y%m%d"))})
        self.fake.files["STILL-RUNNING"] = fit_file(start, seconds=3600)
        real_fit = self.c._fit
        attempts = 0

        def fit_after_finish(*args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise coros.CorosError("COROS sent no FIT file for it.")
            return real_fit(*args)

        with patch.object(self.c, "_fit", side_effect=fit_after_finish):
            self.assertEqual(self.c.bring_in(self.user, today=start.date()), 0)
            row = self.c._conn().execute(
                "SELECT fit_at, fit_error FROM tr_coros_activities WHERE user_id = ? AND label_id = 'STILL-RUNNING'",
                (self.user,)).fetchone()
            self.assertEqual((row["fit_at"], row["fit_error"]), ("", ""))

            self.assertEqual(self.c.bring_in(self.user, today=start.date()), 1)
        self.assertEqual(self.coros_ids(self.user), {"STILL-RUNNING"})

    def test_studio_253_old_no_fit_failure_repairs_itself_when_activity_is_listed_again(self):
        self.connect()
        start = self.now() - timedelta(hours=1)
        self.add("FINISHED-LATER", start, seconds=3600)
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities (user_id, label_id, sport_type, fit_at, fit_error) "
            "VALUES (?, 'FINISHED-LATER', 100, ?, ?)",
            (self.user, datetime.utcnow().isoformat(timespec="seconds"), coros.NO_FIT))
        self.db._commit()

        self.assertEqual(self.c.bring_in(self.user, today=start.date()), 1)
        self.assertEqual(self.coros_ids(self.user), {"FINISHED-LATER"})

    def test_studio_253_in_progress_coros_error_is_retryable_and_repairs_stale_day_row(self):
        from unittest import mock
        self.connect()
        start = self.now() - timedelta(hours=1)
        self.add("LIVE-RUN", start, seconds=3600)
        err_msg = 'COROS\'s downloadActivityFitFiles: "This activity is still in progress; the FIT file is available after it ends."'
        self.assertTrue(coros.is_retryable_fit_error(err_msg))
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities (user_id, label_id, sport_type, day, fit_at, fit_error) "
            "VALUES (?, 'LIVE-RUN', 100, ?, ?, ?)",
            (self.user, (start.date() - timedelta(days=14)).isoformat(),
             datetime.utcnow().isoformat(timespec="seconds"), err_msg),
        )
        self.db._commit()

        # Even if the first download attempt raises the exact COROS in-progress error, fit_error stays clear.
        with mock.patch.object(self.c, "_download", side_effect=coros.CorosError(err_msg)):
            self.assertEqual(self.c.bring_in(self.user, today=start.date()), 0)
            row = self.c._conn().execute(
                "SELECT fit_at, fit_error FROM tr_coros_activities WHERE user_id = ? AND label_id = 'LIVE-RUN'",
                (self.user,),
            ).fetchone()
            self.assertEqual((row["fit_at"], row["fit_error"]), ("", ""))

        # Once the activity finishes, bring_in downloads and ingests it automatically.
        self.assertEqual(self.c.bring_in(self.user, today=start.date()), 1)
        self.assertEqual(self.coros_ids(self.user), {"LIVE-RUN"})
