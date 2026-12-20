"""Performance guardrails for Trainer overview loading (avoiding full series scans and redundant stimulus work)."""

import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from apps.trainer import guidance_store, rides, speed, stimulus
from database import Database, reset_current_user_id, set_current_user_id


class TrainerSpeedPerfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "perf.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        speed.ensure(self.db)
        rides.ensure(self.db)
        guidance_store._STIMULUS_CACHE.clear()

    def tearDown(self):
        guidance_store._STIMULUS_CACHE.clear()
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_speed_rows_omits_series_blob_and_creates_day_index(self):
        conn = self.db.connect()
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(tr_run_speed)").fetchall()}
        self.assertIn("idx_tr_run_speed_user_day", indexes)

        today = date(2026, 12, 19)
        conn.execute(
            "INSERT INTO tr_run_speed (user_id, external_id, day, version, efforts_json, hist_json, bests_json, "
            "series, best5_mps, usual_mps) VALUES (1, 'r1', ?, 14, '[]', '{}', '{}', ?, 5.5, 3.5)",
            (today.isoformat(), "X" * 10000),
        )
        self.db._commit()

        executed = []
        orig_connect = self.db.connect

        class TracingConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, *args, **kw):
                executed.append(sql)
                return self._inner.execute(sql, *args, **kw)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        with mock.patch.object(self.db, "connect", side_effect=lambda: TracingConn(orig_connect())):
            rows = speed._rows(self.db, 1, today - timedelta(days=7), today)

        self.assertEqual(len(rows), 1)
        selects = [s for s in executed if "FROM tr_run_speed" in s]
        self.assertTrue(selects)
        for sql in selects:
            self.assertNotIn("s.*", sql)
            self.assertNotIn("series", sql.lower())

    def test_versioned_series_round_trip_and_compression(self):
        series = {"t": list(range(3600)), "v": [350 + i % 20 for i in range(3600)],
                  "d": [round(i * 3.5, 1) for i in range(3600)],
                  "hr": [140 + i % 8 for i in range(3600)],
                  "a": [3500 + i % 12 for i in range(3600)],
                  "ll": [[33.4 + (i % 100) / 100000, -111.9] for i in range(1200)]}
        raw = json.dumps(series, separators=(",", ":"))
        packed = speed._pack_series(series)

        self.assertTrue(packed.startswith("z1:"))
        self.assertEqual(speed._unpack_series(packed), series)
        self.assertLess(len(packed), len(raw) / 4)
        self.assertEqual(speed._unpack_series(raw), series)

    def test_series_migration_is_idempotent_and_vacuums(self):
        # Use a separate database because setUp has already marked its empty series migration complete.
        path = Path(self.tmp.name) / "migration.db"
        db = Database(str(path))
        db.init()
        conn = db.connect()
        speed.ensure(db)
        conn.execute("DELETE FROM app_migrations WHERE key LIKE 'trainer-run-series-z1%'")
        legacy = {"t": list(range(20000)), "v": [300 + i % 10 for i in range(20000)]}
        raw = json.dumps(legacy, separators=(",", ":"))
        for i in range(20):
            conn.execute("INSERT INTO tr_run_speed (user_id,external_id,day,series) VALUES (1,?,?,?)",
                         (f"legacy-{i}", "2026-12-20", raw))
        conn.commit()
        before = path.stat().st_size

        self.assertEqual(speed.migrate_series_storage(db, batch_size=7), 20)
        after = path.stat().st_size
        stored = conn.execute("SELECT series FROM tr_run_speed LIMIT 1").fetchone()[0]
        self.assertTrue(stored.startswith("z1:"))
        self.assertEqual(speed._unpack_series(stored), legacy)
        self.assertLess(after, before)
        self.assertEqual(speed.migrate_series_storage(db, batch_size=7), 0)
        self.assertEqual(path.stat().st_size, after)
        db.conn.close()

    def test_stimulus_skips_unpacking_old_rides_when_none_in_window(self):
        today = date(2026, 12, 19)
        old_day = (today - timedelta(days=60)).isoformat()
        self.db.connect().execute(
            "INSERT INTO tr_ride_series (user_id, external_id, day, series) VALUES (1, 'old-ride', ?, ?)",
            (old_day, "packed-blob"),
        )
        self.db._commit()

        with mock.patch.object(rides, "unpack", side_effect=AssertionError("should not unpack old rides")):
            out = stimulus.stored_history(self.db, 1, today=today, windows=(7,))
        self.assertEqual(out["sessions"], [])

    def test_guidance_stimulus_uses_7_day_window_and_caches_until_data_changes(self):
        today = date(2026, 12, 19)
        fake = {"history": {"windows": {7: {"run": {"sessions": 1}}}}}
        with mock.patch.object(stimulus, "stored_history", return_value=fake) as mock_hist:
            w1, _, _ = guidance_store._stimulus_evidence(self.db, 1, today)
            w2, _, _ = guidance_store._stimulus_evidence(self.db, 1, today)
            self.assertEqual(w1, w2)
            self.assertEqual(mock_hist.call_count, 1)
            self.assertEqual(mock_hist.call_args.kwargs["windows"], (7,))

            # Adding a new run invalidates the cache immediately.
            self.db.connect().execute(
                "INSERT INTO tr_run_speed (user_id, external_id, day, version) VALUES (1, 'new-run', ?, 14)",
                (today.isoformat(),),
            )
            self.db._commit()
            guidance_store._stimulus_evidence(self.db, 1, today)
            self.assertEqual(mock_hist.call_count, 2)


if __name__ == "__main__":
    unittest.main()
