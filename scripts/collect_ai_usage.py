"""Send Codex and Claude Code plan usage from local files to Dieter, with no typing (Studio #112).

Codex: reads the newest ``rate_limits`` sample Codex itself wrote into ~/.codex/sessions/**/rollout-*.jsonl.
Claude Code: used as a status line command; Claude Code passes JSON on stdin that may include ``rate_limits``.
Reads no auth files or tokens of either tool and calls no provider endpoint. Posts through the same device-token
ingestion as report_ai_usage.py (``--setup`` there stores the token).

    python scripts/collect_ai_usage.py --codex            # one pass (schedule it every ~15 minutes)
    python scripts/collect_ai_usage.py --claude-statusline  # status line command; prints a short status line
"""

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

try:
    from scripts import report_ai_usage as reporter
except ImportError:  # run as a plain script
    import report_ai_usage as reporter

STATE = Path(os.environ.get("DIETER_USAGE_STATE")
             or Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "Dieter" / "usage_collect.json")
CLAUDE_MIN_SECONDS = 120
MAX_FILES = 5
TAIL_BYTES = 400_000


def _load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def _num(value):
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _epoch(value):
    """Seconds since the epoch from a number or an ISO string; None if not understood."""
    number = _num(value)
    if number is not None:
        return number / 1000 if number > 1e11 else number
    if isinstance(value, str) and value:
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _window(entry, observed, product, label, source, provider):
    """One rate-limit window ({used_percent, window_minutes, resets_at}) as a normalized snapshot, or None."""
    if not isinstance(entry, dict):
        return None
    used = _num(entry.get("used_percent", entry.get("used_percentage")))
    if used is None:
        return None
    minutes = _num(entry.get("window_minutes"))
    kind = entry.get("_period")
    if not kind:
        kind = "weekly" if minutes and minutes >= 7 * 24 * 60 - 60 else "rolling"
    reset = _epoch(entry.get("resets_at"))
    if reset is None and _num(entry.get("resets_in_seconds")) is not None:
        reset = observed + _num(entry["resets_in_seconds"])
    snapshot = {"provider": provider, "source_kind": source, "product": product, "usage_kind": "allowance",
                "period_kind": kind, "product_pool": label, "availability": "current", "observed_at": observed,
                "remaining_percent": round(max(0.0, min(100.0, 100.0 - used)), 2)}
    if reset is not None:
        snapshot["reset_at"] = reset
    return snapshot


def codex_snapshots(rate_limits, observed):
    """Normalized snapshots from one Codex ``rate_limits`` object."""
    label = "Codex shared pool"
    out = []
    for name in ("primary", "secondary"):
        snap = _window(rate_limits.get(name), observed, "shared_agent_pool", label, "codex_session_log", "openai")
        if snap:
            out.append(snap)
    credits = rate_limits.get("credits")
    if isinstance(credits, dict) and credits.get("has_credits") and not credits.get("unlimited"):
        balance = _num(credits.get("balance"))
        if balance is not None and balance >= 0:
            out.append({"provider": "openai", "source_kind": "codex_session_log", "product": "shared_agent_pool",
                        "usage_kind": "purchased_credits", "period_kind": "credits", "product_pool": label,
                        "availability": "current", "observed_at": observed, "credit_balance": balance,
                        "credit_unit": "credits"})
    return out


def latest_codex_sample(sessions_dir):
    """(rate_limits, observed_at) from the newest token-count event in the newest session files, or None."""
    root = Path(sessions_dir)
    if not root.is_dir():
        return None
    files = sorted(root.glob("**/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_FILES]
    best = None
    for path in files:
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - TAIL_BYTES))
                lines = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if "rate_limits" not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            limits = payload.get("rate_limits") if isinstance(payload, dict) else None
            if not isinstance(limits, dict) or not (limits.get("primary") or limits.get("secondary")):
                continue
            observed = _epoch(event.get("timestamp")) or path.stat().st_mtime
            if best is None or observed > best[1]:
                best = (limits, observed)
            break
    return best


def claude_snapshots(status, observed):
    """Normalized Claude Code snapshots from the status line JSON's ``rate_limits`` (five_hour, seven_day)."""
    limits = status.get("rate_limits") if isinstance(status, dict) else None
    if not isinstance(limits, dict):
        return []
    out = []
    for key, period in (("five_hour", "rolling"), ("seven_day", "weekly")):
        entry = limits.get(key)
        if isinstance(entry, dict):
            snap = _window(dict(entry, _period=period), observed, "claude_code", "Claude Code",
                           "claude_statusline", "anthropic")
            if snap:
                out.append(snap)
    return out


def claude_oauth_snapshots(usage, observed):
    """Normalized snapshots from Claude's authenticated usage response."""
    out = []
    for key, period in (("five_hour", "rolling"), ("seven_day", "weekly")):
        entry = usage.get(key) if isinstance(usage, dict) else None
        if not isinstance(entry, dict):
            continue
        used = _num(entry.get("utilization"))
        if used is None:
            continue
        snap = {"provider": "anthropic", "source_kind": "claude_oauth_usage", "product": "claude_code",
                "usage_kind": "allowance", "period_kind": period, "product_pool": "Claude Code",
                "availability": "current", "observed_at": observed,
                "remaining_percent": round(max(0.0, min(100.0, 100.0 - used)), 2)}
        reset = _epoch(entry.get("resets_at"))
        if reset is not None:
            snap["reset_at"] = reset
        out.append(snap)
    return out


def _post(snapshots, args, state, key):
    token = reporter.load_token()
    if not token or not snapshots:
        return 0
    sent = 0
    for snap in snapshots:
        reporter.send(args.url, token, snap)
        sent += 1
    state[key] = snapshots[0]["observed_at"]
    return sent


def collect_codex(args):
    sessions = args.sessions or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    sample = latest_codex_sample(sessions)
    if not sample:
        print("No Codex rate-limit reading found yet.")
        return 0
    limits, observed = sample
    state = _load_state()
    if state.get("codex") == observed:
        print("Codex reading already sent.")
        return 0
    if not reporter.load_token():
        print("No device token found. Run report_ai_usage.py --setup first.", file=sys.stderr)
        return 1
    count = _post(codex_snapshots(limits, observed), args, state, "codex")
    _save_state(state)
    print(f"Sent {count} Codex reading(s).")
    return 0


def collect_claude(args, stdin=None):
    try:
        status = json.load(stdin or sys.stdin)
    except ValueError:
        status = {}
    now = time.time()
    snaps = claude_snapshots(status, now)
    state = _load_state()
    note = ""
    if snaps and now - float(state.get("claude_sent_at") or 0) >= CLAUDE_MIN_SECONDS:
        try:
            _post(snaps, args, state, "claude")
            state["claude_sent_at"] = now
            _save_state(state)
        except Exception:  # a status line must never break Claude Code
            note = " (usage not sent)"
    if snaps:
        text = " ".join(f"{s['period_kind'][:1].upper()} {100 - s['remaining_percent']:.0f}%" for s in snaps)
        print(f"Claude {text}{note}")
    else:
        print("Claude")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--claude-statusline", action="store_true")
    parser.add_argument("--sessions", help="Codex sessions folder (default ~/.codex/sessions)")
    parser.add_argument("--url", default=os.environ.get("DIETER_URL", reporter.DEFAULT_URL))
    args = parser.parse_args(argv)
    if args.claude_statusline:
        return collect_claude(args)
    if args.codex:
        return collect_codex(args)
    parser.error("Choose --codex or --claude-statusline.")


if __name__ == "__main__":
    sys.exit(main())
