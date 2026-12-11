import io
import os
import tempfile
import unittest
import zipfile

from database import Database
from apps.trainer.zepp import ZeppImporter, ZeppImportError, unpack_uploads


SPORT = b"""type,startTime,sportTime(s),maxPace(/meter),minPace(/meter),distance(m),avgPace(/meter),calories(kcal)
1,2025-06-13 14:21:04+0000,1800,,,5000,0.36,400
1,broken,1200,,,3000,0.4,250
9,2025-06-12 14:21:04+0000,3600,,,20000,0.18,500
"""
HEART = b"""date,time,heartRate
2025-06-13,14:21:00,120
2025-06-13,14:22:00,140
2025-06-13,14:23:00,160
broken,row,nope
"""


class Studio153ZeppImportTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = Database(self.path)
        self.db.init()
        self.importer = ZeppImporter(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def test_studio_153_zepp_import_is_repeatable_scoped_and_aggregates_heart_rate(self):
        files = [("SPORT.csv", SPORT), ("HEARTRATE_AUTO.csv", HEART)]
        first = self.importer.import_files(1, files)
        second = self.importer.import_files(1, files)
        self.importer.import_files(2, files)
        self.assertEqual((1, 2), (first["accepted"], first["skipped"]))
        self.assertEqual(first, second)
        rows = self.db.connect().execute(
            "SELECT * FROM trainer_imported_workouts WHERE source='zepp' ORDER BY user_id"
        ).fetchall()
        self.assertEqual(2, len(rows))
        self.assertEqual([1, 2], [row["user_id"] for row in rows])
        self.assertEqual(150, rows[0]["average_heartrate"])
        self.assertEqual(160, rows[0]["max_heartrate"])

    def test_studio_153_zepp_zip_is_layout_independent_and_rejects_unsafe_archives(self):
        safe = io.BytesIO()
        with zipfile.ZipFile(safe, "w") as archive:
            archive.writestr("export/deep/SPORT.csv", SPORT)
            archive.writestr("another/HEARTRATE_AUTO.csv", HEART)
            archive.writestr("SLEEP.csv", b"date,start\n")
        self.assertEqual({"SPORT", "HEARTRATE_AUTO", "SLEEP"},
                         set(unpack_uploads([("export.zip", safe.getvalue())])))
        unsafe = io.BytesIO()
        with zipfile.ZipFile(unsafe, "w") as archive:
            archive.writestr("../SPORT.csv", SPORT)
        with self.assertRaisesRegex(ZeppImportError, "unsafe"):
            unpack_uploads([("export.zip", unsafe.getvalue())])

    def test_studio_153_zepp_malformed_rows_are_counted_without_raw_contents(self):
        result = self.importer.import_files(1, [("SPORT.csv", SPORT)])
        self.assertEqual(1, result["skipped"])
        job = self.db.connect().execute("SELECT * FROM tr_activity_import_jobs").fetchone()
        self.assertEqual("complete", job["state"])
        self.assertEqual("1 malformed SPORT row", job["error_summary"])
        self.assertNotIn("broken", job["error_summary"])


if __name__ == "__main__":
    unittest.main()
