"""Local calendar dates for Social Studio's weekly work."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo


def today(now=None):
    """Return today in the configured user timezone, even when the server is on UTC."""
    try:
        zone = ZoneInfo(os.getenv("APP_TIMEZONE") or "UTC")
    except Exception:
        zone = ZoneInfo("UTC")
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=zone)
    else:
        current = current.astimezone(zone)
    return current.date()
