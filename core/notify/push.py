"""Push to his phone (docs/notifications_plan.md, step 3): standard web push, so Chrome on Android shows Dieter's
notifications like any app's, even with Dieter closed.

- Key: DIETER_PUSH_KEY, a VAPID private key (P-256, PEM) in Secret Manager (docs/cloud_run_deployment.md). The
  public half is worked out from it and given to the browser when he turns push on. Without the key, push is off and
  nothing else changes.
- Subscriptions: one row per phone or browser he turned push on for (dieter_push_subscriptions). One that the push
  service says is gone (404/410) is removed.
- What's pushed: posted notifications marked push (core/notify/store.py), once each. Quiet hours (QUIET_FROM to
  QUIET_TO, his time zone): they wait and go out in the morning. An item that's done or dismissed before then never
  goes out.
- Sending: right after an item is posted (in the background, never holding up a page), and every hour from the clock
  (core/notify/routes.py, /cron/notify-tick) for anything that waited.
"""

import base64
import json
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

ENV = "DIETER_PUSH_KEY"
CONTACT = "mailto:" + (os.getenv("DIETER_CONTACT_EMAIL") or "dieter@askdieter.ai")
QUIET_FROM, QUIET_TO = 21, 7  # 9 pm to 7 am (Curtis, Dec 3, 2026)
ZONE = os.getenv("DIETER_TIME_ZONE") or "America/Phoenix"

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    device TEXT DEFAULT '',
    created_at REAL,
    last_ok_at REAL,
    failures INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS dieter_push_digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    slot TEXT NOT NULL,
    signature TEXT DEFAULT '',
    sent_at REAL,
    UNIQUE (user_id, day, slot)
);
"""


def _pem():
    return (os.getenv(ENV) or "").strip().replace("\\n", "\n")


def available():
    return bool(_pem())


def public_key():
    """The browser's applicationServerKey: the uncompressed public point, base64url."""
    from cryptography.hazmat.primitives import serialization

    private = serialization.load_pem_private_key(_pem().encode(), password=None)
    raw = private.public_key().public_bytes(serialization.Encoding.X962,
                                            serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def quiet(now=None):
    hour = datetime.fromtimestamp(now or time.time(), ZoneInfo(ZONE)).hour
    return hour >= QUIET_FROM or hour < QUIET_TO


class Push:
    def __init__(self, db, notify, sender=None):
        self.db, self.notify, self._ready = db, notify, False
        self.sender = sender or _webpush

    def _conn(self):
        """The connection, with the table made on first use (after the live database is restored, not before)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def subscribe(self, user_id, subscription, device=""):
        endpoint = str((subscription or {}).get("endpoint") or "")
        keys = (subscription or {}).get("keys") or {}
        if not user_id or not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("That isn't a push subscription.")
        conn = self._conn()
        conn.execute("DELETE FROM dieter_push_subscriptions WHERE endpoint = ?", (endpoint,))
        conn.execute("INSERT INTO dieter_push_subscriptions (user_id, endpoint, p256dh, auth, device, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (user_id, endpoint, keys["p256dh"], keys["auth"],
                                                  str(device or "")[:120], time.time()))
        self.db._commit()

    def unsubscribe(self, user_id, endpoint):
        conn = self._conn()
        conn.execute("DELETE FROM dieter_push_subscriptions WHERE user_id = ? AND endpoint = ?", (user_id, endpoint))
        self.db._commit()

    def devices(self, user_id):
        return [dict(r) for r in self._conn().execute(
            "SELECT id, endpoint, device, created_at, last_ok_at FROM dieter_push_subscriptions WHERE user_id = ? "
            "ORDER BY id", (user_id,))]

    def users(self):
        return [r[0] for r in self._conn().execute("SELECT DISTINCT user_id FROM dieter_push_subscriptions")]

    def send(self, user_id, title, body="", url="/", tag=""):
        """To every device he turned push on for. Returns how many took it."""
        if not available():
            return 0
        payload = json.dumps({"title": title, "body": body, "url": url or "/", "tag": tag})
        sent = 0
        conn = self._conn()
        for sub in conn.execute("SELECT * FROM dieter_push_subscriptions WHERE user_id = ?", (user_id,)).fetchall():
            status = self.sender({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                                 payload)
            if status in (404, 410):  # that phone turned it off or the subscription expired
                conn.execute("DELETE FROM dieter_push_subscriptions WHERE id = ?", (sub["id"],))
            elif status and 200 <= status < 300:
                conn.execute("UPDATE dieter_push_subscriptions SET last_ok_at = ?, failures = 0 WHERE id = ?",
                             (time.time(), sub["id"]))
                sent += 1
            else:
                conn.execute("UPDATE dieter_push_subscriptions SET failures = failures + 1 WHERE id = ?", (sub["id"],))
        self.db._commit()
        return sent

    def send_due(self, now=None):
        """Everything posted for push that hasn't gone out, unless it's quiet hours. Returns how many items went."""
        if not available() or quiet(now):
            return 0
        done = 0
        for item in self.notify.to_push(now=now):
            try:
                self.send(item["user_id"], item["title"], item.get("body") or "", item.get("url") or "/",
                          tag=item["key"])
            except Exception as exc:
                print(f"Warning: push failed: {exc!r}")
                continue
            self.notify.mark_pushed(item["id"])  # once, even with no phone signed up: no flood later
            done += 1
        return done

    def digest_state(self, user_id, day, slot):
        """(already sent this slot today?, the signature of the last digest sent to him)."""
        conn = self._conn()
        done = conn.execute("SELECT 1 FROM dieter_push_digests WHERE user_id = ? AND day = ? AND slot = ?",
                            (user_id, day, slot)).fetchone() is not None
        last = conn.execute("SELECT signature FROM dieter_push_digests WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                            (user_id,)).fetchone()
        return done, (last["signature"] if last else "")

    def digest_sent(self, user_id, day, slot, signature):
        conn = self._conn()
        conn.execute("INSERT OR REPLACE INTO dieter_push_digests (user_id, day, slot, signature, sent_at) "
                     "VALUES (?, ?, ?, ?, ?)", (user_id, day, slot, signature, time.time()))
        self.db._commit()

    def soon(self):
        """Send what's due now, in the background (after something was posted)."""
        if not available():
            return
        threading.Thread(target=lambda: _quietly(self.send_due), daemon=True).start()


def _quietly(fn):
    try:
        fn()
    except Exception as exc:
        print(f"Warning: push failed: {exc!r}")


def _webpush(subscription, payload):
    """Send one push; returns the push service's HTTP status (0 when it couldn't be reached)."""
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    try:
        response = webpush(subscription_info=subscription, data=payload, vapid_private_key=Vapid.from_pem(_pem().encode()),
                           vapid_claims={"sub": CONTACT}, ttl=12 * 3600, timeout=10)
        return getattr(response, "status_code", 201)
    except WebPushException as exc:
        return getattr(getattr(exc, "response", None), "status_code", 0) or 0
