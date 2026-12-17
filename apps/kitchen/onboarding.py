"""Versioned privacy and beta-terms consent for invited Kitchen testers."""

from datetime import datetime, timezone


PRIVACY_VERSION = "2026-12-16"
TERMS_VERSION = "2026-12-16-beta-v1"

SCHEMA = """CREATE TABLE IF NOT EXISTS kitchen_tester_consent (
    user_id INTEGER PRIMARY KEY,
    invited_at TEXT NOT NULL,
    privacy_version TEXT NOT NULL DEFAULT '',
    privacy_accepted_at TEXT,
    terms_version TEXT NOT NULL DEFAULT '',
    terms_accepted_at TEXT
)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Consent:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(SCHEMA)
        return conn

    def get(self, user_id):
        row = self._conn().execute(
            "SELECT * FROM kitchen_tester_consent WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def ensure_invited(self, user_id):
        self._conn().execute(
            "INSERT OR IGNORE INTO kitchen_tester_consent (user_id, invited_at) VALUES (?, ?)",
            (user_id, _now()),
        )
        self.db._commit()
        return self.get(user_id)

    def accepted_current(self, user_id):
        record = self.get(user_id)
        return bool(
            record
            and record["privacy_version"] == PRIVACY_VERSION
            and record["privacy_accepted_at"]
            and record["terms_version"] == TERMS_VERSION
            and record["terms_accepted_at"]
        )

    def accept(self, user_id, privacy_accepted, terms_accepted):
        if not privacy_accepted or not terms_accepted:
            raise ValueError("Accept both the privacy notice and beta terms to continue.")
        self.ensure_invited(user_id)
        accepted_at = _now()
        self._conn().execute(
            "UPDATE kitchen_tester_consent SET privacy_version=?, privacy_accepted_at=?, "
            "terms_version=?, terms_accepted_at=? WHERE user_id=?",
            (PRIVACY_VERSION, accepted_at, TERMS_VERSION, accepted_at, user_id),
        )
        self.db._commit()
        return self.get(user_id)
