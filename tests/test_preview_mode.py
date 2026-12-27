"""Public previews use invented local data and fail closed around production resources."""

import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloud_persistence import CloudStoragePersistence
from core.preview_mode import validate_preview_environment
from database import Database


class SyntheticPreviewConfigurationTests(unittest.TestCase):
    def valid_env(self):
        return {
            "PREVIEW_LABEL": "pull request #12",
            "PREVIEW_MODE": "synthetic",
            "DB_PATH": "/tmp/preview/pr-12/projects.db",
            "UPLOADS_DIR": "/tmp/preview/pr-12/uploads",
        }

    def test_accepts_explicit_isolated_synthetic_paths(self):
        self.assertTrue(validate_preview_environment(self.valid_env()))

    def test_rejects_missing_synthetic_mode(self):
        env = self.valid_env()
        env.pop("PREVIEW_MODE")
        with self.assertRaisesRegex(RuntimeError, "PREVIEW_MODE=synthetic"):
            validate_preview_environment(env)

    def test_rejects_any_cloud_bucket_including_production(self):
        for bucket in ("preview-bucket", "recipes-442702-dieter-data"):
            with self.subTest(bucket=bucket):
                env = self.valid_env() | {"GCS_BUCKET": bucket}
                with self.assertRaisesRegex(RuntimeError, "cannot use Cloud Storage"):
                    validate_preview_environment(env)

    def test_rejects_production_integration_credentials(self):
        for name in ("CODEX_WORKER_TOKEN", "STRAVA_CLIENT_SECRET", "SPOTIFY_CLIENT_SECRET"):
            with self.subTest(name=name):
                env = self.valid_env() | {name: "present"}
                with self.assertRaisesRegex(RuntimeError, "integration credentials"):
                    validate_preview_environment(env)

    def test_rejects_non_preview_data_paths(self):
        env = self.valid_env() | {"DB_PATH": "/tmp/projects.db"}
        with self.assertRaisesRegex(RuntimeError, "isolated preview path"):
            validate_preview_environment(env)

    def test_non_preview_runtime_is_unchanged(self):
        self.assertFalse(validate_preview_environment({}))

    def test_synthetic_seed_is_deterministic_and_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "preview.db"))
            db.init()
            db.populate_sample_data(week_start="2026-01-05")
            projects = db.connect().execute("SELECT name FROM projects ORDER BY id").fetchall()
            weeks = db.connect().execute("SELECT DISTINCT week_start FROM weekly_goals").fetchall()
            db.conn.close()
        self.assertEqual([row["name"] for row in projects], [
            "EEG headband", "Recipe display app", "Calcium imaging analysis",
        ])
        self.assertEqual([row["week_start"] for row in weeks], ["2026-01-05"])

    def test_workflow_clears_secrets_and_names_preview_identity(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "preview.yml").read_text()
        self.assertIn(
            "DEPLOYER: github-preview-deployer@recipes-442702.iam.gserviceaccount.com",
            workflow,
        )
        self.assertIn("--service-account \"$PREVIEW_RUNTIME\"", workflow)
        self.assertIn("--clear-secrets", workflow)
        self.assertIn("PREVIEW_MODE=synthetic", workflow)
        self.assertIn("PUBLIC_SITE_PREVIEW=1", workflow)
        self.assertNotIn("copy of your data", workflow)


class ReadOnlyPersistenceTests(unittest.TestCase):
    def test_read_only_never_touches_the_bucket_when_saving(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "projects.db"
            db.write_bytes(b"x")
            (Path(tmp) / "uploads").mkdir()
            (Path(tmp) / "uploads" / "a.jpg").write_bytes(b"x")
            store = CloudStoragePersistence("live-bucket", db, Path(tmp) / "uploads", read_only=True)
            with patch.object(store, "_get_bucket", side_effect=AssertionError("wrote to the bucket")):
                self.assertFalse(store.backup_database())
                self.assertFalse(store.schedule_backup())
                self.assertFalse(store.sync_upload_file(Path(tmp) / "uploads" / "a.jpg"))
                self.assertEqual(store.sync_uploads(), 0)
                self.assertFalse(store.seed_if_empty())

    def test_read_only_comes_from_the_environment(self):
        with patch.dict(os.environ, {"GCS_BUCKET": "b", "GCS_READ_ONLY": "1"}):
            self.assertTrue(CloudStoragePersistence.from_env("x.db", "up").read_only)
        with patch.dict(os.environ, {"GCS_BUCKET": "b", "GCS_READ_ONLY": ""}):
            self.assertFalse(CloudStoragePersistence.from_env("x.db", "up").read_only)


class PreviewBannerTests(unittest.TestCase):
    def render(self):
        from core import ui
        importlib.reload(ui)
        env = ui.templates()
        return env.from_string('{% extends "layout.html" %}{% block content %}hi{% endblock %}').render(app=None)

    def test_banner_only_on_previews(self):
        with patch.dict(os.environ, {"PREVIEW_LABEL": "PR #12"}):
            self.assertIn("Preview of PR #12", self.render())
        with patch.dict(os.environ, {"PREVIEW_LABEL": ""}):
            self.assertNotIn("Preview of", self.render())


if __name__ == "__main__":
    unittest.main()
