"""Studio #202: COROS's list can still correct a run's date until its FIT file has actually been read."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from apps.trainer import coros, fit
from database import Database


def listing(day):
    """What COROS's activity list sends for the one run, dated `day` (yyyymmdd)."""
    return {"content": [{"type": "text", "text": json.dumps({
        "records": [{"labelId": "RUN", "sportType": 100, "date": day}]})}]}


class Studio202CorosDateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-202.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.client = coros.Coros(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def listed(self, day):
        with mock.patch.object(self.client, "tool", return_value=listing(day)):
            self.client.list_window(self.user, date(2026, 11, 1), date(2026, 12, 12))
        return self.row()

    def row(self):
        return self.client._conn().execute(
            "SELECT * FROM tr_coros_activities WHERE user_id = ? AND label_id = 'RUN'", (self.user,)).fetchone()

    def test_studio_202_a_fit_file_that_cannot_be_read_leaves_the_date_correctable(self):
        self.assertEqual(self.listed(20261128)["day"], "2026-11-28")  # the list's first, wrong date
        with mock.patch.object(self.client, "_fit", return_value=b"not a fit file"), \
                mock.patch.object(coros.fit, "read", side_effect=fit.FitError("bad header")):
            with self.assertRaises(coros.CorosError):
                self.client._download(self.user, self.row())
        failed = self.row()
        self.assertNotEqual(failed["fit_at"], "")  # the download still counts toward the day's limit
        self.assertIn("bad header", failed["fit_error"])
        corrected = self.listed(20261211)
        self.assertEqual(corrected["day"], "2026-12-11")

    def test_studio_202_a_failed_download_leaves_the_date_correctable(self):
        self.listed(20261128)
        # bring_in's error path: the download itself failed, so there is no file and an error is kept
        self.client._conn().execute(
            "UPDATE tr_coros_activities SET fit_at = '2026-12-12T15:00:00', fit_error = 'COROS timed out' "
            "WHERE user_id = ? AND label_id = 'RUN'", (self.user,))
        self.db._commit()
        self.assertEqual(self.listed(20261211)["day"], "2026-12-11")

    def test_studio_202_a_read_fit_file_keeps_its_own_date(self):
        self.listed(20261128)
        self.client._conn().execute(
            "UPDATE tr_coros_activities SET day = '2026-12-11', started_at = '2026-12-11T07:00:00', "
            "fit_key = 'coros/run.fit', fit_at = '2026-12-11T15:00:00', fit_error = '' "
            "WHERE user_id = ? AND label_id = 'RUN'", (self.user,))
        self.db._commit()
        kept = self.listed(20261128)
        self.assertEqual((kept["day"], kept["started_at"]), ("2026-12-11", "2026-12-11T07:00:00"))


if __name__ == "__main__":
    unittest.main()
