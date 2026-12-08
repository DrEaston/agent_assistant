"""Assistant calendar dates in Dieter's configured local time."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo


def today():
    """Return the local date used for human scheduling language."""
    timezone_name = os.getenv("APP_TIMEZONE", "America/Phoenix")
    try:
        return datetime.now(ZoneInfo(timezone_name)).date()
    except Exception:
        return datetime.now().date()
