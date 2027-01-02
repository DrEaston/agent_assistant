"""The Antigravity build worker: runs on his PC, claims unassigned or Antigravity Dieter builds via `agy`.
Standard library only. Mirrors `scripts/codex_build_worker.py` with quota-aware model routing.

Before claiming work, it reads `agy usage --json` and picks a model without spending paid AI credits:
- While Gemini's weekly and 5-hour remaining quota are at or above `DIETER_AGY_GEMINI_RESERVE` (default 35%),
  it uses `DIETER_AGY_GEMINI_MODEL` (default `gemini-4-neon-high`).
- When Gemini drops below that reserve, it routes background builds to the remaining `Claude and GPT models`
  subscription quota (`DIETER_AGY_FALLBACK_MODEL`, default `claude-sonnet-5-5-high`) while both 3P windows stay
  at or above `DIETER_AGY_FALLBACK_FLOOR` (default 15%).
- When both pools are below their floors (or `agy usage` cannot be read), it idles without claiming a build.
- Only a signed-in CLI with an available model may claim. Every invocation uses a private
  session with subscription overages disabled, including non-generating preflight commands.

Settings (environment): DIETER_BUILD_TOKEN (required), DIETER_URL, DIETER_REPO (owner/name),
DIETER_LOCAL_REPOS (JSON map of approved slug to checkout), DIETER_DEVICE_TOKEN (optional connector credential),
DIETER_WORKER_HOME (default %LOCALAPPDATA%/Dieter), DIETER_WORKER_GPU (1 on a GPU worker),
DIETER_AGY (path to agy binary), DIETER_AGY_MINUTES (time limit per build, default 60),
DIETER_AGY_GEMINI_MODEL, DIETER_AGY_FALLBACK_MODEL, DIETER_AGY_GEMINI_RESERVE, DIETER_AGY_FALLBACK_FLOOR,
DIETER_AGY_PREFER_FALLBACK (1 to prefer the Claude/GPT 3P pool first).
"""

from datetime import datetime
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai").rstrip("/")
REPO = os.environ.get("DIETER_REPO", "DrEaston/agent_assistant")
HOME = Path(os.environ.get("DIETER_WORKER_HOME") or
            Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "Dieter")
CLONE = HOME / "antigravity-clone"
LOG = HOME / "antigravity-worker.log"
INSTANCE_PORT = 47654  # localhost-only guard, separate from codex_build_worker (47653)
SCRIPT = ".github/scripts/dieter_chat.py"
OTHER_PROMPT = "docs/build_prompt_repo.md"
REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
LOCAL_REPO_ALLOWLIST = {"dieter-research", "calcium-explorer", "residency-study"}
LOCAL_REPO_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DEFAULT_GEMINI_MODEL = "gemini-4-neon-high"
DEFAULT_FALLBACK_MODEL = "claude-sonnet-5-5-high"
DEFAULT_GEMINI_RESERVE = 35.0
DEFAULT_FALLBACK_FLOOR = 15.0
MAX_INLINE_PROMPT_CHARS = 20000
POLL_SECONDS = 60


def log(line):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def single_instance_socket():
    """Own a localhost port for this process's lifetime, or return None when another Antigravity worker owns it."""
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", INSTANCE_PORT))
        guard.listen(1)
        return guard
    except OSError:
        guard.close()
        return None


def worker_id():
    return f"{socket.gethostname().lower()}/antigravity-1"


def build_marker():
    return HOME / "antigravity-worker-build-active"


