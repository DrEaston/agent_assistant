"""Private, owner-maintained readiness checks for real pilot invitations."""

from datetime import datetime, timezone

ITEMS = (
    ("general_https", "general", "Production domain and HTTPS work"),
    ("general_policies", "general", "Privacy and terms versions are current"),
    ("general_revocation", "general", "Session revocation works"),
    ("general_gates", "general", "Synthetic Kitchen and Trainer gates pass"),
    ("general_no_invites", "general", "No real invitation has been created by a test or deploy"),
    ("coros_auth", "coros", "Synthetic COROS authorization and disconnect checked"),
    ("strava_callback", "strava", "Callback domain confirmed"),
    ("strava_scopes", "strava", "Requested and returned scopes confirmed"),
    ("strava_webhook", "strava", "Webhook and deauthorization handling confirmed"),
    ("strava_capacity", "strava", "Current athlete capacity confirmed"),
    ("strava_rates", "strava", "Current rate limits confirmed"),
    ("strava_compliance", "strava", "Brand and API agreement compliance confirmed"),
    ("provider_docs", "providers", "Provider documentation rechecked before first Trainer invite"),
)


class LaunchChecklist:
    def __init__(self, database):
        self.database = database

    def _conn(self):
        conn = self.database.connect()
        conn.execute("CREATE TABLE IF NOT EXISTS pilot_launch_checks (item_key TEXT PRIMARY KEY, checked_at TEXT)")
        return conn

    def list(self):
        checked = {row["item_key"]: row["checked_at"] for row in self._conn().execute(
            "SELECT item_key, checked_at FROM pilot_launch_checks"
        )}
        return [{"key": key, "group": group, "label": label, "checked_at": checked.get(key)}
                for key, group, label in ITEMS]

    def set(self, item_key, is_checked, now=None):
        if item_key not in {item[0] for item in ITEMS}:
            raise ValueError("Unknown launch checklist item")
        checked_at = (now or datetime.now(timezone.utc)).isoformat() if is_checked else None
        self._conn().execute(
            "INSERT INTO pilot_launch_checks(item_key, checked_at) VALUES (?, ?) "
            "ON CONFLICT(item_key) DO UPDATE SET checked_at=excluded.checked_at",
            (item_key, checked_at),
        )
        self.database._commit()
        return checked_at
