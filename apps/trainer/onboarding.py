"""Durable consent and progress for invited Trainer athletes.

Provider credentials remain in their provider stores.  This record is the
provider-independent audit trail used by every current and future adapter.
"""

from datetime import datetime, timezone
import secrets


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
OAUTH_SCHEMA = """CREATE TABLE IF NOT EXISTS tr_athlete_oauth_states (
    nonce TEXT PRIMARY KEY, user_id INTEGER NOT NULL, provider TEXT NOT NULL,
    created_at TEXT NOT NULL, used_at TEXT
)"""
IDENTITY_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS tr_athlete_provider_identity
 ON tr_athlete_onboarding(selected_provider, provider_account_id)
 WHERE provider_account_id != ''"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Onboarding:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(SCHEMA)
        conn.execute(OAUTH_SCHEMA)
        conn.execute(IDENTITY_INDEX)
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

    def ensure_signup(self, user_id):
        """Ensure a self-signed-up Trainer athlete has an onboarding consent record."""
        self._conn().execute(
            "INSERT OR IGNORE INTO tr_athlete_onboarding "
            "(user_id, invite_id, invited_at) VALUES (?, NULL, ?)",
            (user_id, _now()),
        )
        self.db._commit()
        return self.get(user_id)

    def accept(self, user_id, provider, privacy_accepted, terms_accepted):
        if provider not in PROVIDERS:
            raise ValueError("Choose COROS or Strava.")
        if not privacy_accepted or not terms_accepted:
            raise ValueError("Accept both the privacy notice and pilot terms to continue.")
        if not self.get(user_id):
            conn = self._conn()
            has_memberships = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_memberships'"
            ).fetchone()
            is_trainer_member = bool(has_memberships and conn.execute(
                "SELECT 1 FROM app_memberships WHERE user_id=? AND app='trainer' AND status='active'",
                (user_id,),
            ).fetchone())
            if not is_trainer_member:
                raise ValueError("This account does not have an athlete invitation.")
            self.ensure_signup(user_id)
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

    def begin_oauth(self, user_id, provider):
        if provider not in PROVIDERS or not self.consented(user_id, provider):
            raise ValueError("Consent to this provider before connecting it.")
        nonce = secrets.token_urlsafe(24)
        self._conn().execute(
            "INSERT INTO tr_athlete_oauth_states (nonce,user_id,provider,created_at) VALUES (?,?,?,?)",
            (nonce, user_id, provider, _now()),
        )
        self.db._commit()
        return nonce

    def consume_oauth(self, user_id, provider, nonce):
        row = self._conn().execute(
            "SELECT * FROM tr_athlete_oauth_states WHERE nonce = ?", (nonce or "",)
        ).fetchone()
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"]) if row else None
        except ValueError:
            age = None
        if (not row or row["user_id"] != user_id or row["provider"] != provider or row["used_at"]
                or age is None or age.total_seconds() > 3600):
            return False
        changed = self._conn().execute(
            "UPDATE tr_athlete_oauth_states SET used_at = ? WHERE nonce = ? AND used_at IS NULL", (_now(), nonce)
        )
        self.db._commit()
        return changed.rowcount == 1

    def connected(self, user_id, provider, account_id):
        account_id = str(account_id or "").strip()
        if provider not in PROVIDERS or not account_id:
            raise ValueError("The provider did not identify the athlete account.")
        try:
            self._conn().execute(
                "UPDATE tr_athlete_onboarding SET selected_provider=?, provider_account_id=?, "
                "connection_state='connected', completed_at=?, revoked_at=NULL WHERE user_id=?",
                (provider, account_id, _now(), user_id),
            )
            self.db._commit()
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise ValueError("That provider account is already linked to another Dieter account.") from None
            raise
        return self.get(user_id)

    def revoked(self, user_id, provider):
        record = self.get(user_id)
        if record and record["selected_provider"] == provider:
            self._conn().execute(
                "UPDATE tr_athlete_onboarding SET connection_state='revoked', revoked_at=? WHERE user_id=?",
                (_now(), user_id),
            )
            self.db._commit()


def deactivate(db, user_id, coros_client=None, strava_client=None):
    """Stop all Trainer access paths while retaining the athlete's activity history."""
    from . import coach

    record = Onboarding(db).get(user_id)
    provider = (record or {}).get("selected_provider") or ""
    if coros_client is not None:
        coros_client.disconnect(user_id)
    else:
        conn = db.connect()
        conn.execute("DELETE FROM tr_coros_tokens WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM tr_coros_sync WHERE key LIKE ? OR key = ?",
                     (f"history_%_{user_id}", f"since_{user_id}"))
        db._commit()
    if strava_client is not None:
        strava_client.disconnect(user_id)
    else:
        db.clear_trainer_strava_tokens(user_id)
    conn = coach.CoachStore(db)._conn()
    conn.execute(
        "UPDATE tr_coach_links SET status='ended', ended_at=CURRENT_TIMESTAMP "
        "WHERE status IN ('invited','active') AND (athlete_id=? OR coach_id=?)",
        (user_id, user_id),
    )
    conn.execute("DELETE FROM tr_athlete_oauth_states WHERE user_id = ?", (user_id,))
    db._commit()
    if record:
        Onboarding(db).revoked(user_id, provider)