def agy_exe():
    """Locate the Antigravity CLI (`agy`) binary."""
    if os.environ.get("DIETER_AGY"):
        return os.environ["DIETER_AGY"]
    found = shutil.which("agy")
    if found:
        return found
    if sys.platform == "win32":
        candidates = []
        if os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin" / "agy.exe")
        candidates.append(Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
    return "agy"


def local_repos():
    """Configured approved checkouts. Invalid values are ignored and never sent to Dieter."""
    try:
        configured = json.loads(os.environ.get("DIETER_LOCAL_REPOS") or "{}")
    except (TypeError, ValueError):
        configured = {}
    if not isinstance(configured, dict):
        return {}
    return {slug: Path(path) for slug, path in configured.items()
            if slug in LOCAL_REPO_ALLOWLIST and LOCAL_REPO_NAME.match(slug)
            and isinstance(path, str) and path}


def capabilities(model=""):
    reported = {
        "worker_id": worker_id(),
        "dieter_repo": True,
        "on_pc": True,
        "local_repos": sorted(local_repos()),
        "dieter_connector": bool(os.environ.get("DIETER_DEVICE_TOKEN")),
        "gpu": os.environ.get("DIETER_WORKER_GPU", "").strip().lower() in {"1", "true", "yes"},
        "attempts": True,
    }
    if model:
        reported["model"] = str(model)[:47] + " (configured)"
    return reported


def run(cmd, cwd, env=None, **kw):
    return subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, errors="replace", **kw)


# Only forward OS, toolchain and per-attempt worker variables. A denylist misses
# new API keys, ADC, gateway overrides and inherited provider settings.
_SYSTEM_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TMP", "TEMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "USERNAME", "USERDOMAIN",
    "LANG", "LC_ALL", "PSMODULEPATH", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
}
SESSION_SETTINGS = {"useG1Credits": False, "modelProvider": "", "artifactReviewPolicy": "always-proceed",
                    "allowNonWorkspaceAccess": False}
MAX_USAGE_AGE = 90


def system_env():
    return {k: v for k, v in os.environ.items() if k.upper() in _SYSTEM_ENV}


def agy_session():
    # Inline JSON avoids trusting a settings file writable by a previous build.
    return [agy_exe(), "--no-server", "--settings", json.dumps(SESSION_SETTINGS)]


def _timestamp(value):
    if type(value) in (int, float):
        stamp = float(value)
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("missing timezone")
        stamp = parsed.timestamp()
    if not math.isfinite(stamp):
        raise ValueError("invalid time")
    return stamp


def _fresh_until(source, now, expires):
    for key in ("as_of", "fetched_at", "updated_at", "timestamp"):
        if key in source:
            stamp = _timestamp(source[key])
            if stamp > now:
                raise ValueError("future reading")
            expires = min(expires, stamp + MAX_USAGE_AGE)
    return expires


def parse_usage(raw_text, *, started=None):
    """Only structured, complete remaining fractions can authorize a claim."""
    now = time.time()
    try:
        data = parse_agy_json(raw_text)
        if data.get("status") != "SUCCESS":
            return None
        command = data["command"]
        if command["name"] != "usage":
            return None
        quota = command["data"]
        groups = quota["groups"]
        if not isinstance(groups, list):
            return None
        expires = (now if started is None else started) + MAX_USAGE_AGE
        expires = _fresh_until(data, now, expires)
        expires = _fresh_until(quota, now, expires)
        pools = {}
        for group in groups:
            name = group["name"].strip().lower()
            key = {"gemini models": "gemini", "claude and gpt models": "3p"}.get(name)
            if not key:
                continue
            if key in pools or not isinstance(group["buckets"], list):
                return None
            expires = _fresh_until(group, now, expires)
            values = {}
            for bucket in group["buckets"]:
                window = bucket["window"].lower()
                fraction = bucket["remaining_fraction"]
                if (window not in {"weekly", "5h"} or window in values
                        or type(fraction) not in (float, int) or not 0 <= fraction <= 1):
                    return None
                expires = _fresh_until(bucket, now, expires)
                for field in ("reset_time", "reset_at", "resets_at"):
                    if field in bucket and bucket[field] not in (None, ""):
                        expires = min(expires, _timestamp(bucket[field]))
                values[window] = fraction * 100
            if set(values) != {"weekly", "5h"}:
                return None
            pools[key] = values
        if "gemini" not in pools or expires <= now:
            return None
        return {**pools, "expires": expires}
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError, RecursionError):
        return None


