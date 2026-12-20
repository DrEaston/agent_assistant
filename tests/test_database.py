import tempfile
import unittest
from pathlib import Path

from database import Database


class DatabaseConnectionTests(unittest.TestCase):
    def test_connection_uses_memory_for_temporary_work_and_16mb_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(str(Path(folder) / "test.db"))
            connection = db.connect()
            self.assertEqual(connection.execute("PRAGMA temp_store").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA cache_size").fetchone()[0], -16000)
            connection.close()


if __name__ == "__main__":
    unittest.main()
