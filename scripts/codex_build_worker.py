"""The Codex build worker: runs on his PC, builds for Dieter while Claude's plan is paused.
Standard library only. Docs: docs/codex_fallback_plan.md (Studio #72, step 3).

Every minute it checks in with Dieter ("I'm alive; anything for me?"). When a build is waiting it makes a fresh
worktree from origin/main in its own clone (never his working folder), runs `.github/scripts/dieter_chat.py fetch`,
then `codex exec` with docs/build_prompt.md, then sends the reply back. It never prints the conversation or Codex's
transcript; the log (codex-worker.log) holds build numbers and outcomes only.

Settings (environment): DIETER_BUILD_TOKEN (required), DIETER_URL, DIETER_REPO (owner/name),
DIETER_WORKER_HOME (default %LOCALAPPDATA%/Dieter), DIETER_CODEX_MINUTES (time limit per build, default 60).
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai").rstrip("/")
REPO = os.environ.get("DIETER_REPO", "DrEaston/agent_assistant")
HOME = Path(os.environ.get("DIETER_WORKER_HOME") or
            Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "Dieter")
CLONE = HOME / "codex-clone"
LOG = HOME / "codex-worker.log"
SCRIPT = ".github/scripts/dieter_chat.py"


def log(line):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def checkin():
    """The next build number waiting for Codex, or None."""
    req = urllib.request.Request(f"{DIETER}/chat/api/codex/checkin", method="POST", data=b"{}",
                                 headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        build = json.loads(r.read() or b"{}").get("build")
    return int(build) if build else None


def prompt_text(worktree):
    """docs/build_prompt.md after its '---' line (the same instructions Claude follows)."""
    text = (Path(worktree) / "docs" / "build_prompt.md").read_text(encoding="utf-8")
    return text.split("\n---\n", 1)[-1].strip()


def codex_exe():
    """Where Codex's command-line tool is: DIETER_CODEX, then `codex` on the PATH, then the one inside the Codex
    desktop app on Windows (its folder changes with every app update, so it's looked up each time)."""
    if os.environ.get("DIETER_CODEX"):
        return os.environ["DIETER_CODEX"]
    found = shutil.which("codex")
    if found:
        return found
    if sys.platform == "win32":
        try:
            folder = subprocess.run(["powershell", "-NoProfile", "-Command",
                                     "(Get-AppxPackage OpenAI.Codex).InstallLocation"],
                                    capture_output=True, text=True, timeout=30).stdout.strip()
            exe = Path(folder) / "app" / "resources" / "codex.exe"
            if folder and exe.exists():
                return str(exe)
        except Exception:
            pass
    return "codex"


def codex_command(worktree):
    # The worktree is the sandbox: it needs the network (git push, gh), so Codex runs without its own sandbox.
    return [codex_exe(), "exec", "--dangerously-bypass-approvals-and-sandbox", "-C", str(worktree), "-"]


def run(cmd, cwd, env=None, **kw):
    return subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, errors="replace", **kw)


def ensure_clone(runner=run):
    if not (CLONE / ".git").exists():
        CLONE.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", f"https://github.com/{REPO}.git", str(CLONE)], CLONE.parent)
    runner(["git", "fetch", "origin", "main"], CLONE)


def build(number, runner=run, token=None):
    """One build, start to finish. Returns a one-word outcome for the log."""
    token = token or os.environ["DIETER_BUILD_TOKEN"]
    ensure_clone(runner)
    worktree = HOME / f"codex-build-{number}"
    env = {**os.environ, "BUILD_ID": str(number), "DIETER_BUILD_TOKEN": token, "DIETER_URL": DIETER,
           "GITHUB_REPOSITORY": REPO}
    try:
        if runner(["git", "worktree", "add", "--detach", str(worktree), "origin/main"], CLONE).returncode != 0:
            return "no-worktree"
        if runner([sys.executable, SCRIPT, "fetch"], worktree, env).returncode != 0:
            return "fetch-failed"
        env["RUN_URL"] = ""
        minutes = float(os.environ.get("DIETER_CODEX_MINUTES") or 60)
        try:
            out = runner(codex_command(worktree), worktree, env, input=prompt_text(worktree), timeout=minutes * 60)
            tail = ((out.stdout or "") + (out.stderr or ""))[-3000:]
        except subprocess.TimeoutExpired:
            tail = ""
        reply_file = Path(worktree) / ".dieter-reply.json"
        if reply_file.exists():
            runner([sys.executable, SCRIPT, "reply"], worktree, env)
            return "replied"
        report_failure(number, tail, token)
        return "failed"
    finally:
        runner(["git", "worktree", "remove", "--force", str(worktree)], CLONE)
        shutil.rmtree(worktree, ignore_errors=True)


def report_failure(number, tail, token, post=None):
    """No reply file: tell Dieter. Codex's wording for a reached limit pauses only the Codex lane."""
    words = ("usage limit", "rate limit", "limit reached", "hit your limit", "plan limit")
    hit = any(w in tail.lower() for w in words)
    body = {"status": "failed", "run_url": "", "plan_limit": hit, "limit_reset": None,
            "reply": "Codex didn't finish this one"
                     + (" (the ChatGPT plan's limit was reached: Codex builds pause until it resets)" if hit
                        else " (it ran out of time or hit an error)")
                     + ". Nothing was merged. Send it again, or say what to change."}
    req = urllib.request.Request(f"{DIETER}/chat/api/builds/{int(number)}", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"X-Dieter-Build": token, "Content-Type": "application/json"})
    (post or urllib.request.urlopen)(req, timeout=30)


def loop_once():
    try:
        number = checkin()
    except Exception as exc:
        log(f"check-in failed: {type(exc).__name__}")
        return None
    if number:
        log(f"build {number}: started")
        try:
            outcome = build(number)
        except Exception as exc:
            outcome = f"error {type(exc).__name__}"
        log(f"build {number}: {outcome}")
    return number


def main():
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        sys.exit("DIETER_BUILD_TOKEN isn't set.")
    log("worker started")
    while True:
        if not loop_once():
            time.sleep(60)


if __name__ == "__main__":
    main()
