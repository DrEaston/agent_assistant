"""Opening Dieter Trainer to friends while public sign-ups stay closed.

Curtis has one join link (Trainer → Log → Invite runners): askdieter.ai/join/<token>. Anyone with it can make an
account until he turns it off or makes a new link (the old one then stops working). Accounts made this way have the
runner role (RUNNER_ROLE): api.py lets them open Trainer and nothing else of the household's Dieter.
"""

import secrets
from datetime import datetime

from . import onboarding

RUNNER_ROLE = "runner"

SCHEMA = ("""CREATE TABLE IF NOT EXISTS tr_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE, created_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked INTEGER DEFAULT 0)""",
          """CREATE TABLE IF NOT EXISTS tr_invite_joins (
    invite_id INTEGER, user_id INTEGER, joined_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


class Invites:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        for statement in SCHEMA:
            conn.execute(statement)
        return conn

    def current(self):
        """The join link that works now, or None when joining is off."""
        row = self._conn().execute("SELECT * FROM tr_invites WHERE revoked = 0 ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def new_link(self, created_by):
        """A fresh join link; any older one stops working. Returns its token."""
        token = secrets.token_urlsafe(12)
        conn = self._conn()
        conn.execute("UPDATE tr_invites SET revoked = 1")
        conn.execute("INSERT INTO tr_invites (token, created_by) VALUES (?, ?)", (token, created_by))
        conn.commit()
        return token

    def turn_off(self):
        conn = self._conn()
        conn.execute("UPDATE tr_invites SET revoked = 1")
        conn.commit()

    def find(self, token):
        """The invite behind a link if it still works, else None."""
        if not token or len(token) > 100:
            return None
        row = self._conn().execute("SELECT * FROM tr_invites WHERE token = ? AND revoked = 0", (token,)).fetchone()
        return dict(row) if row else None

    def use(self, token, user_id):
        invite = self.find(token)
        if not invite:
            return False
        conn = self._conn()
        conn.execute("INSERT INTO tr_invite_joins (invite_id, user_id, joined_at) VALUES (?, ?, ?)",
                     (invite["id"], user_id, datetime.utcnow().isoformat(timespec="seconds")))
        self.db._commit()
        onboarding.Onboarding(self.db).invited(user_id, invite["id"])
        return True

    def joined(self):
        """Everyone who joined with a link, newest first."""
        rows = self._conn().execute(
            "SELECT j.joined_at, u.display_name, u.email FROM tr_invite_joins j JOIN users u ON u.id = j.user_id "
            "ORDER BY j.joined_at DESC").fetchall()
        return [{"name": r["display_name"], "email": r["email"], "joined": r["joined_at"][:10]} for r in rows]
