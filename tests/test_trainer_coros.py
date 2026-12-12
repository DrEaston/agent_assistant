"""COROS (apps/trainer/coros.py, fit.py): connect with OAuth (discovery, registration, PKCE); from then on new
activities come from COROS into the log with their speed analysis, and Strava stops adding new ones. Run against a
fake COROS, with FIT files written here to the FIT protocol."""

import base64
import hashlib
import json
import struct
import tempfile
import unittest
from unittest.mock import patch
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from apps.trainer import baseline, capstone_labels, coros, fit, speed, strava
from database import Database

MCP = "https://mcpus.coros.com/mcp"
AS = "https://mcpus.coros.com"
EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)


def fit_file(start, seconds=1800, rep_every=None, sport=1, offset=-7 * 3600, burst=30, flat_speed=False, laps=(),
             watts=None, sub_sport=0):
    """A FIT file: one record a second (time, position, distance, speed, heart rate), then session and activity.
    Easy running at 3 m/s; with rep_every, 30 seconds at 6 m/s every rep_every seconds."""
    t0 = int((start - EPOCH).total_seconds())
    body = bytearray()

    def define(local, number, fields):
        body.extend(struct.pack("<BBBHB", 0x40 | local, 0, 0, number, len(fields)))
        for num, size, base in fields:
            body.extend(struct.pack("<BBB", num, size, base))

    define(0, 20, [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85), (5, 4, 0x86), (73, 4, 0x86), (3, 1, 0x02),
                   (7, 2, 0x84), (4, 1, 0x02)])
    lat, lon, d = int(33.35 / fit.SEMICIRCLE), int(-111.79 / fit.SEMICIRCLE), 0.0
    for s in range(seconds):
        v = 6.0 if rep_every and s % rep_every < burst and s > 60 else 3.0
        d += v
        shown = 3.0 if flat_speed else v   # flat_speed: the watch's own speed field smoothed flat
        power = watts(s) if watts else 0xFFFF   # 0xFFFF: no power meter (FIT's "invalid")
        body.extend(struct.pack("<BIiiIIBHB", 0, t0 + s, lat + s * 300, lon, int(d * 100), int(shown * 1000), 140,
                                power, 85 if watts else 0xFF))
    define(1, 18, [(253, 4, 0x86), (2, 4, 0x86), (5, 1, 0x00), (6, 1, 0x00), (7, 4, 0x86), (8, 4, 0x86),
                   (9, 4, 0x86), (16, 1, 0x02), (17, 1, 0x02)])
    body.extend(struct.pack("<BIIBBIIIBB", 1, t0 + seconds, t0, sport, sub_sport, seconds * 1000, seconds * 1000,
                            int(d * 100), 140, 165))
    if laps:   # laps pressed on the watch: (start second, timer seconds, metres)
        define(3, 19, [(253, 4, 0x86), (2, 4, 0x86), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)])
        for at, secs, metres in laps:
            body.extend(struct.pack("<BIIIII", 3, t0 + at + int(secs), t0 + at, int(secs * 1000), int(secs * 1000),
                                    int(metres * 100)))
    define(2, 34, [(253, 4, 0x86), (5, 4, 0x86)])
    body.extend(struct.pack("<BII", 2, t0 + seconds, t0 + seconds + offset))
    header = struct.pack("<BBHI4s", 12, 0x20, 2100, len(body), b".FIT")
    return header + bytes(body) + b"\x00\x00"