def _float_env(name, default):
    try:
        value = float(os.environ.get(name) or default)
        return value if math.isfinite(value) else default
    except ValueError:
        return float(default)


def model_company(model):
    if not isinstance(model, str) or len(model) > 47 or not re.fullmatch(r"[a-z]+-[a-z0-9][a-z0-9.-]*", model):
        return ""
    return {"gemini": "google", "claude": "anthropic", "gpt": "openai"}.get(model.partition("-")[0], "")


def select_model(usage, available):
    if not usage or usage.get("expires", 0) <= time.time():
        return None, "usage-unavailable"
    choices = [
        ("gemini", os.environ.get("DIETER_AGY_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
         max(DEFAULT_GEMINI_RESERVE, _float_env("DIETER_AGY_GEMINI_RESERVE", DEFAULT_GEMINI_RESERVE))),
        ("3p", os.environ.get("DIETER_AGY_FALLBACK_MODEL") or DEFAULT_FALLBACK_MODEL,
         max(DEFAULT_FALLBACK_FLOOR, _float_env("DIETER_AGY_FALLBACK_FLOOR", DEFAULT_FALLBACK_FLOOR))),
    ]
    if os.environ.get("DIETER_AGY_PREFER_FALLBACK", "").strip().lower() in {"1", "true", "yes"}:
        choices.reverse()
    reason = "quota-low"
    for pool, model, floor in choices:
        windows = usage.get(pool, {})
        if min(windows.get("weekly", -1), windows.get("5h", -1)) < floor:
            continue
        company = model_company(model)
        if model not in available or not company or (pool == "gemini") != (company == "google"):
            reason = "model-unavailable"
            continue
        return model, pool
    return None, reason


def preflight(runner=run):
    """Check sign-in and model access without a turn. Fetch quota last, immediately before claim."""
    def probe_cli(*args):
        return runner([*agy_session(), *args], HOME, env=system_env(), timeout=45, stdin=subprocess.DEVNULL)

    try:
        auth = probe_cli("login", "--status")
        if auth.returncode:
            if auth.returncode == 1 and "not signed in" in (auth.stdout + auth.stderr).lower():
                return None, "sign-in-required"
            return None, "sign-in-unverified"
        models = probe_cli("models")
        if models.returncode:
            return None, "model-unavailable"
        available = set(re.findall(r"[a-zA-Z0-9_.-]+", models.stdout))
        started = time.time()
        result = probe_cli("usage", "--json")
        usage = parse_usage(result.stdout, started=started) if not result.returncode else None
        return select_model(usage, available)
    except FileNotFoundError:
        return None, "cli-missing"
    except (OSError, subprocess.SubprocessError):
        return None, "cli-unavailable"


def report_idle(reason):
    """A separate endpoint keeps older servers from treating a hold as a claim."""
    req = urllib.request.Request(
        f"{DIETER}/chat/api/runners/antigravity/heartbeat",
        data=json.dumps({"reason": reason}).encode(),
        headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"], "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15):
        pass


def checkin(model=""):
    """Ask Dieter for the next build claimable by Antigravity."""
    body = json.dumps(capabilities(model)).encode()
    req = urllib.request.Request(
        f"{DIETER}/chat/api/runners/antigravity/claim",
        method="POST",
        data=body,
        headers={
            "X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        got = json.loads(response.read() or b"{}")
    return (
        int(got["build"]) if got.get("build") else None,
        str(got.get("repo") or ""),
        str(got.get("local_repo") or ""),
        str(got.get("attempt") or "")[:100],
    )


def identity_headers(token, worker=None, attempt=""):
    headers = {
        "X-Dieter-Build": token,
        "Content-Type": "application/json",
        "X-Dieter-Worker": worker or worker_id(),
    }
    if attempt:
        headers["X-Dieter-Attempt"] = attempt
    return headers


def build_api(number, token, suffix="", body=None, worker=None, attempt=""):
    if body is not None:
        body = {**body, "worker_id": worker or worker_id()}
        if attempt:
            body["attempt"] = attempt
    request = urllib.request.Request(
        f"{DIETER}/chat/api/builds/{int(number)}{suffix}",
        data=None if body is None else json.dumps(body).encode(),
        headers=identity_headers(token, worker, attempt),
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def lost_answer(exc):
    return isinstance(exc, urllib.error.HTTPError) and exc.code == 409


def heartbeat(number, token, stop, every=60, post=None, worker=None, attempt="", lost=None):
    """Keep the build lease fresh once a minute and signal `lost` if Dieter takes back or stops the build."""
    post = post or (lambda: build_api(number, token, body={"status": "working"}, worker=worker, attempt=attempt))
    while not stop.wait(every):
        try:
            answer = post()
        except Exception as exc:
            if lost_answer(exc):
                if lost is not None:
                    lost.set()
                return
            continue
        if isinstance(answer, dict) and answer.get("status") == "stopped":
            if lost is not None:
                lost.set()
            return


def kill_when(lost, child, done):
    while not done.is_set():
        if lost is not None and lost.wait(1):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
            return
        if lost is None:
            done.wait(1)


def run_watched(cmd, cwd, env=None, timeout=None, lost=None):
    with subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    ) as child:
        done = threading.Event()
        threading.Thread(target=kill_when, args=(lost, child, done), daemon=True).start()
        try:
            out, err = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        finally:
            done.set()
        return subprocess.CompletedProcess(cmd, child.returncode, out, err)


def ensure_clone(runner=run, repo=""):
    repos = HOME / "antigravity-repos"
    clone = CLONE if not repo else repos / repo.replace("/", "__")
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", f"https://github.com/{repo or REPO}.git", str(clone)], clone.parent)
    if not repo:
        runner(["git", "fetch", "origin", "main"], clone)
        # Keep local `main` aligned with `origin/main` so branching from `main` never starts from a stale ref.
        runner(["git", "reset", "--hard", "origin/main"], clone)
        return clone, "main"
    runner(["git", "fetch", "origin"], clone)
    runner(["git", "remote", "set-head", "origin", "-a"], clone)
    head = runner(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone)
    branch = (getattr(head, "stdout", "") or "").strip()
    return clone, branch if branch.startswith("origin/") else "origin/main"


def dieter_file(path, runner=run, clone=None):
    return runner(["git", "show", f"origin/main:{path}"], clone or CLONE).stdout or ""


def prompt_text(worktree):
    text = (Path(worktree) / "docs" / "build_prompt.md").read_text(encoding="utf-8")
    return text.split("\n---\n", 1)[-1].strip()


def agy_command(prompt, model, minutes):
    timeout_minutes = max(1, int(round(minutes)))
    return [
        *agy_session(),
        "-p",
        prompt,
        "--model",
        model,
        "--sandbox",
        "--disable-slash-commands",
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout_minutes}m",
    ]


def parse_agy_json(stdout_text):
    """Require one CLI object with unambiguous fields, including nested quota buckets."""
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Repeated CLI field")
        return fields

    try:
        result = json.loads(stdout_text, object_pairs_hook=unique_fields)
    except (TypeError, ValueError, RecursionError):
        return {}
    return result if isinstance(result, dict) else {}


def observed_model(result):
    """Only accept an unambiguous CLI model ID. Missing evidence cannot clear review."""
    ids = [result[k] for k in ("model_id", "model") if k in result]
    if ids and all(m == ids[0] and model_company(m) for m in ids):
        return ids[0]
    return ""


def token_usage_payload(result_json, requested, outcome, started_at, ended_at=None):
    usage = result_json.get("usage")
    model = observed_model(result_json)
    provider = model_company(model) or "unknown"
    payload = {
        "provider": provider,
        "runner": "antigravity_local",
        "session_id": str((result_json or {}).get("conversation_id") or "")[:100],
        "source_kind": "agy_cli_json",
        "availability": "current" if isinstance(usage, dict) and usage else "unavailable",
        "model": model,
        "requested_model": requested,
        "started_at": started_at,
        "ended_at": ended_at or time.time(),
        "outcome": outcome,
    }
    payload["duration_seconds"] = max(0, payload["ended_at"] - started_at)
    if isinstance(usage, dict) and usage:
        mapping = {
            "input_tokens": "input_tokens",
            "cache_read_tokens": "cached_input_tokens",
            "output_tokens": "output_tokens",
            "thinking_tokens": "reasoning_tokens",
        }
        for source, target in mapping.items():
            value = usage.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                payload[target] = value
    else:
        payload["unavailable_reason"] = "agy CLI supplied no token counters"
    return payload


# Installed as a standalone script. Keep this filter in sync across both PC workers.
MODEL_UNSUPPORTED_RE = re.compile(
    r"\b(?:unsupported model|model[_ -]not[_ -]supported|model\b[^\n]{0,160}?\bis (?:not supported|unsupported))\b",
    re.IGNORECASE)


def strip_echoed_prompt(output, prompt=""):
    """Remove CLI echoes before taking the tail, including truncated build instructions."""
    output = (output or "").replace("\r\n", "\n")
    if prompt:
        prompt = prompt.replace("\r\n", "\n")
        output = output.replace(prompt, "").replace(json.dumps(prompt)[1:-1], "")
    return "\n".join(line for line in output.splitlines()
                     if not ("usage limit" in line.lower() and "hard run cap" in line.lower()))


def classify_failure(tail):
    words = ("usage limit", "rate limit", "limit reached", "hit your limit", "plan limit",
             "quota exceeded", "quota exhausted", "insufficient quota", "resource_exhausted")
    tail = strip_echoed_prompt(tail)
    unsupported = MODEL_UNSUPPORTED_RE.search(tail)
    return bool(unsupported), not unsupported and any(w in tail.lower() for w in words)


def report_failure(number, tail, token, post=None, worker=None, attempt="", runner_model="",
                   reason="", exit_code=None, exception_type=""):
    unsupported, hit = classify_failure(tail)
    if unsupported:
        reason = "nonzero_exit"
    body = {
        "status": "failed",
        "run_url": "",
        "plan_limit": hit,
        "limit_reset": None,
        "reply": "Antigravity stopped before it could confirm the result.",
        "worker_id": worker or worker_id(),
        "failure": {
            "reason": reason or ("provider_quota" if hit else
                                 ("nonzero_exit" if exit_code is not None else "unknown")),
            "phase": "agent",
            "exit_code": exit_code,
            "exception_type": exception_type,
            "stderr_excerpt": "",  # CLI output can include private prompts and tool results.
            "recovery_disposition": "retry_scheduled" if hit else "intervention_required",
        },
    }
    if hit:
        body["reply"] = "Antigravity reached its subscription limit. Dieter will requeue this build."
    if unsupported:
        body["reply"] = ("The configured model isn't supported. Check the worker model setting and, for Codex, "
                         "~/.codex/config.toml and retry the build.")
    if attempt:
        body["attempt"] = attempt
    if runner_model:
        body["runner_model"] = runner_model
    req = urllib.request.Request(
        f"{DIETER}/chat/api/builds/{int(number)}",
        method="POST",
        data=json.dumps(body).encode(),
        headers=identity_headers(token, worker, attempt),
    )
    (post or urllib.request.urlopen)(req, timeout=30)


def build(number, model, pool="gemini", runner=run, token=None, repo="", local_repo="", attempt=""):
    """Run one Dieter build in an isolated git worktree using `agy -p`."""
    token = token or os.environ["DIETER_BUILD_TOKEN"]
    repo = repo or ""
    if repo and not REPO_NAME.match(repo):
        return "bad-repo"
    configured = local_repos()
    if local_repo and local_repo not in configured:
        return "bad-local-repo"
    if repo and local_repo:
        return "bad-repo"

    dieter_clone, _ = ensure_clone(runner)
    me = worker_id()
    if local_repo:
        clone = configured[local_repo].resolve()
        if not (clone / ".git").exists():
            return "missing-local-repo"
        if runner(["git", "fetch", "origin"], clone).returncode != 0:
            return "local-fetch-failed"
        head = runner(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone)
        base = (head.stdout or "").strip()
        if not base.startswith("origin/"):
            return "no-default-branch"
    else:
        clone, base = ensure_clone(runner, repo) if repo else (dieter_clone, "origin/main")

    worktree = HOME / f"antigravity-build-{number}"
    env = {
        **system_env(),
        "BUILD_ID": str(number),
        "DIETER_BUILD_TOKEN": token,
        "DIETER_URL": DIETER,
        "GITHUB_REPOSITORY": repo or REPO,
        "DIETER_WORKER_ID": me,
        "DIETER_RUNNER_MODEL_CONFIGURED": model,
        "DIETER_RUNNER_PROVIDER": "antigravity",
    }
    if os.environ.get("DIETER_DEVICE_TOKEN"):
        env["DIETER_DEVICE_TOKEN"] = os.environ["DIETER_DEVICE_TOKEN"]
    if attempt:
        env["DIETER_ATTEMPT"] = attempt

    script = SCRIPT
    prompt_overflow = None
    HOME.mkdir(parents=True, exist_ok=True)
    marker = build_marker()
    marker.write_text(str(number), encoding="ascii")
    stop_beat, lost = threading.Event(), threading.Event()
    threading.Thread(
        target=heartbeat,
        args=(number, token, stop_beat),
        kwargs={"worker": me, "attempt": attempt, "lost": lost},
        daemon=True,
    ).start()

    try:
        if runner(["git", "worktree", "add", "--detach", str(worktree), base], clone).returncode != 0:
            return "no-worktree"
        if local_repo:
            if runner(["git", "switch", "-C", f"antigravity/{number}-work"], worktree).returncode != 0:
                return "no-feature-branch"
            script = str(HOME / f"dieter_chat-agy-{number}.py")
            Path(script).write_text(dieter_file(SCRIPT, runner, dieter_clone), encoding="utf-8")
            env["DIETER_LOCAL_REPO"] = local_repo
            env["DIETER_TESTS_WAIT_MINUTES"] = "2"
        elif repo:
            script = str(HOME / f"dieter_chat-agy-{number}.py")
            Path(script).write_text(dieter_file(SCRIPT, runner, dieter_clone), encoding="utf-8")
            env["DIETER_TESTS_WAIT_MINUTES"] = "2"

        token_out = runner(["gh", "auth", "token"], worktree)
        if token_out.returncode == 0 and (token_out.stdout or "").strip():
            env["GH_TOKEN"] = token_out.stdout.strip()
        if runner([sys.executable, script, "fetch"], worktree, env).returncode != 0:
            return "fetch-failed"

        env["RUN_URL"] = ""
        minutes = _float_env("DIETER_AGY_MINUTES", 60.0)
        base_prompt = (
            prompt_text(worktree)
            if not (repo or local_repo)
            else dieter_file(OTHER_PROMPT, runner, dieter_clone).split("\n---\n", 1)[-1].strip()
        )
        full_prompt = (
            f"You are running as Antigravity (model: {model}) on the PC build worker for Dieter build #{number}. "
            "Use a standalone Built by: Antigravity line in the PR body even on a fallback model. "
            "Where independent review is required, leave the PR held for a fresh review of the current head. "
            "Exclude Antigravity and every actual builder company. Unknown model identity blocks clearance. "
            "Follow every instruction below (branch, tests, PR, CI, merge rules, and writing .dieter-reply.json).\n\n"
            + base_prompt
        )
        if len(full_prompt) > MAX_INLINE_PROMPT_CHARS:
            prompt_overflow = HOME / f"antigravity-prompt-{number}.md"
            prompt_overflow.write_text(full_prompt, encoding="utf-8")
            cli_prompt = f"Read and follow every build instruction in {prompt_overflow}."
        else:
            cli_prompt = full_prompt

        started_at = time.time()
        result_json = {}
        exit_code = None
        try:
            cmd = agy_command(cli_prompt, model, minutes)
            if runner is run:
                out = run_watched(cmd, worktree, env, timeout=minutes * 60 + 60, lost=lost)
            else:
                out = runner(cmd, worktree, env, timeout=minutes * 60 + 60)
            exit_code = getattr(out, "returncode", None)
            result_json = parse_agy_json(getattr(out, "stdout", "") or "")
            error_text = str(result_json.get("error") or "")
            # A response discussing rate limits is not itself a provider limit.
            error_output = result_json.get("response") if result_json.get("status") == "ERROR" else ""
            output = "\n".join((out.stderr or "", error_text, str(error_output or ""),
                                "" if result_json else out.stdout or ""))
            tail = strip_echoed_prompt(output, full_prompt)[-3000:]
        except subprocess.TimeoutExpired:
            if lost.is_set():
                return "lease-lost"
            report_failure(number, "", token, worker=me, attempt=attempt, runner_model="not reported",
                           reason="worker_timeout", exception_type="TimeoutExpired")
            return "failed"
        except (OSError, RuntimeError) as exc:
            if lost.is_set():
                return "lease-lost"
            report_failure(number, "", token, worker=me, attempt=attempt, runner_model="not reported",
                           exception_type=type(exc).__name__)
            return "failed"

        if lost.is_set():
            return "lease-lost"

        reply_file = Path(worktree) / ".dieter-reply.json"
        actual = observed_model(result_json)
        log(f"build {number}: requested {model}, observed {actual or 'unknown'}")
        succeeded = exit_code == 0 and result_json.get("status") == "SUCCESS" and not error_text
        outcome_label = "completed" if succeeded and reply_file.exists() else "failed"
        try:
            payload = token_usage_payload(result_json, model, outcome_label, started_at)
            build_api(number, token, "/token-usage", payload, worker=me, attempt=attempt)
        except Exception:
            pass

        if lost.is_set():
            return "lease-lost"
        if outcome_label == "completed":
            reply_env = {**env, "DIETER_RUNNER_MODEL": actual or "not reported"}
            reply = runner([sys.executable, script, "reply"], worktree, reply_env)
            if reply.returncode != 0:
                time.sleep(5)
                if lost.is_set():
                    return "lease-lost"
                reply = runner([sys.executable, script, "reply"], worktree, reply_env)
            return "replied" if reply.returncode == 0 else "reply-failed"

        report_failure(number, tail, token, worker=me, attempt=attempt,
                       runner_model=actual or "not reported", exit_code=exit_code)
        return "failed"
    finally:
        marker.unlink(missing_ok=True)
        stop_beat.set()
        runner(["git", "worktree", "remove", "--force", str(worktree)], clone)
        shutil.rmtree(worktree, ignore_errors=True)
        if repo or local_repo:
            Path(script).unlink(missing_ok=True)
        if prompt_overflow is not None:
            prompt_overflow.unlink(missing_ok=True)


def probe():
    """`--probe`: prove this worker can reach Dieter on the Antigravity runner path without claiming a build."""
    headers = {"X-Dieter-Build": os.environ.get("DIETER_BUILD_TOKEN", ""), "Content-Type": "application/json"}
    req = urllib.request.Request(f"{DIETER}/chat/api/runners/antigravity/probe", method="POST",
                                 data=b"{}", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as response:
        got = json.loads(response.read() or b"{}")
    if not got.get("ok"):
        return False
    if got.get("dry_run_claim") is not True:
        return False
    req = urllib.request.Request(
        f"{DIETER}/chat/api/runners/antigravity/claim",
        method="POST",
        data=json.dumps(capabilities()).encode(),
        headers={**headers, "X-Dieter-Dry-Run": "1"},
    )
    with urllib.request.urlopen(req, timeout=60) as response:
        claimed = json.loads(response.read() or b"{}")
    return claimed.get("dry_run") is True and not claimed.get("build")


def self_test(runner=run):
    """Verify agy, sign-in, quota reading, git, gh, repo access, and DIETER_BUILD_TOKEN without taking a build."""
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        return "failed: DIETER_BUILD_TOKEN isn't set"
    model, pool = preflight(runner)
    if not model and pool != "quota-low":
        return f"failed: {pool}"
    checks = [
        ("git", ["git", "--version"]),
        ("gh", ["gh", "--version"]),
        ("gh sign-in", ["gh", "auth", "status"]),
        ("Dieter's repository", ["git", "ls-remote", "--heads", f"https://github.com/{REPO}.git", "main"]),
    ]
    for name, cmd in checks:
        try:
            ok = runner(cmd, HOME, timeout=60).returncode == 0
        except Exception:
            ok = False
        if not ok:
            return f"failed: {name}"
    if model:
        return f"ok (selected {model} [{pool}])"
    return f"ok (idle: {pool})"


_LAST_QUOTA_NOTE = {"state": ""}


def loop_once(check=preflight):
    """Check quota, pick a model (Gemini or Claude/GPT 3P fallback), and claim/run at most one build."""
    model, pool = check()
    if not model:
        if _LAST_QUOTA_NOTE["state"] != pool:
            log(f"preflight: skipping claim ({pool})")
            _LAST_QUOTA_NOTE["state"] = pool
        try:
            report_idle(pool)
        except (OSError, ValueError, KeyError):
            # Stay idle even if Studio is unreachable. Retry on the next poll.
            pass
        return None
    _LAST_QUOTA_NOTE["state"] = ""
    try:
        number, repo, local_repo, attempt = checkin(model=model)
    except Exception as exc:
        log(f"check-in failed: {type(exc).__name__}")
        return None
    if not number:
        return None
    log(f"build {number}: started ({model} [{pool}])")
    try:
        outcome = build(number, model=model, pool=pool, repo=repo, local_repo=local_repo, attempt=attempt)
    except Exception as exc:
        outcome = f"error {type(exc).__name__}"
    log(f"build {number}: {outcome} ({model} [{pool}])")
    return number if outcome == "replied" else None


def main():
    if "--probe" in sys.argv:
        try:
            ok = probe()
        except Exception as exc:
            ok = False
            print(f"probe: {type(exc).__name__}")
        sys.exit(0 if ok else 1)
    if "--preflight" in sys.argv:
        # No Dieter token, claim, log writes or model turn needed for installation checks.
        model, reason = preflight()
        print("preflight:", "ready" if model else reason)
        sys.exit(0 if model or reason == "quota-low" else 1)
    if "--self-test" in sys.argv:
        HOME.mkdir(parents=True, exist_ok=True)
        result = self_test()
        log(f"self-test: {result}")
        print(f"self-test: {result}")
        sys.exit(0 if result.startswith("ok") else 1)
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        sys.exit("DIETER_BUILD_TOKEN isn't set.")
    instance_guard = single_instance_socket()
    if instance_guard is None:
        log("antigravity worker already running; stopped duplicate")
        return
    if "--once" in sys.argv:
        loop_once()
        return
    log("antigravity worker started (1 slot)")
    last_alive = time.time()
    while True:
        if not loop_once():
            time.sleep(POLL_SECONDS)
        if time.time() - last_alive >= 3600:
            log("alive")
            last_alive = time.time()


if __name__ == "__main__":
    main()
