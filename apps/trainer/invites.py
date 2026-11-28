"""Inviting runners to Dieter Trainer while sign-ups stay closed.

Curtis makes an invite for one friend (Trainer → Invite runners): a link with a long random token. The friend opens
it (askdieter.ai/join/<token>), makes an account and lands in Trainer, ready to connect COROS. An invite works once
and runs out after INVITE_DAYS. Accounts made this way have the runner role (RUNNER_ROLE): api.py lets them open
Trainer and nothing else of the household's Dieter.
"""

import hashlib
import secrets
from datetime import datetime, timedelta

RUNNER_ROLE = "runner"
INVITE_DAYS = 30

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE, name TEXT DEFAULT '', created_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, expires_at TEXT, used_by INTEGER, used_at TEXT DEFAULT '',
    revoked INTEGER DEFAULT 0)"""


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Invites:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(SCHEMA)
        return conn

    def create(self, created_by, name=""):
        """A new invite. Returns its token (shown once, in the link; only its hash is kept)."""
        token = secrets.token_urlsafe(24)
        conn = self._conn()
        conn.execute("INSERT INTO tr_invites (token_hash, name, created_by, expires_at) VALUES (?, ?, ?, ?)",
                     (_hash(token), (name or "").strip()[:80], created_by,
                      (datetime.utcnow() + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")))
        conn.commit()
        return token

    def find(self, token):
        """The invite behind a link if it can still be used, else None."""
        if not token or len(token) > 100:
            return None
        row = self._conn().execute("SELECT * FROM tr_invites WHERE token_hash = ?", (_hash(token),)).fetchone()
        if not row or row["revoked"] or row["used_by"] or row["expires_at"] < datetime.utcnow().isoformat():
            return None
        return dict(row)

    def use(self, token, user_id):
        conn = self._conn()
        done = conn.execute("UPDATE tr_invites SET used_by = ?, used_at = ? WHERE token_hash = ? AND used_by IS NULL "
                            "AND revoked = 0", (user_id, datetime.utcnow().isoformat(timespec="seconds"),
                                                _hash(token))).rowcount
        conn.commit()
        return bool(done)

    def revoke(self, invite_id):
        conn = self._conn()
        conn.execute("UPDATE tr_invites SET revoked = 1 WHERE id = ? AND used_by IS NULL", (invite_id,))
        conn.commit()

    def listing(self):
        """Every invite, newest first, with who used it."""
        rows = self._conn().execute(
            "SELECT i.*, u.display_name AS used_name, u.email AS used_email FROM tr_invites i "
            "LEFT JOIN users u ON u.id = i.used_by ORDER BY i.id DESC").fetchall()
        now = datetime.utcnow().isoformat()
        out = []
        for r in rows:
            state = ("joined" if r["used_by"] else "cancelled" if r["revoked"]
                     else "expired" if r["expires_at"] < now else "waiting")
            out.append({"id": r["id"], "name": r["name"], "created": r["created_at"][:10], "state": state,
                        "expires": r["expires_at"][:10], "used_name": r["used_name"] or "",
                        "used_email": r["used_email"] or ""})
        return out