class FakeCoros:
    def __init__(self):
        self.activities, self.files, self.registered, self.codes, self.expired = [], {}, [], {}, False

    def __call__(self, url, method="GET", form=None, body=None, headers=None, raw=False):
        if url.endswith("/.well-known/oauth-protected-resource"):
            return 200, {}, json.dumps({"resource": AS, "authorization_servers": [AS]})
        if url == AS + "/.well-known/oauth-authorization-server":
            return 200, {}, json.dumps({"authorization_endpoint": AS + "/oauth2/authorize",
                                        "token_endpoint": AS + "/oauth2/token",
                                        "registration_endpoint": AS + "/connect/register"})
        if url == AS + "/connect/register":
            self.registered.append(body)
            return 201, {}, json.dumps({"client_id": "dieter-client"})
        if url == AS + "/oauth2/token":
            if form["grant_type"] == "authorization_code":
                challenge = self.codes.pop(form["code"])
                digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=")
                assert digest.decode() == challenge, "PKCE verifier doesn't match"
                return 200, {}, json.dumps({"access_token": "a1", "refresh_token": "r1", "expires_in": 3600})
            self.expired = False
            return 200, {}, json.dumps({"access_token": "a2", "refresh_token": "r1", "expires_in": 3600})
        assert url == MCP, url
        if self.expired:
            return 401, {}, "expired"
        if body["method"] == "initialize":
            return 200, {"Mcp-Session-Id": "s1"}, json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {}})
        if body["method"] == "notifications/initialized":
            return 202, {}, ""
        assert headers.get("Mcp-Session-Id") == "s1"
        name, args = body["params"]["name"], body["params"]["arguments"]
        if name == "querySportRecords":
            rows = [a for a in self.activities if args["startDate"] <= str(a["date"]) <= args["endDate"]]
            return 200, {}, "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {
                "content": [{"type": "text", "text": json.dumps({"records": rows})}]}}) + "\n\n"
        if name == "downloadActivityFitFiles":
            return 200, {}, json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"content": [
                {"type": "resource", "resource": {"uri": f"file://{args['labelId']}.fit",
                                                  "blob": base64.b64encode(self.files[args["labelId"]]).decode()}}]}})
        raise AssertionError(name)


class MemoryBlobs:
    def __init__(self):
        self.files = {}

    def put(self, key, data):
        self.files[key] = data

    def get(self, key):
        return self.files[key]


class NewRunnerHistoryTests(unittest.TestCase):
    """A runner invited in gets complete COROS history newest first, within COROS's daily limit."""

    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.user = self.db.create_user("friend@example.com", "Friend", "x", "runner")
        self.fake, self.blobs = FakeCoros(), MemoryBlobs()
        self.c = coros.Coros(self.db, self.blobs, call=self.fake, mcp_url=MCP)

    def test_complete_history_comes_in_newest_first(self):
        CorosTests.connect(self)
        since = datetime.fromisoformat(self.c.since(self.user))
        self.assertLess(abs((since - datetime.utcnow()).total_seconds()), 10)
        today = datetime.utcnow().date()
        now = datetime.utcnow().replace(tzinfo=timezone.utc, minute=0, second=0, microsecond=0)
        for days_ago in (2, 20, 40, 100, 200, 300, 400):   # the 400-day one is past the year
            CorosTests.add(self, f"R{days_ago}", now - timedelta(days=days_ago) + timedelta(hours=12), seconds=900)
        self.assertTrue(self.c.status(self.user)["history_left"])
        first = self.c.bring_in(self.user, today=today)
        self.assertGreaterEqual(first, 2)   # the last two weeks and the month before
        got = []
        for _ in range(45):   # one older month listed per pass, then a quiet-year boundary
            self.c.bring_in(self.user, today=today)
        rows = self.db.connect().execute("SELECT external_id FROM trainer_imported_workouts WHERE source = 'coros' "
                                         "ORDER BY id").fetchall()
        got = [r[0] for r in rows]
        self.assertEqual(got[:2], ["R2", "R20"])                           # newest first
        self.assertEqual(sorted(got), sorted(["R2", "R20", "R40", "R100", "R200", "R300", "R400"]))
        self.assertFalse(self.c.status(self.user)["history_left"])
        self.assertEqual(self.c.get(f"history_done_{self.user}"), "1")

    def test_studio_157_backfill_refreshes_once_after_an_out_of_order_batch(self):
        CorosTests.connect(self)
        today = datetime.utcnow().date()
        now = datetime.utcnow().replace(tzinfo=timezone.utc, minute=0, second=0, microsecond=0)
        for days_ago in (2, 9, 5):
            CorosTests.add(self, f"B{days_ago}", now - timedelta(days=days_ago), seconds=900)

        with patch.object(baseline, "refresh", wraps=baseline.refresh) as refresh:
            added = self.c.bring_in(self.user, today=today)

        self.assertEqual(added, 3)
        refresh.assert_called_once_with(self.db, self.user, today=today)

    def test_disconnect_forgets_the_history_plan(self):
        CorosTests.connect(self)
        self.c.disconnect(self.user)
        self.assertEqual((self.c.since(self.user), self.c.get(f"history_until_{self.user}")), ("", ""))


