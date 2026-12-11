"""Cheap scheduled Claude Code session that refreshes Dieter's usage reading (Studio #112)."""

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

try:
    from scripts.collect_ai_usage import STATE
except ImportError:
    from collect_ai_usage import STATE


CLAUDE_TOKEN_TARGET = "DieterClaudeToken"
FRESH_SECONDS = 3 * 60 * 60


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


def refresh(now=None, state_path=STATE, token_loader=load_claude_token, runner=subprocess.run):
    now = time.time() if now is None else now
    if now - last_claude_reading(state_path) < FRESH_SECONDS:
        print("Claude usage reading is still fresh; skipped.")
        return 0
    token = token_loader()
    if not token:
        print("Claude unattended credential is not available.", file=sys.stderr)
        return 1
    env = os.environ.copy()
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    result = runner(["claude", "--print", "--model", "haiku", "--max-turns", "1",
                     "Reply only with OK."], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False)
    token = None
    if result.returncode:
        print("Claude usage refresh did not finish.", file=sys.stderr)
        return result.returncode
    print("Claude usage refresh finished.")
    return 0


if __name__ == "__main__":
    sys.exit(refresh())
