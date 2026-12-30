"""Concurrent first access after a deploy (Studio #460)."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from core.chat.builds import Builds, SCHEMA
from core.chat.store import ChatStore
from database import Database


class BuildSchemaTests(unittest.TestCase):
    def test_separate_requests_upgrade_the_same_database_once(self):
        db = Database(":memory:")
        conn = db.connect()
        self.addCleanup(conn.close)
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO dieter_chat_builds (chat_id, user_id, request) VALUES (1, 1, 'existing')")
        conn.commit()
        db.after_commit = Mock()
        start = threading.Barrier(6, timeout=10)

        def read_build():
            builds = Builds(db, ChatStore(db))
            start.wait()
            return builds._row(1)

        with ThreadPoolExecutor(max_workers=start.parties) as pool:
            reads = [pool.submit(read_build) for _ in range(start.parties)]
            for read in reads:
                row = read.result()
                self.assertEqual(row["request"], "existing")
                self.assertIsNone(row["private_step_id"])
                self.assertEqual(row["rank"], 1)
                self.assertEqual(row["model"], "claude")
                self.assertEqual(row["claimed_by_worker"], "")
        db.after_commit.assert_called_once_with()
