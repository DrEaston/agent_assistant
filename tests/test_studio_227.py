"""Studio #227: retry a merged report completion after a transient deployment race."""

import tempfile
import unittest
from pathlib import Path

from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio227Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-227.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.states = {}
        self.builds = Builds(
            self.db,
            ChatStore(self.db),
            dispatch=lambda *_: None,
            pr_state=lambda work: self.states.get(work["pull_request"], "open"),
        )

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_227_merged_completion_retries_after_deployment_race(self):
        chat_id = self.builds.chats.create("Studio 227")['id']
        build = self.builds.start(chat_id, "work", report_id=227)
        self.builds.update(build["id"], reply="Merged.", pull_request=527)
        self.states[527] = "merged"

        calls = []

        def complete(row):
            calls.append(row["id"])
            if len(calls) == 1:
                raise ValueError("deployed disposition is not available yet")
            return False

        self.assertEqual(self.builds.chain_sweep(1, complete), 0)
        self.assertEqual(self.builds._row(build["id"])["chain_done"], 0)
        self.assertEqual(self.builds.chain_sweep(1, complete), 0)
        self.assertEqual(self.builds._row(build["id"])["chain_done"], 1)
        self.assertEqual(calls, [build["id"], build["id"]])


if __name__ == "__main__":
    unittest.main()
