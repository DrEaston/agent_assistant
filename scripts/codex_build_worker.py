"""The Codex build worker: runs on his PC, builds for Dieter while Claude's plan is paused.
Standard library only. Docs: docs/codex_fallback_plan.md (Studio #72, step 3).

Every minute it checks in with Dieter ("I'm alive; anything for me?"). When a build is waiting it makes a fresh
worktree from origin/main in its own clone (never his working folder), runs `.github/scripts/dieter_chat.py fetch`,
then `codex exec` with docs/build_prompt.md, then sends the reply back. It never prints the conversation or Codex's
transcript; the log (codex-worker.log) holds build numbers and outcomes only.

A build for a project that lives in one of his other repositories (Studio #76) runs the same way in its own clone of
that repository (one per repository, under the worker's folder), with Dieter's script and docs/build_prompt_repo.md
read from Dieter's clone. It uses the PC's own git and gh sign-in; the log never names the repository.

Settings (environment): DIETER_BUILD_TOKEN (required), DIETER_URL, DIETER_REPO (owner/name),
DIETER_WORKER_HOME (default %LOCALAPPDATA%/Dieter), DIETER_CODEX_MINUTES (time limit per build, default 60).

`--self-test` checks, without taking any build, that this PC can do one: Codex, git and gh run, gh is signed in, and
Dieter's repository is reachable. It prints and logs "self-test: ok" or the first thing that failed. While running,
the log says "alive" once an hour, so a quiet log means a quiet queue, not a dead worker.
"""

import json
import os
import re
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
OTHER_PROMPT = "docs/build_prompt_repo.md"  # the prompt for a build in one of his other repositories
REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def log(line):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def checkin():
    """(the next build number waiting for Codex or None, the repository it runs in: owner/repo, or "" for Dieter's
    own)."""
    req = urllib.request.Request(f"{DIETER}/chat/api/codex/checkin", method="POST", data=b"{}",
                                 headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        got = json.loads(r.read() or b"{}")
    return (int(got["build"]) if got.get("build") else None), str(got.get("repo") or "")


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


def ensure_clone(runner=run, repo=""):
    """The worker's own clone (Dieter's, or one per other repository) and the branch builds start from. Returns
    (clone folder, its default branch)."""
    clone = CLONE if not repo else HOME / "codex-repos" / repo.replace("/", "__")
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", f"https://github.com/{repo or REPO}.git", str(clone)], clone.parent)
    if not repo:
        runner(["git", "fetch", "origin", "main"], clone)
        return clone, "main"
    runner(["git", "fetch", "origin"], clone)
    runner(["git", "remote", "set-head", "origin", "-a"], clone)
    head = runner(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone)
    branch = (getattr(head, "stdout", "") or "").strip()
    return clone, branch if branch.startswith("origin/") else "origin/main"


def dieter_file(path, runner=run):
    """A file from Dieter's own clone at origin/main: another repository has no copy of Dieter's script or prompt."""
    return runner(["git", "show", f"origin/main:{path}"], CLONE).stdout or ""


def build(number, runner=run, token=None, repo=""):
    """One build, start to finish. Returns a one-word outcome for the log (never the repository's name)."""
    token = token or os.environ["DIETER_BUILD_TOKEN"]
    repo = repo or ""
    if repo and not REPO_NAME.match(repo):
        return "bad-repo"
    ensure_clone(runner)  # Dieter's clone: its script and prompts come from here
    clone, base = ensure_clone(runner, repo) if repo else (CLONE, "origin/main")
    worktree = HOME / f"codex-build-{number}"
    env = {**os.environ, "BUILD_ID": str(number), "DIETER_BUILD_TOKEN": token, "DIETER_URL": DIETER,
           "GITHUB_REPOSITORY": repo or REPO}
    script = SCRIPT
    try:
        if runner(["git", "worktree", "add", "--detach", str(worktree), base], clone).returncode != 0:
            return "no-worktree"
        if repo:
            script = str(HOME / f"dieter_chat-{number}.py")
            Path(script).write_text(dieter_file(SCRIPT, runner), encoding="utf-8")
            env["DIETER_TESTS_WAIT_MINUTES"] = "2"  # another repository may have no `tests` check
            token_out = runner(["gh", "auth", "token"], worktree)
            if token_out.returncode == 0 and (token_out.stdout or "").strip():
                env["GH_TOKEN"] = token_out.stdout.strip()
        if runner([sys.executable, script, "fetch"], worktree, env).returncode != 0:
            return "fetch-failed"
        env["RUN_URL"] = ""
        minutes = float(os.environ.get("DIETER_CODEX_MINUTES") or 60)
        try:
            prompt = prompt_text(worktree) if not repo else dieter_file(OTHER_PROMPT, runner).split("\n---\n", 1)[-1].strip()
            out = runner(codex_command(worktree), worktree, env, input=prompt, timeout=minutes * 60)
            tail = ((out.stdout or "") + (out.stderr or ""))[-3000:]
        except subprocess.TimeoutExpired:
            tail = ""
        reply_file = Path(worktree) / ".dieter-reply.json"
        if reply_file.exists():
            runner([sys.executable, script, "reply"], worktree, env)
            return "replied"
        report_failure(number, tail, token)
        return "failed"
    finally:
        runner(["git", "worktree", "remove", "--force", str(worktree)], clone)
        shutil.rmtree(worktree, ignore_errors=True)
        if repo:
            Path(script).unlink(missing_ok=True)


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
        number, repo = checkin()
    except Exception as exc:
        log(f"check-in failed: {type(exc).__name__}")
        return None
    if number:
        log(f"build {number}: started")
        try:
            outcome = build(number, repo=repo)
        except Exception as exc:
            outcome = f"error {type(exc).__name__}"
        log(f"build {number}: {outcome}")
    return number


def self_test(runner=run):
    """Can this PC run a Codex build? Returns "ok" or the first check that failed (never takes a build)."""
    checks = [("Codex", [codex_exe(), "--version"]), ("git", ["git", "--version"]), ("gh", ["gh", "--version"]),
              ("gh sign-in", ["gh", "auth", "status"]),
              ("Dieter's repository", ["git", "ls-remote", "--heads", f"https://github.com/{REPO}.git", "main"])]
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        return "failed: DIETER_BUILD_TOKEN isn't set"
    for name, cmd in checks:
        try:
            ok = runner(cmd, HOME, timeout=60).returncode == 0
        except Exception:
            ok = False
        if not ok:
            return f"failed: {name}"
    return "ok"


def main():
    if "--self-test" in sys.argv:
        HOME.mkdir(parents=True, exist_ok=True)
        result = self_test()
        log(f"self-test: {result}")
        print(f"self-test: {result}")
        sys.exit(0 if result == "ok" else 1)
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        sys.exit("DIETER_BUILD_TOKEN isn't set.")
    log("worker started")
    last_alive = time.time()
    while True:
        if not loop_once():
            time.sleep(60)
        if time.time() - last_alive >= 3600:
            log("alive")
            last_alive = time.time()


if __name__ == "__main__":
    main()
