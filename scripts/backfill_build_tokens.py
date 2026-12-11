"""Conservative local-only backfill of retained Codex counters for Studio #117.

Only aggregate result counts are printed. Session content and paths never leave this process.
"""

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from core.usage_monitor import UsageMonitor
from database import Database


def _when(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError):
        return None


def read_session(path):
    session_id = started_at = None
    latest = None
    try:
        with path.open(encoding="utf-8", errors="replace") as source:
            for line in source:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                payload = item.get("payload") or {}
                if item.get("type") == "session_meta":
                    session_id = payload.get("id")
                    started_at = _when(payload.get("timestamp") or item.get("timestamp"))
                if item.get("type") == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info") or {}
                    total = info.get("total_token_usage") or {}
                    if isinstance(total, dict):
                        latest = total
    except OSError:
        return None
    if not session_id or started_at is None or not latest:
        return None
    return session_id, started_at, latest


def backfill(db, session_root, report_id=117):
    conn = db.connect()
    builds = [dict(row) for row in conn.execute(
        "SELECT id,user_id,created_at,updated_at,status FROM dieter_chat_builds WHERE report_id=? AND model='codex'",
        (int(report_id),)).fetchall()]
    result = Counter(scanned=0, written=0, missing_data=0, no_match=0, ambiguous=0)
    monitor = UsageMonitor(db)
    names = {"input_tokens": "input_tokens", "cached_input_tokens": "cached_input_tokens",
             "output_tokens": "output_tokens", "reasoning_output_tokens": "reasoning_tokens"}
    for path in Path(session_root).rglob("*.jsonl"):
        result["scanned"] += 1
        session = read_session(path)
        if not session:
            result["missing_data"] += 1
            continue
        session_id, started_at, total = session
        matches = [build for build in builds if build["created_at"] - 300 <= started_at <=
                   max(build["updated_at"], build["created_at"]) + 300]
        if not matches:
            result["no_match"] += 1
            continue
        if len(matches) != 1:
            result["ambiguous"] += 1
            continue
        payload = {"provider": "openai", "runner": "codex_local", "session_id": str(session_id),
                   "source_kind": "codex_app_server", "started_at": started_at,
                   "outcome": matches[0]["status"]}
        for source, target in names.items():
            value = total.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                payload[target] = value
        if not any(name in payload for name in names.values()):
            result["missing_data"] += 1
            continue
        monitor.record_build_usage(matches[0]["user_id"], matches[0]["id"], payload)
        result["written"] += 1
    return dict(result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, help="Local Dieter SQLite database")
    parser.add_argument("--sessions", required=True, help="Local Codex sessions directory")
    args = parser.parse_args()
    result = backfill(Database(args.db), args.sessions)
    print(" ".join(f"{name}={result[name]}" for name in
                   ("scanned", "written", "missing_data", "no_match", "ambiguous")))


if __name__ == "__main__":
    main()
