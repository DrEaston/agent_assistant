"""The claude-chat workflow's calls to Dieter (core/chat/builds.py). Standard library only.

fetch: mark the build as working and save the conversation to .dieter-chat.json (never printed).
reply: send .dieter-reply.json back as Dieter's reply in the conversation. With a pull request, first wait for its
tests (the `tests` check) so the reply can say whether they passed; a passing one goes in his For you list.
"""

import json
import os
import sys
import time
import urllib.request

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai").rstrip("/")
BUILD = os.environ.get("BUILD_ID", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "DrEaston/agent_assistant")
CHAT_FILE, REPLY_FILE = ".dieter-chat.json", ".dieter-reply.json"


def dieter(method, data=None):
    req = urllib.request.Request(f"{DIETER}/chat/api/builds/{BUILD}", method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def github(path):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}",
                                 headers={"Authorization": f"Bearer {os.environ.get('GH_TOKEN', '')}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def tests_result(number, wait_minutes=20):
    """'passed', 'failed', or '' (still running or unknown)."""
    deadline = time.time() + wait_minutes * 60
    while time.time() < deadline:
        try:
            sha = github(f"pulls/{int(number)}")["head"]["sha"]
            runs = [c for c in github(f"commits/{sha}/check-runs")["check_runs"] if c["name"] == "tests"]
            if runs and runs[0]["status"] == "completed":
                return "passed" if runs[0]["conclusion"] == "success" else "failed"
        except Exception as exc:
            print(f"Checking tests: {type(exc).__name__}")
        time.sleep(30)
    return ""


def fetch():
    if not BUILD.isdigit():
        sys.exit("The build number isn't a number.")
    data = dieter("GET")
    with open(CHAT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    dieter("POST", {"status": "working", "run_url": os.environ.get("RUN_URL", "")})
    print(f"Build {BUILD}: {len(data.get('conversation') or [])} messages read.")


def reply():
    run_url = os.environ.get("RUN_URL", "")
    try:
        with open(REPLY_FILE, encoding="utf-8") as f:
            out = json.load(f)
    except Exception:
        out = None
    if not isinstance(out, dict) or not str(out.get("reply") or "").strip():
        dieter("POST", {"status": "failed", "run_url": run_url,
                        "reply": "Claude Code didn't finish this one"
                                 + (" (it ran out of time or hit an error)" if os.environ.get("CLAUDE_OUTCOME") != "success" else "")
                                 + ". Nothing was merged. Send it again, or say what to change."})
        return
    text, number = str(out["reply"]).strip(), out.get("pull_request")
    passed = False
    if number:
        result = tests_result(number)
        passed = result == "passed"
        text += {"passed": f"\n\nTests passed. #{number} is in your For you list: say \"merge {number}\" when you want it.",
                 "failed": f"\n\nThe tests failed on #{number}. Say \"fix the tests on {number}\" and I'll sort it out.",
                 "": f"\n\nThe tests on #{number} are still running."}[result]
    dieter("POST", {"status": "replied", "reply": text, "pull_request": number, "run_url": run_url,
                    "title": out.get("title") or "", "what": out.get("what") or "", "tests_passed": passed})
    print(f"Build {BUILD}: replied" + (f", pull request #{number}" if number else "") + ".")


if __name__ == "__main__":
    {"fetch": fetch, "reply": reply}[sys.argv[1]]()
