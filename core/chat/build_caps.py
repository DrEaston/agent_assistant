"""Phoenix-day start reservations shared by dispatched and pull workers (Studio #503)."""

import json

DEFAULTS = {"codex": 20, "antigravity": 5, "claude": 3, "deepseek": 0}
START = "2027-01-09"

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_daily_starts (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, build_id INTEGER NOT NULL,
    day TEXT NOT NULL, lane TEXT NOT NULL, manual INTEGER NOT NULL, started REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS daily_start_count ON dieter_daily_starts(user_id,day,lane,manual);
"""


def save(builds, user, mode, limits):
    if mode not in ("scheduled", "on", "off") or set(limits) != set(DEFAULTS) or any(
            type(n) is not int or not 0 <= n <= 2**31-1 for n in limits.values()):
        raise ValueError("Choose a schedule and a nonnegative whole count for each lane.")
    with builds._reservation_lock:
        builds.set_setting(user, "daily_build_caps", json.dumps(dict(mode=mode, limits=limits)))


def policy(builds, user):
    config = json.loads(builds.setting(user, "daily_build_caps", "{}"))
    mode = config.get("mode", "scheduled")
    day = builds._local_day()
    return dict(day=day, mode=mode, limits=config.get("limits", DEFAULTS),
                active=mode == "on" or (mode == "scheduled" and day >= START))


def ceiling(config, row, lane):
    # Only separately authorized trial work can currently reach DeepSeek.
    if not config["active"] or row.get("manual_start") or lane in ("deepseek", "claude_duet"):
        return None
    return config["limits"].get(lane, 0)


def room(builds, row, lane):
    user = row["user_id"]
    config = policy(builds, user)
    limit = ceiling(config, row, lane)
    return limit is None or builds._conn().execute(
        "SELECT count(*) FROM dieter_daily_starts WHERE user_id=? AND day=? AND lane=? AND manual=0",
        (user, config["day"], lane)).fetchone()[0] < limit


def reserve(builds, row, lane, now):
    """Single conditional write. The caller owns the reservation lock and commits with its claim."""
    user = row["user_id"]
    config = policy(builds, user)
    limit = ceiling(config, row, lane)
    cur = builds._conn().execute(
        "INSERT INTO dieter_daily_starts(user_id,build_id,day,lane,manual,started) "
        "SELECT ?,?,?,?,?,? WHERE ? IS NULL OR (SELECT count(*) FROM dieter_daily_starts "
        "WHERE user_id=? AND day=? AND lane=? AND manual=0) < ?",
        (user, row["id"], config["day"], lane, int(bool(row.get("manual_start"))), now,
         limit, user, config["day"], lane, limit))
    return cur.lastrowid if cur.rowcount else None


def release(builds, reservation):
    builds._conn().execute("DELETE FROM dieter_daily_starts WHERE id=?", (reservation,))
    builds.db._commit()
