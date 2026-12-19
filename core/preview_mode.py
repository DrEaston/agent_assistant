"""Fail-closed configuration checks for public synthetic previews."""

import os
from pathlib import PurePosixPath


PRODUCTION_BUCKET = "recipes-442702-dieter-data"
FORBIDDEN_INTEGRATION_VARS = (
    "CODEX_WORKER_TOKEN",
    "STRAVA_CLIENT_SECRET",
    "SPOTIFY_CLIENT_SECRET",
)


def validate_preview_environment(environ=None):
    """Reject a preview that could read production data or integration credentials."""
    env = os.environ if environ is None else environ
    if not env.get("PREVIEW_LABEL", "").strip():
        return False
    if env.get("PREVIEW_MODE", "").strip().lower() != "synthetic":
        raise RuntimeError("Public previews require PREVIEW_MODE=synthetic")

    bucket = (env.get("GCS_BUCKET") or env.get("DIETER_GCS_BUCKET") or "").strip()
    if bucket:
        raise RuntimeError("Synthetic previews cannot use Cloud Storage")
    if any(env.get(name, "").strip() for name in FORBIDDEN_INTEGRATION_VARS):
        raise RuntimeError("Synthetic previews cannot receive production integration credentials")

    db_path = PurePosixPath(env.get("DB_PATH", ""))
    uploads_path = PurePosixPath(env.get("UPLOADS_DIR", ""))
    if not db_path.is_absolute() or not uploads_path.is_absolute():
        raise RuntimeError("Synthetic previews require explicit absolute data paths")
    if db_path.name != "projects.db" or "preview" not in db_path.parts:
        raise RuntimeError("Synthetic preview database must use an isolated preview path")
    if "preview" not in uploads_path.parts:
        raise RuntimeError("Synthetic preview uploads must use an isolated preview path")
    return True
