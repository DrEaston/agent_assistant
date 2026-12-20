"""Performance guardrails for Trainer overview loading (avoiding full series scans and redundant stimulus work)."""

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
