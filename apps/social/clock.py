"""Local calendar dates for Social Studio's weekly work."""

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def local_zone():
    try:
        return ZoneInfo(os.getenv("APP_TIMEZONE") or "America/Phoenix")
    except (KeyError, ValueError):
        return timezone.utc


def today(now=None):
    """Return today in the configured user timezone, even when the server is on UTC."""
    zone = local_zone()
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=zone)
    else:
        current = current.astimezone(zone)
    return current.date()
