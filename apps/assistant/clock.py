"""Assistant calendar dates in Dieter's configured local time."""

import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def zone():
    """Curtis's time zone: what he means when he types a clock time."""
    try:
        return ZoneInfo(os.getenv("APP_TIMEZONE") or "America/Phoenix")
    except Exception:
        return ZoneInfo("America/Phoenix")


def today():
    """Return the local date used for human scheduling language."""
    return datetime.now(zone()).date()


def typed_timestamp(value):
    """A date and time he typed ("2026-12-15T13:00", no zone) as a timestamp, read as his local time.

    The server's own clock is UTC, so reading it as the server's time saved 1:00 pm as 6:00 am (Studio #112)."""
    stamp = datetime.fromisoformat(value)
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=zone())).timestamp()


def next_weekday_timestamp(day, time_text, now=None):
    """The next time it's that weekday and clock time, his time. day: 0 (Monday) to 6; time_text: "13:00"."""
    day = int(day)
    if not 0 <= day <= 6:
        raise ValueError("Choose a day of the week.")
    at = time.fromisoformat(time_text)
    now = now or datetime.now(zone())
    when = datetime.combine(now.date() + timedelta(days=(day - now.weekday()) % 7), at.replace(tzinfo=None),
                            tzinfo=zone())
    return (when if when > now else when + timedelta(days=7)).timestamp()
