import json
import os
import tempfile
import unittest

from apps.trainer.zepp import ZeppImporter, unpack_uploads
from database import Database


SPORT = b"""type,startTime,sportTime(s),distance(m)
1,2025-06-13 14:21:00+0000,180,5000
"""
HEART = b"""date,time,heartRate
2025-06-13,07:21,120
2025-06-13,07:22,150
2025-06-13,07:23:00,180
"""


class Studio186ZeppImportTests(unittest.TestCase):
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

    def test_studio_186_real_export_names_are_recognized_without_table_confusion(self):
        tables = unpack_uploads([
            ("SPORT/SPORT_1796930694401.csv", SPORT),
            ("HEARTRATE_AUTO/HEARTRATE_AUTO_1796930693389.csv", HEART),
            ("HEARTRATE/HEARTRATE_1796930693000.csv", b"date,time,heartRate\n"),
        ])
        self.assertEqual({"SPORT", "HEARTRATE_AUTO", "HEARTRATE"}, set(tables))

    def test_studio_186_minute_heart_rate_uses_arizona_time_and_repairs_existing_run(self):
        first = self.importer.import_files(1, [("SPORT_1796930694401.csv", SPORT)])
        second = self.importer.import_files(1, [
            ("SPORT_1796930694401.csv", SPORT),
            ("HEARTRATE_AUTO_1796930693389.csv", HEART),
        ])
        self.assertEqual((1, 0), (first["accepted"], first["skipped"]))
        self.assertEqual((1, 0), (second["accepted"], second["skipped"]))
        rows = self.db.connect().execute(
            "SELECT average_heartrate, max_heartrate FROM trainer_imported_workouts WHERE source='zepp'"
        ).fetchall()
        self.assertEqual(1, len(rows))
        self.assertEqual((150, 180), (rows[0]["average_heartrate"], rows[0]["max_heartrate"]))
        activity = self.db.connect().execute(
            "SELECT provenance_json FROM tr_source_activities WHERE source='zepp'"
        ).fetchone()
        self.assertTrue(json.loads(activity["provenance_json"])["heart_rate"])


if __name__ == "__main__":
    unittest.main()
