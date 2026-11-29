"""Every change reaches Cloud Storage (api.py _save_changes), even saves that commit the connection directly and
skip db._commit's backup hook. Nov 29, 2026: the Ask Dieter log was empty after a deploy for that reason."""

import unittest
import warnings
from unittest import mock


class BackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def test_a_direct_commit_is_backed_up(self):
        from core import conversations

        api = self.api
        api._changes_saved["total"] = api.db.connect().total_changes
        with mock.patch.object(api.cloud_persistence, "schedule_backup") as backup, \
                mock.patch.object(api.cloud_persistence, "save_pending"):
            api._save_changes()
            backup.assert_not_called()   # nothing changed
            conversations.add(api.db, user_id=None, said="hi", reply="hello", answered_by="claude",
                              page_url="/", page_title="Dieter")   # commits the connection directly
            api._save_changes()
            backup.assert_called_once_with(delay=0)
            api._save_changes()
            backup.assert_called_once()   # and only once for that change


if __name__ == "__main__":
    unittest.main()