class FitReaderTests(unittest.TestCase):
    def test_reads_records_session_and_local_time(self):
        start = datetime(2026, 11, 28, 15, 10, tzinfo=timezone.utc)
        run = fit.read(fit_file(start, seconds=600))
        self.assertEqual(run["start"], start)
        self.assertEqual(run["local_offset"], -7 * 3600)
        self.assertEqual((run["sport"], run["avg_hr"], run["max_hr"], run["moving_s"]), (1, 140, 165, 600))
        self.assertEqual(len(run["records"]), 600)
        self.assertAlmostEqual(run["records"][0]["lat"], 33.35, places=4)
        self.assertAlmostEqual(run["distance_m"], 1800, delta=1)
        s = fit.streams(run)
        self.assertEqual(s["time"]["data"][:3], [0, 1, 2])
        self.assertEqual(len(s["latlng"]["data"]), 600)

    def test_strides_come_from_distance_not_the_smoothed_speed(self):
        # 10-second strides the watch's speed field smooths away still show in the distance it records.
        from apps.trainer import speed
        run = fit.read(fit_file(datetime(2026, 11, 28, 15, 10, tzinfo=timezone.utc), seconds=900, rep_every=150,
                                burst=10, flat_speed=True))
        series = speed.unpack(speed.pack(fit.streams(run)))
        self.assertAlmostEqual(max(v for v in series["v"] if v), 6.0, delta=0.3)
        self.assertGreaterEqual(speed.summarize(series)["strides"], 4)

    def test_watch_laps_are_the_reps(self):
        # He timed 200s on his watch in 33-34 s: those laps are the reps, not the stretch found from speed.
        from apps.trainer import speed
        laps = [(0, 120, 360)]                                  # warm-up, then each rep (from second 120) and jog
        for k in range(1, 6):
            laps += [(120 * k, 33.6, 200), (120 * k + 34, 86, 258)]
        run = fit.read(fit_file(datetime(2026, 11, 28, 15, 10, tzinfo=timezone.utc), seconds=700, rep_every=120,
                                burst=36, laps=laps))
        self.assertEqual(len(run["laps"]), 11)
        efforts = speed.find_efforts(*[speed.unpack(speed.pack(fit.streams(run)))[k] for k in ("t", "v", "d")],
                                     easy=3.0, laps=fit.streams(run)["laps"])[0]
        reps = [e for e in efforts if e.get("lap")]
        self.assertEqual([(e["seconds"], e["metres"], e["kind"]) for e in reps], [(34, 200, "200")] * 5)
        self.assertEqual(len(efforts), 5)                      # the speed-found stretches inside them are dropped

    def test_not_a_fit_file(self):
        with self.assertRaises(fit.FitError):
            fit.read(b"hello, this is not a fit file")


class CorosTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        # Like Curtis: his past came from Strava, so COROS brings in new activities only
        self.db.add_trainer_imported_workout(external_id="2019", activity_type="Run", workout_category="run",
                                             title="Long ago", started_at="2019-01-01", user_id=self.user)
        self.fake, self.blobs = FakeCoros(), MemoryBlobs()
        self.c = coros.Coros(self.db, self.blobs, call=self.fake, mcp_url=MCP)

    def connect(self):
        address = self.c.start(self.user, "https://askdieter.ai/apps/trainer/coros/callback")
        query = parse_qs(urlsplit(address).query)
        self.assertTrue(address.startswith(AS + "/oauth2/authorize?"))
        self.assertEqual((query["code_challenge_method"], query["scope"]), (["S256"], [coros.SCOPES]))
        self.fake.codes["code-1"] = query["code_challenge"][0]
        self.c.finish(self.user, query["state"][0], "code-1")
        self.assertEqual(self.fake.registered[0]["token_endpoint_auth_method"], "none")

    def add(self, label, start, sport_type=100, **kw):
        local = start + timedelta(hours=-7)
        self.fake.activities.append({"labelId": label, "sportType": sport_type, "date": int(local.strftime("%Y%m%d"))})
        self.fake.files[label] = fit_file(start, **kw)

    def test_studio_107_new_watch_runs_come_from_coros_into_the_log(self):
        self.connect()
        since = datetime.fromisoformat(self.c.since(self.user)).replace(tzinfo=timezone.utc)
        self.add("OLD", since - timedelta(hours=3))                       # history now keeps COROS's own fact too
        self.add("NEW", since + timedelta(minutes=5), rep_every=120)      # after: comes from COROS
        tomorrow = (since + timedelta(days=1)).date()
        self.assertEqual(self.c.bring_in(self.user, today=tomorrow), 2)
        rows = self.db.connect().execute("SELECT * FROM trainer_imported_workouts WHERE source = 'coros'").fetchall()
        self.assertEqual([(r["external_id"], r["activity_type"], r["workout_category"]) for r in rows],
                         [("NEW", "Run", "run"), ("OLD", "Run", "run")])
        self.assertTrue(all(row["started_at_local"] for row in rows))
        kept = self.db.connect().execute("SELECT * FROM tr_run_speed WHERE external_id = 'NEW'").fetchone()
        self.assertTrue(kept["series"])
        self.assertGreater(len(json.loads(kept["efforts_json"])), 3)       # the 6 m/s bursts were found
        self.assertIn(f"coros/{self.user}/NEW.fit", self.blobs.files)
        self.assertEqual(self.c.bring_in(self.user, today=tomorrow), 0)    # each is read once
        self.assertEqual(self.c.status(self.user)["added"], 2)

    def test_studio_120_strava_is_stored_when_coros_has_nothing_yet(self):
        """Studio #120: a Strava create with no COROS row in the log is stored, never skipped. Since Studio #184 a
        watch recording is stored held for COROS, and goes into the log if COROS's copy never comes."""
        self.connect()
        sync = strava.Sync(self.db)
        sync._conn()
        detail = {"id": 21280212724, "name": "Afternoon Ride", "sport_type": "Ride", "type": "Ride",
                  "start_date_local": "2026-12-08T15:59:52", "distance": 8302, "device_name": "COROS PACE 3"}
        sync.call = lambda url, **kw: detail
        sync._token = lambda user: "t"
        sync._user_for_athlete = lambda athlete: self.user
        result = sync.handle({"object_type": "activity", "aspect_type": "create", "object_id": "21280212724",
                              "owner_id": "1", "updates_json": "{}"})
        self.assertEqual(result, "held for COROS")
        row = self.db.connect().execute("SELECT * FROM trainer_imported_workouts WHERE external_id = "
                                        "'21280212724'").fetchone()
        self.assertEqual((row["source"], row["strava_deleted_at"]), ("strava", strava.HELD))
        sync.speed_analyzer = lambda *args: None
        self.assertEqual(sync.release_held(self.user, now=datetime.utcnow() + timedelta(hours=strava.HOLD_HOURS, minutes=1)), 1)
        row = self.db.connect().execute("SELECT * FROM trainer_imported_workouts WHERE external_id = "
                                        "'21280212724'").fetchone()
        self.assertEqual(row["strava_deleted_at"], "")

    def test_events_skipped_by_the_old_rule_are_put_back(self):
        sync = strava.Sync(self.db)
        conn = sync._conn()
        conn.execute("INSERT INTO tr_strava_events (object_type, object_id, aspect_type, owner_id, status, error) "
                     "VALUES ('activity', '21280212724', 'create', '1', 'done', 'skipped: COROS brings it in')")
        self.db._commit()
        self.assertEqual(sync.requeue_skipped(), 1)
        self.assertEqual(conn.execute("SELECT status FROM tr_strava_events").fetchone()[0], "pending")
        self.assertEqual(sync.requeue_skipped(), 0)

    def test_zwift_rides_still_come_from_strava(self):
        self.assertTrue(strava.from_coros({"device_name": "COROS PACE 3"}))
        self.assertTrue(strava.from_coros({"description": "81 Training Load\n-- from COROS"}))
        self.assertFalse(strava.from_coros({"device_name": "Zwift", "description": "Watopia"}))

    def test_coros_copy_replaces_strava_copy(self):
        # A ride that reached Dieter from Strava first: COROS's copy takes over, keeping his title and his shoes.
        self.connect()
        since = datetime.fromisoformat(self.c.since(self.user)).replace(tzinfo=timezone.utc)
        start = since + timedelta(hours=1)
        local = (start - timedelta(hours=7)).replace(tzinfo=None)
        self.db.add_trainer_imported_workout(external_id="555", activity_type="Run", workout_category="run",
                                             title="Track Tuesday", started_at=local.date().isoformat(), user_id=self.user)
        sync = strava.Sync(self.db)
        conn = sync._conn()
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local = ? WHERE external_id = '555'",
                     ((local + timedelta(seconds=40)).isoformat(),))
        old_id = conn.execute("SELECT id FROM trainer_imported_workouts WHERE external_id = '555'").fetchone()[0]
        shoe = self.db.connect().execute("INSERT INTO trainer_shoes (user_id, name) VALUES (?, 'Pegasus')",
                                         (self.user,)).lastrowid
        self.db.connect().execute("INSERT INTO trainer_workout_shoes (user_id, imported_workout_id, shoe_id) "
                                  "VALUES (?, ?, ?)", (self.user, old_id, shoe))
        speed.ensure(self.db)
        self.db.connect().execute("INSERT INTO tr_run_speed (user_id, external_id, day, version) VALUES (?, '555', ?, 1)",
                                  (self.user, local.date().isoformat()))
        self.db._commit()
        self.add("ZW", start, seconds=1200, rep_every=200)
        self.assertEqual(self.c.bring_in(self.user, today=(since + timedelta(days=1)).date()), 1)
        rows = {r["external_id"]: r for r in conn.execute("SELECT * FROM trainer_imported_workouts").fetchall()}
        self.assertEqual(rows["ZW"]["title"], "Track Tuesday")
        self.assertEqual(rows["ZW"]["strava_external_id"], "555")
        self.assertEqual(rows["555"]["strava_deleted_at"], coros.REPLACED)
        moved = conn.execute("SELECT imported_workout_id FROM trainer_workout_shoes").fetchone()[0]
        self.assertEqual(moved, rows["ZW"]["id"])
        kept = [r[0] for r in conn.execute("SELECT external_id FROM tr_run_speed").fetchall()]
        self.assertEqual(kept, ["ZW"])
        # a later update to the Strava copy doesn't bring it back
        sync._store(self.user, {"id": 555, "name": "Track Tuesday", "sport_type": "Run",
                                "start_date_local": local.isoformat()})
        self.assertEqual(conn.execute("SELECT strava_deleted_at FROM trainer_imported_workouts WHERE external_id = "
                                      "'555'").fetchone()[0], coros.REPLACED)

    def test_matching_requires_the_same_sport_and_later_strava_updates_labels(self):
        self.connect()
        since = datetime.fromisoformat(self.c.since(self.user)).replace(tzinfo=timezone.utc)
        start = since + timedelta(hours=1)
        local = (start - timedelta(hours=7)).replace(tzinfo=None)
        self.db.add_trainer_imported_workout(external_id="RIDE", activity_type="Ride", title="Ride",
                                             started_at=local.date().isoformat(), user_id=self.user)
        conn = strava.Sync(self.db)._conn()
        conn.execute("UPDATE trainer_imported_workouts SET started_at_local = ? WHERE external_id = 'RIDE'",
                     (local.isoformat(),))
        self.add("RUN", start, seconds=600)
        self.c.bring_in(self.user, today=(since + timedelta(days=1)).date())
        rows = conn.execute("SELECT * FROM trainer_imported_workouts WHERE external_id IN ('RIDE', 'RUN')").fetchall()
        self.assertEqual(len(rows), 2)
        sync = strava.Sync(self.db)
        sync._store(self.user, {"id": 42, "name": "Intervals", "description": "6 x 400",
                                "sport_type": "Run", "start_date_local": local.isoformat(),
                                "perceived_exertion": 7, "gear": {"id": "g1", "name": "Fast shoes"}})
        run = conn.execute("SELECT * FROM trainer_imported_workouts WHERE external_id = 'RUN'").fetchone()
        self.assertEqual((run["title"], run["strava_external_id"], run["perceived_exertion"]),
                         ("Intervals", "42", 7))
        self.assertEqual(capstone_labels.classify({"title": run["title"], "workout_category": run["workout_category"],
                                                   "raw_json": run["strava_raw_json"]})["reps"], 6)
        self.assertFalse(conn.execute("SELECT 1 FROM trainer_imported_workouts WHERE source='strava' AND "
                                      "external_id='42'").fetchone())

    def test_saved_fit_with_bad_list_date_is_repaired(self):
        self.connect()
        since = datetime.fromisoformat(self.c.since(self.user)).replace(tzinfo=timezone.utc)
        start = since + timedelta(minutes=10)
        data = fit_file(start, seconds=600)
        key = f"coros/{self.user}/SAVED.fit"
        self.blobs.put(key, data)
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities (user_id,label_id,sport_type,day,fit_key,fit_bytes,fit_at) "
            "VALUES (?, 'SAVED', 100, '2031-30-47', ?, ?, '2026-12-08T12:00:00')",
            (self.user, key, len(data)))
        self.db._commit()
        self.assertEqual(self.c.bring_in(self.user, today=(since + timedelta(days=1)).date()), 1)
        staged = self.c._conn().execute("SELECT * FROM tr_coros_activities WHERE label_id='SAVED'").fetchone()
        self.assertEqual(staged["day"], (start - timedelta(hours=7)).date().isoformat())
        self.assertEqual(staged["seconds"], 600)

    def test_latest_run_compared_with_strava(self):
        self.connect()
        start = datetime(2026, 11, 28, 15, 10, tzinfo=timezone.utc)
        self.add("TODAY", start, seconds=1200, rep_every=200)
        local = (start - timedelta(hours=7)).replace(tzinfo=None)
        self.db.add_trainer_imported_workout(external_id="999", activity_type="Run", workout_category="run",
                                             title="Morning Run", started_at=local.date().isoformat(),
                                             distance_meters=4400, moving_time_seconds=1200, average_heartrate=139,
                                             max_heartrate=166, user_id=self.user)
        strava.Sync(self.db)._conn().execute("UPDATE trainer_imported_workouts SET started_at_local = ? WHERE "
                                             "external_id = '999'", (local.isoformat(),))
        result = self.c.test_latest(self.user, today=date(2026, 11, 28))
        self.assertEqual(result["strava_id"], "999")
        rows = {label: (c, s) for label, c, s in result["rows"]}
        self.assertEqual(rows["Distance"][1], "2.73 mi")
        self.assertIn("140 avg", rows["Heart rate"][0])
        self.assertNotEqual(rows["What was fast"][0], "nothing")
        self.assertEqual(self.c.last_test(self.user)["label_id"], "TODAY")
        self.assertEqual(self.c.added(self.user), 0)                       # a test doesn't add it to the log

    def test_an_expired_sign_in_is_refreshed(self):
        self.connect()
        self.fake.expired = True
        self.c.list_window(self.user, date(2026, 11, 1), date(2026, 11, 28))
        self.assertEqual(self.c.connected(self.user)["access_token"], "a2")

    def test_a_stale_state_is_refused(self):
        self.c.start(self.user, "https://askdieter.ai/cb")
        with self.assertRaises(coros.CorosError):
            self.c.finish(self.user, "not-the-state", "code")

    def test_text_answers_are_read_too(self):
        text = ("1. Morning Run - 2026-11-28 08:10, 7.0 mi (labelId: 474723165319233737, sportType: 100)\n"
                "2. Strength - 2026-11-27 (labelId: 474723165319233001, sportType: 402)")
        found = coros.records(text)
        self.assertEqual([(r["label_id"], r["sport_type"], r["start"]) for r in found],
                         [("474723165319233737", 100, "20261128"), ("474723165319233001", 402, "20261127")])

    def test_label_digits_are_not_a_date(self):
        found = coros.records("LabelId: 482031304766947429 | SportType: 100")
        self.assertEqual(found[0]["start"], None)

    def test_reading_coros_answers(self):
        self.assertEqual(coros.sse_messages('event: message\ndata: {"id": 2}\n\n'), [{"id": 2}])
        self.assertEqual(coros._start_text(20261126), ("2026-11-26", ""))


if __name__ == "__main__":
    unittest.main()
