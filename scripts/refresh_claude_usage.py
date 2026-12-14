"""Cheap Claude Code session that refreshes Dieter's usage reading (Studio #112/#179)."""

import ctypes
import json
import os
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

try:
    from scripts.collect_ai_usage import STATE, claude_oauth_snapshots
    from scripts import report_ai_usage as reporter
except ImportError:
    from collect_ai_usage import STATE, claude_oauth_snapshots
    import report_ai_usage as reporter


CLAUDE_TOKEN_TARGET = "DieterClaudeToken"
FRESH_SECONDS = 60 * 60
RETRY_SECONDS = 10 * 60  # after a failed attempt, wait this long before calling the endpoint again
CLAUDE_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_REFRESH_MODEL = "claude-haiku-4-5-20251001"


class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


def load_claude_token():
    """Read the dedicated unattended token without printing or persisting it elsewhere."""
    if os.name != "nt":
        return ""
    pointer = ctypes.POINTER(CREDENTIALW)()
    if not ctypes.windll.advapi32.CredReadW(CLAUDE_TOKEN_TARGET, 1, 0, ctypes.byref(pointer)):
        return ""
    try:
        item = pointer.contents
        raw = ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize)
        try:
            return raw.decode("utf-16-le").rstrip("\x00")
        except UnicodeDecodeError:
            return raw.decode("utf-8").rstrip("\x00")
    finally:
        ctypes.windll.advapi32.CredFree(pointer)


def last_claude_reading(state_path=STATE):
    try:
        state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 0.0
    try:
        return max(float(state.get("claude") or 0), float(state.get("claude_sent_at") or 0))
    except (TypeError, ValueError):
        return 0.0


def _state(state_path):
    try:
        return json.loads(Path(state_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def _save_state(state_path, state):
    Path(state_path).parent.mkdir(parents=True, exist_ok=True)
    Path(state_path).write_text(json.dumps(state), encoding="utf-8")


def _report_failure(reason, now, state_path, failure_sender, url):
    """Remember the attempt locally and tell Dieter why (a short fixed reason; never the provider's reply)."""
    state = _state(state_path)
    state["claude_attempt_at"] = now
    try:
        _save_state(state_path, state)
    except OSError:
        pass
    try:
        device_token = reporter.load_token()
        if device_token:
            failure_sender(url, device_token, {"refresh_failed": True, "provider": "anthropic",
                                               "source_kind": "claude_oauth_usage", "reason": reason})
    except Exception:
        pass


def read_usage(token, opener=urllib.request.urlopen):
    """Make the tiny refresh request and read allowance values from its headers.

    Claude's long-lived setup token is intentionally inference-only, so the
    separate OAuth usage endpoint rejects it. Messages responses expose the
    same five-hour and seven-day allowance values without relying on a status
    line or a short-lived interactive login.
    """
    body = json.dumps({
        "model": CLAUDE_REFRESH_MODEL,
        "max_tokens": 1,
        "messages": [{"role": "user", "content": "Reply OK"}],
    }).encode()
    request = urllib.request.Request(
        CLAUDE_MESSAGES_URL,
        data=body,
        headers={"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
                 "anthropic-version": "2023-06-01", "Content-Type": "application/json",
                 "User-Agent": "claude-code/2.1"},
    )
    with opener(request, timeout=30) as response:
        response.read()
        usage = {}
        for period, prefix in (("five_hour", "5h"), ("seven_day", "7d")):
            utilization = response.headers.get(f"anthropic-ratelimit-unified-{prefix}-utilization")
            reset = response.headers.get(f"anthropic-ratelimit-unified-{prefix}-reset")
            if utilization is not None:
                usage[period] = {"utilization": float(utilization) * 100}
                if reset is not None:
                    usage[period]["resets_at"] = float(reset)
        return usage


def refresh(now=None, state_path=STATE, token_loader=load_claude_token, opener=urllib.request.urlopen,
            sender=reporter.send, url=reporter.DEFAULT_URL, runner=None, failure_sender=None):
    now = time.time() if now is None else now
    failure_sender = failure_sender or sender
    if now - last_claude_reading(state_path) < FRESH_SECONDS:
        print("Claude usage reading is still fresh; skipped.")
        return 0
    if now - float(_state(state_path).get("claude_attempt_at") or 0) < RETRY_SECONDS:
        print("Claude usage refresh was tried a moment ago; skipped.")
        return 0
    token = token_loader()
    if not token:
        print("Claude unattended credential is not available.", file=sys.stderr)
        _report_failure("The PC's Claude sign-in is not available.", now, state_path, failure_sender, url)
        return 1
    try:
        usage = read_usage(token, opener)
        token = None
        snapshots = claude_oauth_snapshots(usage, now)
        device_token = reporter.load_token()
        if not device_token:
            print("Dieter device token is not available.", file=sys.stderr)
            return 1
        if len(snapshots) != 2:
            print("Claude usage response did not contain both allowance windows.", file=sys.stderr)
            _report_failure("Claude's reply did not include both usage windows.", now, state_path,
                            failure_sender, url)
            return 1
        for snapshot in snapshots:
            sender(url, device_token, snapshot)
        state = _state(state_path)
        state.pop("claude_attempt_at", None)
        state["claude"] = now
        state["claude_sent_at"] = now
        _save_state(state_path, state)
        print("Claude usage refresh finished.")
        return 0
    except Exception as exc:
        print(f"Claude usage refresh did not finish ({type(exc).__name__}).", file=sys.stderr)
        code = getattr(exc, "code", None)
        why = f"Claude's usage check was refused (HTTP {code})." if isinstance(code, int) else (
            f"The usage refresh did not finish ({type(exc).__name__}).")
        _report_failure(why, now, state_path, failure_sender, url)
        return 1


if __name__ == "__main__":
    sys.exit(refresh())
