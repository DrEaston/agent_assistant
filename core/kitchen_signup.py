"""Verified, rate-limited Kitchen-only signup from public recipe links."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import secrets
import urllib.error
import urllib.request

from core.invitations import Invitations, normalize_email


TOKEN_MINUTES = 30
REQUEST_LIMIT = 4
REQUEST_WINDOW_MINUTES = 60
GLOBAL_DAILY_LIMIT = 40
PUBLIC_RECIPE_PATH = re.compile(r"^/recipes/shared/[A-Za-z0-9_-]{32,128}$")
RESEND_USER_AGENT = "Deeter-Kitchen/1.0 (+https://askdieter.ai)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_signup_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    normalized_email TEXT NOT NULL,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    return_path TEXT NOT NULL DEFAULT '/apps/recipes',
    client_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    sent_at TEXT DEFAULT '',
    consumed_at TEXT DEFAULT '',
    delivery_error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS kitchen_signup_email_window
ON kitchen_signup_requests(normalized_email, created_at);
CREATE INDEX IF NOT EXISTS kitchen_signup_client_window
ON kitchen_signup_requests(client_hash, created_at);
"""


def _now(value=None):
    return value or datetime.now(timezone.utc)


def _stamp(value):
    return value.isoformat(timespec="seconds")


def _hash(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def safe_return_path(value):
    value = str(value or "")
    return value if PUBLIC_RECIPE_PATH.fullmatch(value) else "/apps/recipes"


def delivery_error_code(exc):
    """Return a diagnostic safe for logs and storage (never provider response data)."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"resend_http_{exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        return f"resend_network_{type(reason).__name__ if reason is not None else 'unknown'}"
    return f"resend_{type(exc).__name__}"


class ResendDelivery:
    """Tiny provider boundary; no request is attempted without explicit configuration."""

    def __init__(self, api_key=None, sender=None):
        self.api_key = api_key if api_key is not None else os.getenv("RESEND_API_KEY", "")
        self.sender = sender if sender is not None else os.getenv("KITCHEN_SIGNUP_FROM_EMAIL", "")

    @property
    def available(self):
        return bool(self.api_key and self.sender)

    def send_verification(self, email, display_name, verify_url):
        if not self.available:
            raise RuntimeError("Kitchen signup email is not configured.")
        payload = json.dumps({
            "from": self.sender,
            "to": [email],
            "subject": "Verify your Deeter Kitchen email",
            "html": (
                "<p>Confirm your email to open your Deeter Kitchen account.</p>"
                f'<p><a href="{verify_url}">Verify email &amp; open Kitchen</a></p>'
                "<p>This link expires in 30 minutes. If you did not sign up, ignore this email.</p>"
            ),
        }).encode("utf-8")
        request = urllib.request.Request(
            "https://api.resend.com/emails", data=payload, method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": RESEND_USER_AGENT,
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            if response.status not in (200, 201):
                raise RuntimeError("Verification email was not accepted.")

    def send_password_reset(self, email, reset_url):
        if not self.available:
            raise RuntimeError("Password reset email is not configured.")
        payload = json.dumps({
            "from": self.sender,
            "to": [email],
            "subject": "Reset your Deeter password",
            "html": (
                "<p>Use this single-use link to choose a new Deeter password.</p>"
                f'<p><a href="{reset_url}">Reset password</a></p>'
                "<p>This link expires in 30 minutes. If you did not request it, ignore this email.</p>"
            ),
        }).encode("utf-8")
        request = urllib.request.Request(
            "https://api.resend.com/emails", data=payload, method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": RESEND_USER_AGENT,
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            if response.status not in (200, 201):
                raise RuntimeError("Password reset email was not accepted.")


class KitchenSignup:
    def __init__(self, db, delivery=None):
        self.db = db
        self.delivery = delivery or ResendDelivery()
        self._ready = False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("kitchen_signup", SCHEMA)
            self._ready = True
        return self.db.connect()

    @staticmethod
    def global_daily_limit():
        try:
            value = int(os.getenv("KITCHEN_SIGNUP_DAILY_LIMIT", GLOBAL_DAILY_LIMIT))
        except (TypeError, ValueError):
            value = GLOBAL_DAILY_LIMIT
        return max(0, value)

    @staticmethod
    def client_fingerprint(value):
        return _hash(value or "unknown")

    def request(self, email, display_name, password_hash, return_path, client_fingerprint, base_url, now=None):
        """Create and deliver one pending verification; duplicate emails get the same public result."""
        current = _now(now)
        email = normalize_email(email)
        name = " ".join(str(display_name or "").split())[:80]
        if "@" not in email or not name:
            raise ValueError("Enter your name and a valid email address.")
        if not self.delivery.available:
            raise RuntimeError("Kitchen signup is temporarily unavailable.")
        conn = self._conn()
        with self.db._write_lock:
            daily_cutoff = _stamp(current - timedelta(hours=24))
            reserved = conn.execute(
                "SELECT COUNT(*) FROM kitchen_signup_requests WHERE created_at >= ?", (daily_cutoff,)
            ).fetchone()[0]
            if reserved >= self.global_daily_limit():
                raise RuntimeError("Kitchen signup is temporarily unavailable.")
            cutoff = _stamp(current - timedelta(minutes=REQUEST_WINDOW_MINUTES))
            for column, value in (("normalized_email", email), ("client_hash", client_fingerprint)):
                count = conn.execute(
                    f"SELECT COUNT(*) FROM kitchen_signup_requests WHERE {column} = ? AND created_at >= ?",
                    (value, cutoff),
                ).fetchone()[0]
                if count >= REQUEST_LIMIT:
                    raise ValueError("Too many signup attempts. Wait an hour and try again.")
            if self.db.get_user_by_email(email):
                return None
            token = secrets.token_urlsafe(32)
            cursor = conn.execute(
                "INSERT INTO kitchen_signup_requests "
                "(normalized_email,display_name,password_hash,token_hash,return_path,client_hash,created_at,expires_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (email, name, password_hash, _hash(token), safe_return_path(return_path), client_fingerprint,
                 _stamp(current), _stamp(current + timedelta(minutes=TOKEN_MINUTES))),
            )
            self.db._commit()
        verify_url = f"{str(base_url).rstrip('/')}/kitchen/signup/verify/{token}"
        try:
            self.delivery.send_verification(email, name, verify_url)
        except Exception as exc:
            error_code = delivery_error_code(exc)
            print(f"Kitchen signup delivery failed: {error_code}")
            conn.execute("UPDATE kitchen_signup_requests SET delivery_error=? WHERE id=?",
                         (error_code, cursor.lastrowid))
            self.db._commit()
            raise RuntimeError("Kitchen signup is temporarily unavailable.")
        conn.execute("UPDATE kitchen_signup_requests SET sent_at=? WHERE id=?", (_stamp(current), cursor.lastrowid))
        self.db._commit()
        return cursor.lastrowid

    @staticmethod
    def require_approval():
        return (os.getenv("KITCHEN_SIGNUP_REQUIRE_APPROVAL", "") or "").strip().lower() in {"1", "true", "yes", "on"}

    def verify(self, token, now=None):
        """Consume a single-use token and create a least-privileged Kitchen-only member."""
        current = _now(now)
        conn = self._conn()
        Invitations(self.db)._conn()
        pending = self.require_approval()
        status = "pending" if pending else "active"
        activated_at = "" if pending else _stamp(current)
        with self.db._write_lock:
          conn.execute("BEGIN IMMEDIATE")
          try:
            row = conn.execute(
                "SELECT * FROM kitchen_signup_requests WHERE token_hash=?", (_hash(token),)
            ).fetchone()
            if (not row or row["consumed_at"] or not row["sent_at"]
                    or datetime.fromisoformat(row["expires_at"]) <= current):
                raise ValueError("This verification link is invalid or expired.")
            existing = conn.execute("SELECT id FROM users WHERE lower(email)=?", (row["normalized_email"],)).fetchone()
            if existing:
                raise ValueError("This verification link is invalid or expired.")
            user = conn.execute(
                "INSERT INTO users (email,display_name,password_hash,role,status,requested_trainer_mode,updated_at) "
                "VALUES (?,?,?,'user',?,'athlete',CURRENT_TIMESTAMP)",
                (row["normalized_email"], row["display_name"], row["password_hash"], status),
            )
            user_id = user.lastrowid
            conn.execute(
                "INSERT INTO app_memberships "
                "(app,normalized_email,user_id,status,created_at,activated_at,deactivated_at) "
                "VALUES ('kitchen',?,?,?,?,'','')",
                (row["normalized_email"], user_id, status, _stamp(current)),
            )
            if activated_at:
                conn.execute(
                    "UPDATE app_memberships SET activated_at=? WHERE app='kitchen' AND user_id=?",
                    (activated_at, user_id),
                )
            conn.execute("UPDATE kitchen_signup_requests SET consumed_at=? WHERE id=? AND consumed_at=''",
                         (_stamp(current), row["id"]))
            conn.execute("UPDATE kitchen_signup_requests SET consumed_at=? WHERE normalized_email=? AND consumed_at=''",
                         (_stamp(current), row["normalized_email"]))
            self.db._commit()
            return {"user_id": user_id, "email": row["normalized_email"],
                    "display_name": row["display_name"], "return_path": row["return_path"],
                    "status": status}
          except Exception:
              if conn.in_transaction:
                  conn.rollback()
              raise

    def is_self_service_member(self, user_id):
        row = self._conn().execute(
            "SELECT status FROM app_memberships WHERE app='kitchen' AND user_id=?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def set_approval(self, user_id, approved, now=None):
        current = _now(now)
        conn = self._conn()
        status = "active" if approved else "inactive"
        changed = conn.execute(
            "UPDATE app_memberships SET status=?, activated_at=?, deactivated_at=? "
            "WHERE app='kitchen' AND user_id=? AND status='pending'",
            (status, _stamp(current) if approved else "", "" if approved else _stamp(current), user_id),
        ).rowcount
        self.db._commit()
        return changed == 1

