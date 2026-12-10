"""Durable consent and progress for invited Trainer athletes.

Provider credentials remain in their provider stores.  This record is the
provider-independent audit trail used by every current and future adapter.
"""

from datetime import datetime, timezone


PRIVACY_VERSION = "2026-11-28"
TERMS_VERSION = "2026-12-10-pilot-v1"
PROVIDERS = ("coros", "strava")

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_athlete_onboarding (
    user_id INTEGER PRIMARY KEY,
    invite_id INTEGER,
    invited_at TEXT NOT NULL,
    privacy_version TEXT NOT NULL DEFAULT '',
    privacy_accepted_at TEXT,
    terms_version TEXT NOT NULL DEFAULT '',
    terms_accepted_at TEXT,
    selected_provider TEXT NOT NULL DEFAULT '',
    provider_account_id TEXT NOT NULL DEFAULT '',
    connection_state TEXT NOT NULL DEFAULT 'invited',
    completed_at TEXT,
    revoked_at TEXT
)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Onboarding:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(SCHEMA)
        return conn

    def get(self, user_id):
        row = self._conn().execute(
            "SELECT * FROM tr_athlete_onboarding WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def invited(self, user_id, invite_id):
        """Record where an athlete came from without treating joining as consent."""
        self._conn().execute(
            "INSERT OR IGNORE INTO tr_athlete_onboarding "
            "(user_id, invite_id, invited_at) VALUES (?, ?, ?)",
            (user_id, invite_id, _now()),
        )
        self.db._commit()

    def accept(self, user_id, provider, privacy_accepted, terms_accepted):
        if provider not in PROVIDERS:
            raise ValueError("Choose COROS or Strava.")
        if not privacy_accepted or not terms_accepted:
            raise ValueError("Accept both the privacy notice and pilot terms to continue.")
        if not self.get(user_id):
            raise ValueError("This account does not have an athlete invitation.")
        accepted_at = _now()
        self._conn().execute(
            "UPDATE tr_athlete_onboarding SET privacy_version = ?, privacy_accepted_at = ?, "
            "terms_version = ?, terms_accepted_at = ?, selected_provider = ?, "
            "connection_state = 'consented', revoked_at = NULL WHERE user_id = ?",
            (PRIVACY_VERSION, accepted_at, TERMS_VERSION, accepted_at, provider, user_id),
        )
        self.db._commit()
        return self.get(user_id)

    def consented(self, user_id, provider=None):
        """Legacy users have no pilot record; invited athletes must affirm consent."""
        record = self.get(user_id)
        if not record:
            return True
        accepted = bool(record["privacy_accepted_at"] and record["terms_accepted_at"])
        return accepted and (provider is None or record["selected_provider"] == provider)

