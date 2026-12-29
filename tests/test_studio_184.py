"""Studio #184: one check-in per run and per run session; linked COROS and Strava copies are one run."""

import calendar
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from apps.trainer import connector, coros, recovery, routes, sessions, strava
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id

DAY = date(2026, 12, 12)


def at(hhmm):
    """A Unix time for DAY at hh:mm (tests run with the app's time zone set to UTC)."""
    h, m = (int(x) for x in hhmm.split(":"))
    return calendar.timegm(datetime(DAY.year, DAY.month, DAY.day, h, m).timetuple())


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-184.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        strava.Sync(self.db)._conn()  # the log's added columns (started_at_local, strava_external_id, ...)
        self.notify = NotifyStore(self.db)
        self.runs = []
        for patcher in (mock.patch.object(recovery.speed, "recent", side_effect=lambda *a, **k: list(self.runs)),
                        mock.patch.dict(os.environ, {"APP_TIMEZONE": "UTC"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def workout(self, source, external_id, start, seconds, linked="", replaced=False, title="Morning Run"):
        conn = self.db.connect()
        workout_id = conn.execute(
            "INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, workout_category, "
            "title, started_at, started_at_local, elapsed_time_seconds, moving_time_seconds, distance_meters, "
            "strava_external_id, strava_deleted_at) VALUES (?, ?, ?, 'Run', 'run', ?, ?, ?, ?, ?, 5000, ?, ?)",
            (source, external_id, self.user, title, DAY.isoformat(), f"{DAY.isoformat()}T{start}:00", seconds,
             seconds, linked, "replaced by COROS" if replaced else "")).lastrowid
        self.db._commit()
        return workout_id

    def recent(self, external_id, workout_id, kinds=(), points=0, summary=""):
        return {"id": external_id, "workout_id": workout_id, "day": DAY.isoformat(), "summary": summary,
                "efforts": [{"kind": k} for k in kinds], "points": points}

    def check(self, hhmm):
        return recovery.check(self.db, self.notify, self.user, today=DAY, now=at(hhmm))

    def checkins(self):
        rows = self.db.connect().execute("SELECT * FROM tr_recovery_checkins ORDER BY id").fetchall()
        return [dict(r, ids=sorted(json.loads(r["run_ids"]))) for r in rows]


class Studio184CheckinTests(_Setup):
    def setUp(self):
        super().setUp()
        # His answers arrive on DAY too: save() reads the clock, and an answer more than 4 days after the question
        # starts a new check-in, so these tests failed once the real date passed Dec 16, 2026.
        clock = mock.patch.object(recovery, "time", mock.Mock(time=lambda: at("09:15")))
        clock.start()
        self.addCleanup(clock.stop)

    def test_studio_184_answered_strava_copy_is_not_asked_again_for_its_coros_copy(self):
        strava_id = self.workout("strava", "21313098128", "06:00", 2400, replaced=True)
        self.runs = [self.recent("21313098128", strava_id, ["tempo"], 160, "tempo")]
        self.assertIsNotNone(self.check("08:00"))
        recovery.save(self.db, self.notify, self.user, "Ok. Arch a little sore at the start.")
        coros_id = self.workout("coros", "482386176175538377", "06:00", 2400, linked="21313098128")
        self.runs = [self.recent("482386176175538377", coros_id, ["tempo"], 160, "tempo")]
        self.assertIsNone(self.check("10:00"))
        self.assertEqual(len(self.checkins()), 1)

    def test_studio_184_race_day_is_one_checkin_covering_warmup_race_and_cooldown(self):
        warm = self.workout("coros", "w", "06:26", 2700)
        self.runs = [self.recent("w", warm, ["stride"] * 4, 160, "4 strides")]
        self.assertIsNone(self.check("07:20"))  # the warm-up just ended: wait for the rest of the session
        race = self.workout("coros", "r", "07:15", 1100, title="Turkey 5K race")
        cool = self.workout("coros", "c", "07:37", 1980)
        self.runs = [self.recent("c", cool), self.recent("r", race, ["mile"] * 3, 260, "3 × mile"),
                     self.recent("w", warm, ["stride"] * 4, 160, "4 strides")]
        self.assertIsNone(self.check("08:00"))  # the cool-down ended at 08:10
        question = self.check("09:30")
        self.assertEqual(question, "How did today's race feel? A one-line or voice note is enough.")
        self.assertEqual([c["ids"] for c in self.checkins()], [["c", "r", "w"]])
        self.assertEqual(len(self.notify.posted(self.user)), 1)
        self.assertIsNone(self.check("10:30"))

    def test_studio_184_a_late_piece_joins_the_open_question_without_a_second_push(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo 3.0 mi")]
        self.check("09:00")
        cool = self.workout("coros", "cool", "07:35", 900)
        self.runs.insert(0, self.recent("cool", cool))
        self.assertIsNone(self.check("09:20"))
        [checkin] = self.checkins()
        self.assertEqual(checkin["ids"], ["cool", "main"])
        self.assertIn("2 runs", checkin["question"])
        self.assertEqual(len(self.notify.posted(self.user)), 1)

    def test_studio_184_his_answer_covers_a_piece_that_arrives_afterwards(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo")]
        self.check("09:00")
        recovery.save(self.db, self.notify, self.user, "Felt strong.")
        cool = self.workout("coros", "cool", "07:35", 900)
        self.runs.insert(0, self.recent("cool", cool, ["tempo"], 160, "tempo"))
        self.assertIsNone(self.check("10:00"))
        [checkin] = self.checkins()
        self.assertEqual((checkin["ids"], checkin["answer"]), (["cool", "main"], "Felt strong."))

    def test_studio_184_a_stray_question_about_an_answered_session_goes_away(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo")]
        self.check("09:00")
        recovery.save(self.db, self.notify, self.user, "Felt strong.")
        cool = self.workout("coros", "cool", "07:35", 900)
        conn = recovery.ensure(self.db)  # asked before sessions existed (Dec 12, check-in 13)
        conn.execute("INSERT INTO tr_recovery_checkins (user_id, asked_at, run_ids, question) VALUES (?, ?, ?, ?)",
                     (self.user, at("09:30"), '["cool"]', "How did today's run feel?"))
        self.db._commit()
        self.notify.post(self.user, "trainer", "recovery:2", "How did today's run feel?", kind="recovery")
        self.runs.insert(0, self.recent("cool", cool, ["tempo"], 160, "tempo"))
        self.assertIsNone(self.check("10:00"))
        first, stray = self.checkins()
        self.assertEqual(first["ids"], ["cool", "main"])
        self.assertIsNotNone(stray["closed_at"])
        self.assertEqual(self.notify.posted(self.user), [])

    def test_studio_184_runs_hours_apart_are_separate_sessions(self):
        self.assertEqual(len(sessions.group([
            {"start": datetime(2026, 12, 12, 6), "end": datetime(2026, 12, 12, 6, 40)},
            {"start": datetime(2026, 12, 12, 17), "end": datetime(2026, 12, 12, 17, 30)}])), 2)


class Studio184ReflectionTests(_Setup):
    def setUp(self):
        super().setUp()
        self.saved_state = dict(routes._state)
        routes._state.clear()
        routes._state["db"] = self.db
        self.token = set_current_user_id(self.user)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved_state)
        super().tearDown()

    def notes(self):
        return {row["external_id"]: row["notes"] for row in self.db.connect().execute(
            "SELECT w.external_id, r.notes FROM trainer_run_reflections r JOIN trainer_imported_workouts w "
            "ON w.id = r.imported_workout_id")}

    def test_studio_433_feel_only_by_run_id_dismisses_without_provider_fields(self):
        key = self.workout("strava", "private", "06:00", 1800)
        self.runs = [self.recent("private", key, ["tempo"])]
        self.assertIsNotNone(self.check("08:00"))
        with mock.patch("core.notify.routes.store", return_value=self.notify):
            result = connector.save_run_reflection({"run_id": "private", "feel": 6})
        self.assertEqual(set(result), {"saved", "message", "dismissed_checkin", "suppressed_prompts"})
        self.assertTrue(result["dismissed_checkin"] and result["suppressed_prompts"])
        self.assertEqual(self.checkins()[0]["answer"], "Feel 6/10")
        self.assertFalse(self.notify.posted(self.user))
        self.assertIsNone(self.check("09:00"))

    def test_studio_433_latest_before_settling(self):
        self.workout("coros", "morning", "06:00", 1800)
        key = self.workout("coros", "evening", "17:00", 1800)
        self.runs = [self.recent("evening", key, ["tempo"])]
        self.assertIsNone(self.check("17:40"))
        with self.assertRaises(connector.ToolError):
            connector.save_run_reflection({"run_id": "morning", "latest": True, "note": "Easy"})
        result = connector.save_run_reflection({"latest": True, "note": "Easy"})
        self.assertFalse(result["dismissed_checkin"])
        self.assertNotIn("date", result)
        self.assertEqual(self.notes(), {"evening": "Easy"})
        self.assertIsNone(self.check("19:00"))
        self.assertFalse(self.checkins())

    def test_studio_433_injury_link_dismisses_other_copy(self):
        key = self.workout("strava", "s", "06:00", 1800)
        self.runs = [self.recent("s", key, ["tempo"])]
        self.assertIsNotNone(self.check("08:00"))
        self.workout("coros", "c", "06:00", 1800, linked="s")
        with mock.patch("core.notify.routes.store", return_value=self.notify):
            connector.injury_record({"statement": "Ankle sore", "workout_ids": ["c"]})
        self.assertEqual(self.checkins()[0]["answer"], "Ankle sore")
        self.assertFalse(self.notify.posted(self.user))

    def test_studio_433_injury_before_prompt_covers_session(self):
        key = self.workout("coros", "c", "06:00", 1800, linked="s")
        self.runs = [self.recent("c", key, ["tempo"])]
        connector.injury_record({"statement": "Ankle sore", "workout_ids": ["s"]})
        self.assertIsNone(self.check("08:00"))
        self.assertFalse(self.checkins())

    def test_studio_433_check_repairs_waiting_feel_only(self):
        key = self.workout("coros", "run", "06:00", 1800)
        self.runs = [self.recent("run", key, ["tempo"])]
        self.assertIsNotNone(self.check("08:00"))
        connector.shoes.ShoeStore(self.db).save(key, feel=4)
        self.assertIsNone(self.check("09:00"))
        self.assertEqual(self.checkins()[0]["answer"], "Feel 4/10")
        self.assertFalse(self.notify.posted(self.user))

    def test_studio_184_one_note_lands_on_every_run_of_the_race_session(self):
        self.workout("coros", "w", "06:26", 2700, linked="sw")
        self.workout("strava", "sw", "06:26", 2700, replaced=True)
        self.workout("coros", "r", "07:15", 1100, linked="sr")
        self.workout("strava", "sr", "07:15", 1100, replaced=True)
        self.workout("coros", "c", "07:37", 1980)
        connector.save_run_reflection({"date": DAY.isoformat(), "note": "Raced 5K, cramp in mile 2."})
        self.assertEqual(self.notes(), {k: "Raced 5K, cramp in mile 2." for k in ("w", "r", "c")})

    def test_studio_184_two_sessions_need_a_time_to_choose(self):
        self.workout("coros", "am", "06:00", 1800)
        self.workout("coros", "pm", "17:00", 1800)
        with self.assertRaises(connector.ToolError):
            connector.save_run_reflection({"date": DAY.isoformat(), "note": "Easy."})
        connector.save_run_reflection({"date": DAY.isoformat(), "time": "17:05", "note": "Easy."})
        self.assertEqual(self.notes(), {"pm": "Easy."})


class Studio184HoldTests(unittest.TestCase):
    """Phase 2: a watch run's Strava copy waits for COROS's copy, and is used only if COROS never sends one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-184-hold.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.analyzed = []
        self.sync = strava.Sync(self.db, speed_analyzer=lambda s, user, ext, day: self.analyzed.append(ext))
        self.sync._conn()
        self.sync._token = lambda user: "t"
        self.sync._user_for_athlete = lambda athlete: self.user
        patcher = mock.patch.dict(os.environ, {"APP_TIMEZONE": "UTC"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def connect_coros(self):
        client = coros.Coros(self.db)
        client._conn().execute("INSERT INTO tr_coros_tokens (user_id, access_token, refresh_token) "
                               "VALUES (?, 'a', 'r')", (self.user,))
        self.db._commit()
        return client

    def strava_event(self, activity_id, start="2026-12-12T06:26:06", device="COROS PACE 3", kind="Run",
                     name="Morning Run", aspect="create"):
        detail = {"id": int(activity_id), "name": name, "sport_type": kind, "type": kind,
                  "start_date_local": start + "Z", "start_date": start + "Z", "distance": 5084,
                  "moving_time": 1100, "elapsed_time": 1100, "device_name": device}
        self.sync.call = lambda url, **kw: detail
        return self.sync.handle({"object_type": "activity", "aspect_type": aspect, "object_id": str(activity_id),
                                 "owner_id": "1", "updates_json": "{}"})

    def row(self, external_id):
        return self.db.connect().execute("SELECT * FROM trainer_imported_workouts WHERE external_id = ?",
                                         (external_id,)).fetchone()

    def in_log(self):
        return {r["title"] for r in strava.log(self.db, self.user)}

    def test_studio_184_a_watch_runs_strava_copy_is_held_out_of_the_log(self):
        self.connect_coros()
        self.assertEqual(self.strava_event("21321500666", name="Turkey 5K"), "held for COROS")
        self.assertEqual(self.row("21321500666")["strava_deleted_at"], strava.HELD)
        self.assertEqual(self.analyzed, [])                     # no speed points
        self.assertEqual(self.in_log(), set())                  # not in the log
        self.assertEqual(sessions.live_runs(self.db, self.user, DAY.isoformat()), [])  # so no check-in either

    def test_studio_184_coros_copy_takes_over_a_held_strava_copy(self):
        self.connect_coros()
        self.strava_event("21321500666", start="2026-12-12T07:15:01", name="Turkey 5K")
        start = datetime(2026, 12, 12, 7, 15, 1, tzinfo=timezone.utc)
        run = {"sport": 1, "sub_sport": 0, "start": start, "local_offset": None, "moving_s": 1100,
               "elapsed_s": 1100, "distance_m": 5084, "ascent_m": 10, "avg_hr": 170, "max_hr": 185, "records": []}
        held = coros.strava_copy(self.db, self.user, coros._local(run) + timedelta(seconds=60), "Run")
        self.assertIsNotNone(held)                              # COROS finds the held copy
        coros.add_to_log(self.db, self.user, "482402901044527104", "", run, replaces=held)
        self.assertEqual(self.row("21321500666")["strava_deleted_at"], coros.REPLACED)
        coros_row = self.row("482402901044527104")
        self.assertEqual((coros_row["title"], coros_row["strava_external_id"]), ("Turkey 5K", "21321500666"))
        self.assertEqual(self.in_log(), {"Turkey 5K"})          # once, from COROS
        self.assertEqual(self.sync.release_held(self.user, now=datetime.utcnow() + timedelta(days=1)), 0)

    def test_studio_184_a_held_copy_goes_into_the_log_if_coros_never_sends_one(self):
        self.connect_coros()
        self.strava_event("21313098128")
        self.assertEqual(self.sync.release_held(self.user), 0)  # still waiting
        later = datetime.utcnow() + timedelta(hours=strava.HOLD_HOURS, minutes=1)
        self.assertEqual(self.sync.release_held(self.user, now=later), 1)
        self.assertEqual(self.row("21313098128")["strava_deleted_at"], "")
        self.assertEqual(self.analyzed, ["21313098128"])        # speed points read when it goes in
        self.assertEqual(self.in_log(), {"Morning Run"})

    def test_studio_184_an_edit_on_strava_keeps_the_hold_and_its_wait(self):
        self.connect_coros()
        self.strava_event("21313098128")
        until = self.row("21313098128")["strava_held_until"]
        self.assertEqual(self.strava_event("21313098128", name="Easy 4", aspect="update"), "held for COROS")
        row = self.row("21313098128")
        self.assertEqual((row["strava_deleted_at"], row["strava_held_until"], row["title"]),
                         (strava.HELD, until, "Easy 4"))

    def test_studio_184_coros_listing_alone_marks_a_watch_run(self):
        client = self.connect_coros()
        client._conn().execute("INSERT INTO tr_coros_activities (user_id, label_id, sport_type, day, started_at) "
                               "VALUES (?, 'L1', 100, '2026-12-12', '2026-12-12T06:27:00')", (self.user,))
        self.db._commit()
        self.assertEqual(self.strava_event("21321500695", device=""), "held for COROS")

    def test_studio_184_zwift_and_no_coros_are_not_held(self):
        self.assertEqual(self.strava_event("1", device="COROS PACE 3"), "stored")   # COROS not connected
        self.connect_coros()
        self.assertEqual(self.strava_event("2", start="2026-12-12T17:00:00", device="Zwift", kind="VirtualRide",
                                           name="Zwift - Watopia"), "stored")
        self.assertEqual(self.in_log(), {"Morning Run", "Zwift - Watopia"})


class Studio184CorosClockTests(_Setup):
    """Phase 3: the clock reaches connected people fairly and reserves the FIT budget for new activities."""

    def connect(self, user_id, checked_at=None):
        client = coros.Coros(self.db)
        client._conn().execute("INSERT INTO tr_coros_tokens (user_id, access_token, refresh_token) "
                               "VALUES (?, 'a', 'r')", (user_id,))
        self.db._commit()
        if checked_at is not None:
            client.put(f"pass_at_{user_id}", checked_at)
        return client

    def test_studio_184_coros_clock_checks_oldest_connected_people_until_its_budget(self):
        newer = self.db.create_user("newer@example.test", "Newer", "x")
        client = self.connect(self.user, checked_at=20)
        self.connect(newer, checked_at=10)
        seen = []
        fake = mock.Mock()
        fake.connected_users.return_value = client.connected_users()
        fake.sync.side_effect = lambda user_id, force=False: seen.append((user_id, force))
        moments = iter((0, 0, 61))
        saved = dict(routes._state)
        routes._state.update({"db": self.db})
        try:
            with mock.patch.object(routes, "coros_client", return_value=fake), \
                    mock.patch.object(routes, "sync") as strava_sync:
                checked = routes.coros_clock_tick(budget_seconds=60, monotonic=lambda: next(moments))
        finally:
            routes._state.clear()
            routes._state.update(saved)
        self.assertEqual((checked, seen), (1, [(newer, True)]))
        strava_sync.return_value.release_held.assert_called_once_with(newer)

    def test_studio_184_new_coros_activity_uses_fit_budget_before_history(self):
        client = self.connect(self.user)
        client.put(f"since_{self.user}", "2026-12-01T00:00:00")
        conn = client._conn()
        conn.execute("INSERT INTO tr_coros_activities (user_id,label_id,sport_type,day) "
                     "VALUES (?, 'OLD', 100, '2026-11-01')", (self.user,))
        conn.execute("INSERT INTO tr_coros_activities (user_id,label_id,sport_type,day) "
                     "VALUES (?, 'NEW', 100, '2026-12-12')", (self.user,))
        self.db._commit()
        downloaded = []
        run = {"sport": 1, "sub_sport": 0, "start": datetime(2026, 12, 12, tzinfo=timezone.utc),
               "local_offset": 0, "moving_s": 60, "elapsed_s": 60, "distance_m": 100,
               "ascent_m": 0, "avg_hr": 100, "max_hr": 110, "records": []}
        with mock.patch.object(client, "_ensure_history"), mock.patch.object(client, "list_window"), \
                mock.patch.object(client, "history_left", return_value=False), \
                mock.patch.object(client, "_download", side_effect=lambda user, row: (downloaded.append(row["label_id"]), run)[1]), \
                mock.patch.object(coros, "add_to_log"):
            client.bring_in(self.user, limit=1, today=DAY)
        self.assertEqual(downloaded, ["NEW"])


class Studio184ScheduleTests(unittest.TestCase):
    """Phase 4: deployments keep the shared clock frequent enough for prompt COROS intake."""

    def test_studio_184_deploy_sets_notify_tick_to_every_15_minutes_in_phoenix(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "deploy.yml").read_text()
        self.assertIn("gcloud scheduler jobs update http dieter-notify-tick", workflow)
        self.assertIn('--schedule "*/15 * * * *"', workflow)
        self.assertIn('--time-zone "America/Phoenix"', workflow)


class Studio184LogSessionTests(_Setup):
    """Phase 5: a race outing is one log entry, while every piece remains openable."""

    def test_studio_184_log_groups_race_pieces_with_totals_and_links(self):
        self.workout("coros", "warm", "06:26", 2700, title="Warm-up")
        self.workout("coros", "race", "07:15", 1100, title="Turkey 5K race")
        self.workout("coros", "cool", "07:37", 1980, title="Cool-down")
        [session] = sessions.recent(self.db, self.user)
        self.assertEqual((session["title"], session["miles"], session["minutes"]),
                         ("Run session", 9.32, 96))
        self.assertEqual([run["external_id"] for run in session["runs"]], ["warm", "race", "cool"])

    def test_studio_184_run_page_session_keeps_each_piece(self):
        self.workout("coros", "warm", "06:26", 2700, title="Warm-up")
        self.workout("coros", "race", "07:15", 1100, title="Turkey 5K race")
        selected = sessions.view(sessions.session_of(self.db, self.user, DAY, "race"))
        self.assertEqual([run["title"] for run in selected["runs"]], ["Warm-up", "Turkey 5K race"])


class Studio184CorosDayTests(_Setup):
    """Phase 6: the FIT file's local start remains authoritative after later summary refreshes."""

    def test_studio_184_coros_listing_does_not_replace_the_fits_local_day(self):
        client = coros.Coros(self.db)
        client._conn().execute(
            "INSERT INTO tr_coros_activities "
            "(user_id,label_id,sport_type,day,started_at,fit_key,fit_at) "
            "VALUES (?, 'RUN', 100, '2026-12-11', '2026-12-11T07:00:00', 'coros/run.fit', '2026-12-11T15:00:00')",
            (self.user,),
        )
        self.db._commit()
        answer = {"content": [{"type": "text", "text": json.dumps({
            "records": [{"labelId": "RUN", "sportType": 100, "date": 20261128}]
        })}]}
        with mock.patch.object(client, "tool", return_value=answer):
            client.list_window(self.user, date(2026, 11, 28), date(2026, 12, 12))
        saved = client._conn().execute(
            "SELECT day, started_at FROM tr_coros_activities WHERE user_id = ? AND label_id = 'RUN'", (self.user,)
        ).fetchone()
        self.assertEqual((saved["day"], saved["started_at"]), ("2026-12-11", "2026-12-11T07:00:00"))


if __name__ == "__main__":
    unittest.main()
