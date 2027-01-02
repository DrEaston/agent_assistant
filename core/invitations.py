"""Named, single-use invitations and app-scoped memberships.

Apps reuse this service and supply their own landing and deactivation cleanup.
Plain invitation tokens are returned once and are never stored.
"""

import hashlib
import secrets
from datetime import datetime, timedelta


APPS = {"kitchen", "trainer"}
# Members only. Keep this out of the app choices offered to AI invitation tools.
PARTNER = "development_partner"
PARTNER_HOME = "/apps/issues/partners"
FAILED_LIMIT = 8
FAILED_WINDOW_MINUTES = 15


class InvalidInvite(ValueError):
    pass


def normalize_email(value):
    return str(value or "").strip().lower()


def _now(value=None):
    return value or datetime.utcnow()


def _stamp(value):
    return value.isoformat(timespec="seconds")


def _hash(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


class Invitations:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute("""CREATE TABLE IF NOT EXISTS app_memberships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app TEXT NOT NULL, normalized_email TEXT NOT NULL, user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL,
            activated_at TEXT NOT NULL, deactivated_at TEXT DEFAULT '',
            UNIQUE(app, normalized_email), UNIQUE(app, user_id),
            FOREIGN KEY(user_id) REFERENCES users(id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS named_invitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app TEXT NOT NULL, normalized_email TEXT NOT NULL, display_name TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, inviter_user_id INTEGER NOT NULL,
            expires_at TEXT NOT NULL, created_at TEXT NOT NULL,
            accepted_user_id INTEGER, accepted_at TEXT DEFAULT '', revoked_at TEXT DEFAULT '',
            FOREIGN KEY(inviter_user_id) REFERENCES users(id),
            FOREIGN KEY(accepted_user_id) REFERENCES users(id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS named_invitation_failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT, invitation_id INTEGER NOT NULL,
            attempted_at TEXT NOT NULL,
            FOREIGN KEY(invitation_id) REFERENCES named_invitations(id))""")
        return conn

    @staticmethod
    def _clean_app(app):
        app = str(app or "").strip().lower()
        if app not in APPS and app != PARTNER:
            raise ValueError("Choose Kitchen, Trainer or Development Partner.")
        return app

    @staticmethod
    def _public(row, now=None):
        if not row:
            return None
        item = dict(row)
        current = _now(now)
        if item.get("revoked_at"):
            item["status"] = "revoked"
        elif item.get("accepted_at"):
            item["status"] = "accepted"
        elif datetime.fromisoformat(item["expires_at"]) <= current:
            item["status"] = "expired"
        else:
            item["status"] = "pending"
        item.pop("token_hash", None)
        return item

    def create(self, app, email, display_name, inviter_user_id, expires_in_days=7, now=None):
        app, email = self._clean_app(app), normalize_email(email)
        name = " ".join(str(display_name or "").split())[:80]
        if "@" not in email or not name:
            raise ValueError("A name and valid email are required.")
        current = _now(now)
        token = secrets.token_urlsafe(32)
        conn = self._conn()
        if app == PARTNER:
            if not self.is_owner(inviter_user_id):
                raise InvalidInvite("Only the owner can invite a Development Partner.")
            existing = self.db.get_user_by_email(email)
            if existing and existing["role"] != PARTNER:
                raise InvalidInvite("Use a separate email for the partner account.")
        conn.execute(
            "UPDATE named_invitations SET revoked_at = ? WHERE app = ? AND normalized_email = ? "
            "AND accepted_at = '' AND revoked_at = ''",
            (_stamp(current), app, email),
        )
        cursor = conn.execute(
            "INSERT INTO named_invitations "
            "(app,normalized_email,display_name,token_hash,inviter_user_id,expires_at,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (app, email, name, _hash(token), inviter_user_id,
             _stamp(current + timedelta(days=max(1, min(int(expires_in_days), 30)))), _stamp(current)),
        )
        self.db._commit()
        return {"id": cursor.lastrowid, "token": token, "app": app, "email": email, "display_name": name}

    def is_owner(self, user_id):
        """Use the same primary administrator as Chat and AI usage. Never fall through on disable."""
        row = self.db.connect().execute(
            "SELECT id, status FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
        return bool(row and row["id"] == user_id and row["status"] == "active")

    def inspect(self, token, now=None):
        row = self._conn().execute(
            "SELECT i.*, u.display_name AS inviter_name FROM named_invitations i "
            "JOIN users u ON u.id = i.inviter_user_id WHERE i.token_hash = ?", (_hash(token),)
        ).fetchone()
        item = self._public(row, now)
        return item if item and item["status"] == "pending" else None

    def list(self, now=None):
        rows = self._conn().execute(
            "SELECT i.*, u.display_name AS inviter_name FROM named_invitations i "
            "JOIN users u ON u.id = i.inviter_user_id ORDER BY i.id DESC"
        ).fetchall()
        invitations = [self._public(row, now) for row in rows]
        memberships = [dict(row) for row in self._conn().execute(
            "SELECT m.*, u.display_name, u.email FROM app_memberships m "
            "JOIN users u ON u.id = m.user_id ORDER BY m.id DESC"
        ).fetchall()]
        return {"invitations": invitations, "memberships": memberships}

    def apps_for_user(self, user_id, active_only=True):
        """Return app ids for an invited pilot account, optionally including inactive access."""
        sql = "SELECT app FROM app_memberships WHERE user_id = ?"
        params = [user_id]
        if active_only:
            sql += " AND status = 'active'"
        return {row["app"] for row in self._conn().execute(sql, params).fetchall()}

    def is_pilot_user(self, user_id):
        return bool(self.apps_for_user(user_id, active_only=False))

    def is_active(self, app, user_id):
        return self._clean_app(app) in self.apps_for_user(user_id)

    def _failed_too_often(self, conn, invitation_id, now):
        cutoff = _stamp(now - timedelta(minutes=FAILED_WINDOW_MINUTES))
        count = conn.execute(
            "SELECT COUNT(*) FROM named_invitation_failures WHERE invitation_id = ? AND attempted_at >= ?",
            (invitation_id, cutoff),
        ).fetchone()[0]
        return count >= FAILED_LIMIT

    def accept(self, token, email, user_id, now=None):
        """Atomically consume a valid token and activate the matching account's app membership."""
        current, email = _now(now), normalize_email(email)
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM named_invitations WHERE token_hash = ?", (_hash(token),)).fetchone()
            item = self._public(row, current)
            if not item or item["status"] != "pending":
                raise InvalidInvite("This invitation is no longer available.")
            if self._failed_too_often(conn, row["id"], current):
                raise InvalidInvite("Too many attempts. Wait 15 minutes and try again.")
            account = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not account or normalize_email(account["email"]) != email or email != row["normalized_email"]:
                conn.execute("INSERT INTO named_invitation_failures (invitation_id,attempted_at) VALUES (?,?)",
                             (row["id"], _stamp(current)))
                conn.commit()
                raise InvalidInvite("Use the email address named on this invitation.")
            partner = row["app"] == PARTNER
            if partner != (account["role"] == PARTNER):
                raise InvalidInvite("Use a separate account for Development Partner access.")
            if partner and (account["status"] != "active" or not self.is_owner(row["inviter_user_id"])):
                raise InvalidInvite("This invitation is no longer available.")
            existing = conn.execute(
                "SELECT * FROM app_memberships WHERE app = ? AND normalized_email = ?",
                (row["app"], email),
            ).fetchone()
            if existing and existing["user_id"] != user_id:
                raise InvalidInvite("This app space belongs to a different account.")
            changed = conn.execute(
                "UPDATE named_invitations SET accepted_user_id = ?, accepted_at = ? "
                "WHERE id = ? AND accepted_at = '' AND revoked_at = ''",
                (user_id, _stamp(current), row["id"]),
            ).rowcount
            if changed != 1:
                raise InvalidInvite("This invitation was already used.")
            conn.execute(
                "INSERT INTO app_memberships "
                "(app,normalized_email,user_id,status,created_at,activated_at,deactivated_at) VALUES (?,?,?,'active',?,?, '') "
                "ON CONFLICT(app,normalized_email) DO UPDATE SET status='active', activated_at=excluded.activated_at, "
                "deactivated_at=''",
                (row["app"], email, user_id, _stamp(current), _stamp(current)),
            )
            if row["app"] == "kitchen":
                # Legacy household accounts were auto-shared the whole cookbook. A pilot starts empty.
                conn.execute("DELETE FROM recipe_shares WHERE shared_with_user_id = ?", (user_id,))
            conn.commit()
            if self.db.after_commit:
                self.db.after_commit()
            return self._public(dict(row) | {"accepted_user_id": user_id, "accepted_at": _stamp(current)}, current)
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise

    def revoke(self, invitation_id, now=None):
        conn = self._conn()
        changed = conn.execute(
            "UPDATE named_invitations SET revoked_at = ? WHERE id = ? AND accepted_at = '' AND revoked_at = ''",
            (_stamp(_now(now)), invitation_id),
        ).rowcount
        self.db._commit()
        return changed == 1

    def deactivate(self, membership_id, now=None):
        conn = self._conn()
        row = conn.execute("SELECT * FROM app_memberships WHERE id = ?", (membership_id,)).fetchone()
        if not row or row["status"] != "active":
            return None
        conn.execute("UPDATE app_memberships SET status='inactive', deactivated_at=? WHERE id=?",
                     (_stamp(_now(now)), membership_id))
        if row["app"] == "kitchen":
            # App access and explicit shares end together; owned recipes remain private and retained.
            conn.execute(
                "DELETE FROM recipe_shares WHERE owner_user_id = ? OR shared_with_user_id = ?",
                (row["user_id"], row["user_id"]),
            )
        if row["app"] == PARTNER:
            conn.execute("DELETE FROM project_shares WHERE shared_with_user_id=? AND permission=?",
                         (row["user_id"], PARTNER))
            conn.execute("UPDATE named_invitations SET revoked_at=? WHERE app=? AND normalized_email=? "
                         "AND accepted_at='' AND revoked_at=''", (_stamp(_now(now)), PARTNER, row["normalized_email"]))
        conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (row["user_id"],))
        self.db._commit()
        return dict(row)

