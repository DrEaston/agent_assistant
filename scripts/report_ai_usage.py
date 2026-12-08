"""Interactively send a verified OpenAI or Claude usage reading to Dieter.

This reads no Codex or browser state. On Windows, --setup stores Dieter's own
revocable device token in Credential Manager under ``Dieter AI usage``.
"""

import argparse
import ctypes
import datetime as dt
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from ctypes import wintypes

TARGET = "Dieter AI usage"
DEFAULT_URL = "https://askdieter.ai"


class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


def save_token(token):
    if os.name != "nt":
        raise RuntimeError("Automatic token storage is supported on Windows; use DIETER_DEVICE_TOKEN here.")
    blob = token.encode("utf-16-le")
    buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    credential = CREDENTIALW(Type=1, TargetName=TARGET, CredentialBlobSize=len(blob), CredentialBlob=buffer,
                             Persist=2, UserName="Dieter")
    if not ctypes.windll.advapi32.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError()


def load_token():
    if os.environ.get("DIETER_DEVICE_TOKEN"):
        return os.environ["DIETER_DEVICE_TOKEN"].strip()
    if os.name != "nt":
        return ""
    pointer = ctypes.POINTER(CREDENTIALW)()
    if not ctypes.windll.advapi32.CredReadW(TARGET, 1, 0, ctypes.byref(pointer)):
        return ""
    try:
        item = pointer.contents
        return ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize).decode("utf-16-le")
    finally:
        ctypes.windll.advapi32.CredFree(pointer)


def ask(prompt, default=""):
    suffix = f" [{default}]" if default else ""
    return input(f"{prompt}{suffix}: ").strip() or default


def build_snapshot():
    provider = ask("Provider (openai, anthropic)", "openai").lower()
    if provider == "anthropic":
        print("Copy only values shown on Claude's supported usage screen or by Claude Code /status.")
        product = ask("Product (claude_chat, claude_code)", "claude_code").lower()
        if product not in {"claude_chat", "claude_code"}:
            raise ValueError("Claude product must be claude_chat or claude_code.")
        product_label = "Claude chat" if product == "claude_chat" else "Claude Code"
        period_choices = "rolling, daily, weekly, monthly"
    elif provider == "openai":
        print("Copy only values shown by OpenAI Usage/Analytics or Codex /status.")
        product = ask("Product (shared_agent_pool, chatgpt)", "shared_agent_pool").lower()
        if product not in {"shared_agent_pool", "chatgpt"}:
            raise ValueError("OpenAI product must be shared_agent_pool or chatgpt.")
        product_label = "Codex shared pool" if product == "shared_agent_pool" else "ChatGPT"
        period_choices = "rolling, daily, weekly, monthly, credits"
    else:
        raise ValueError("Provider must be openai or anthropic.")
    period = ask(f"Type ({period_choices})", "rolling").lower()
    if provider == "anthropic" and period == "credits":
        raise ValueError("Claude purchased credits are not supported by this manual source.")
    snapshot = {"provider": provider, "source_kind": "manual_cli", "product": product,
                "usage_kind": "purchased_credits" if period == "credits" else "allowance",
                "period_kind": period, "product_pool": ask("Pool label", product_label),
                "observed_at": dt.datetime.now(dt.timezone.utc).timestamp(), "availability": "current"}
    if period == "credits":
        snapshot["credit_balance"] = ask("Credit balance")
        snapshot["credit_unit"] = ask("Credit unit", "credits")
    else:
        snapshot["remaining_percent"] = ask("Percent remaining")
        reset = ask("Reset time in ISO format (blank if not shown)")
        if reset:
            snapshot["reset_at"] = dt.datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
    return snapshot


def send(url, token, snapshot):
    request = urllib.request.Request(url.rstrip("/") + "/api/usage/snapshots",
                                    data=json.dumps(snapshot).encode(), method="POST",
                                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error", str(exc))
        except (ValueError, AttributeError):
            detail = str(exc)
        raise RuntimeError(detail) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true", help="store a Dieter device token in Windows Credential Manager")
    parser.add_argument("--url", default=os.environ.get("DIETER_URL", DEFAULT_URL))
    args = parser.parse_args(argv)
    if args.setup:
        token = getpass.getpass("Paste the Dieter device token: ").strip()
        if not token.startswith("dtr_"):
            parser.error("That is not a Dieter device token.")
        save_token(token)
        print("Saved in Windows Credential Manager. Run this script again to report a reading.")
        return 0
    token = load_token()
    if not token:
        parser.error("No device token found. Run with --setup first.")
    result = send(args.url, token, build_snapshot())
    print(f"Saved reading {result['snapshot_id']} in Dieter.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
