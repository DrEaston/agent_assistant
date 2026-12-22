import tempfile
import threading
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

    def test_concurrent_shared_connection_commits_are_serialized(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(str(Path(folder) / "test.db"))
            conn = db.connect()
            conn.execute("CREATE TABLE writes(value INTEGER)")
            errors = []

            def commit_repeatedly():
                try:
                    for _ in range(100):
                        db._commit()
                except (SystemError, Exception) as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=commit_repeatedly) for _ in range(8)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
            self.assertEqual([], errors)
            conn.close()


if __name__ == "__main__":
    unittest.main()
