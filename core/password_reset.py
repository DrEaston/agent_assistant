"""Single-use, rate-limited password reset links for Dieter accounts."""

from datetime import timedelta
import secrets

from core.invitations import normalize_email
from core.kitchen_signup import (
    GLOBAL_DAILY_LIMIT,
    REQUEST_LIMIT,
    REQUEST_WINDOW_MINUTES,
    TOKEN_MINUTES,
    _hash,
    _now,
    _stamp,
    delivery_error_code,
    ResendDelivery,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS password_reset_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    normalized_email TEXT NOT NULL,
    user_id INTEGER,
    token_hash TEXT NOT NULL UNIQUE,
    client_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    sent_at TEXT DEFAULT '',
    consumed_at TEXT DEFAULT '',
    delivery_error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS password_reset_email_window
ON password_reset_requests(normalized_email, created_at);
CREATE INDEX IF NOT EXISTS password_reset_client_window
ON password_reset_requests(client_hash, created_at);
"""


class PasswordReset:
    def __init__(self, db, delivery=None):
        self.db = db
        self.delivery = delivery or ResendDelivery()
        self._ready = False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("password_reset", SCHEMA)
            self._ready = True
        return self.db.connect()

    def request(self, email, client_fingerprint, base_url, now=None):
        """Record an attempt and email a link only when the account exists."""
        current = _now(now)
        email = normalize_email(email)
        if "@" not in email:
            raise ValueError("Enter a valid email address.")
        conn = self._conn()
        with self.db._write_lock:
            daily_cutoff = _stamp(current - timedelta(hours=24))
            if conn.execute(
                "SELECT COUNT(*) FROM password_reset_requests WHERE created_at >= ?", (daily_cutoff,)
            ).fetchone()[0] >= GLOBAL_DAILY_LIMIT:
                raise RuntimeError("Password reset is temporarily unavailable.")
            cutoff = _stamp(current - timedelta(minutes=REQUEST_WINDOW_MINUTES))
            for column, value in (("normalized_email", email), ("client_hash", client_fingerprint)):
                count = conn.execute(
                    f"SELECT COUNT(*) FROM password_reset_requests WHERE {column}=? AND created_at>=?",
                    (value, cutoff),
                ).fetchone()[0]
                if count >= REQUEST_LIMIT:
                    raise ValueError("Too many reset attempts. Wait an hour and try again.")
            user = self.db.get_user_by_email(email)
            token = secrets.token_urlsafe(32)
            cursor = conn.execute(
                "INSERT INTO password_reset_requests "
                "(normalized_email,user_id,token_hash,client_hash,created_at,expires_at) VALUES (?,?,?,?,?,?)",
                (email, user["id"] if user else None, _hash(token), client_fingerprint,
                 _stamp(current), _stamp(current + timedelta(minutes=TOKEN_MINUTES))),
            )
            self.db._commit()
        if not user:
            return None
        reset_url = f"{str(base_url).rstrip('/')}/reset-password/{token}"
        try:
            self.delivery.send_password_reset(email, reset_url)
        except Exception as exc:
            code = delivery_error_code(exc)
            print(f"Password reset delivery failed: {code}")
            conn.execute("UPDATE password_reset_requests SET delivery_error=? WHERE id=?", (code, cursor.lastrowid))
            self.db._commit()
            raise RuntimeError("Password reset is temporarily unavailable.")
        conn.execute("UPDATE password_reset_requests SET sent_at=? WHERE id=?", (_stamp(current), cursor.lastrowid))
        self.db._commit()
        return cursor.lastrowid

    def inspect(self, token, now=None):
        current = _now(now)
        row = self._conn().execute(
            "SELECT * FROM password_reset_requests WHERE token_hash=?", (_hash(token),)
        ).fetchone()
        if (not row or not row["user_id"] or not row["sent_at"] or row["consumed_at"]
                or row["expires_at"] <= _stamp(current)):
            raise ValueError("This reset link is invalid or expired.")
        return dict(row)

    def reset(self, token, password_hash, now=None):
        current = _now(now)
        conn = self._conn()
        with self.db._write_lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.inspect(token, current)
                conn.execute(
                    "UPDATE users SET password_hash=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (password_hash, row["user_id"]),
                )
                conn.execute("DELETE FROM user_sessions WHERE user_id=?", (row["user_id"],))
                conn.execute(
                    "UPDATE password_reset_requests SET consumed_at=? "
                    "WHERE user_id=? AND consumed_at=''",
                    (_stamp(current), row["user_id"]),
                )
                self.db._commit()
                return row["user_id"]
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
