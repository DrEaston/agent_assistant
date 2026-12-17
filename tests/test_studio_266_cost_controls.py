"""Regression coverage for Studio #266's recurring cloud-cost controls."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cloud_persistence import CloudStoragePersistence


class Studio266CostControlTests(unittest.TestCase):
    def test_studio_266_one_hundred_rapid_commits_upload_once(self):
        with tempfile.TemporaryDirectory() as directory:
            persistence = CloudStoragePersistence(
                "test-bucket", Path(directory) / "test.db", Path(directory) / "uploads"
            )
            with mock.patch("cloud_persistence.time.monotonic", return_value=1000.0), \
                    mock.patch.object(persistence, "backup_database", return_value=True) as backup, \
                    mock.patch("cloud_persistence.threading.Timer") as timer:
                for _ in range(100):
                    persistence.schedule_backup()

            backup.assert_called_once_with()
            timer.assert_called_once_with(600.0, persistence._run_scheduled_backup)

    def test_studio_266_shutdown_flushes_pending_change(self):
        persistence = CloudStoragePersistence("test-bucket", "test.db", "uploads")
        persistence._pending_since = 1.0
        with mock.patch.object(persistence, "backup_database", return_value=True) as backup:
            self.assertTrue(persistence.flush())
        backup.assert_called_once_with()

    def test_studio_266_preview_requires_label_and_still_cleans_up(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "preview.yml").read_text()
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'preview')", workflow)
        self.assertIn("github.event.action == 'closed'", workflow)
        self.assertIn('--remove-tags "pr-${{ github.event.pull_request.number }}"', workflow)


if __name__ == "__main__":
    unittest.main()
