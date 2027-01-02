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
DIETER_LOCAL_REPOS (JSON map of approved slug to checkout), DIETER_DEVICE_TOKEN (optional connector credential),
DIETER_WORKER_HOME (default %LOCALAPPDATA%/Dieter), DIETER_WORKER_GPU (1 on a GPU worker),
DIETER_CODEX_MINUTES (time limit per build, default 60), DIETER_CODEX_SLOTS (1 or 2, default 1).
DIETER_HEARTBEAT_SECONDS controls active-build stop/lease polling (default 15); it does not add idle polling.

Slots (Studio #175, docs/pc_codex_slots_plan.md): with DIETER_CODEX_SLOTS=2 one worker process runs two slot loops side
by side. Each slot checks in as `<pc>/slot-<n>` with its own clone (codex-clone-slot-<n>), active-build marker and
worker id on every call for its build, so two builds never share a clone, a worktree or a lease. Dieter decides how
many slots may work (its slots setting and the Codex allowance); with one slot the worker behaves exactly as before.

Updates (Studio #192, #200): between builds the worker installs origin/main's version of this file and restarts, and it
follows Studio's slots setting, which every check-in returns: when the setting differs from the slots it runs, it saves
the setting (codex-worker-slots, which wins over DIETER_CODEX_SLOTS) and restarts. A new file replaces the old one only
after it has reached Dieter (`--probe`); otherwise the old one keeps running. With two slots and an update waiting, the
slots take no new builds until both are free, so a busy queue can't keep the worker from ever updating. Nothing ever
cuts a build off: updates only happen with no build running.

`--self-test` checks, without taking any build, that this PC can do one: Codex, git and gh run, gh is signed in, and
Dieter's repository is reachable. It prints and logs "self-test: ok" or the first thing that failed. While running,
the log says "alive" once an hour, so a quiet log means a quiet queue, not a dead worker.
"""

import functools
import hashlib
import json
import os
import queue
import re
import signal
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai").rstrip("/")
REPO = os.environ.get("DIETER_REPO", "DrEaston/agent_assistant")
HOME = Path(os.environ.get("DIETER_WORKER_HOME") or
            Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "Dieter")
CLONE = HOME / "codex-clone"
LOG = HOME / "codex-worker.log"
INSTANCE_PORT = 47653  # localhost-only guard; a listening socket lives for the worker process's lifetime
SCRIPT = ".github/scripts/dieter_chat.py"
OTHER_PROMPT = "docs/build_prompt_repo.md"  # the prompt for a build in one of his other repositories
REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
LOCAL_REPO_ALLOWLIST = {"dieter-research", "calcium-explorer", "residency-study"}
USAGE_EVERY = 15 * 60  # seconds between idle usage readings
SELF_UPDATE_EVERY = 60 * 60
MAX_SLOTS = 2  # the server's ceiling too (core/chat/builds.py CODEX_SLOTS_MAX)
LOCAL_REPO_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SLOTS_FILE_NAME = "codex-worker-slots"  # Studio's slots setting, saved by the worker itself (Studio #200)
RAW_WORKER = f"https://raw.githubusercontent.com/{REPO}/main/scripts/codex_build_worker.py"
PROBE_SECONDS = 180  # how long a new worker file has to reach Dieter before the old one stays (Studio #200)
DRAINING = threading.Event()  # an update waits: slots take no new builds until every build is done
WANTED = {"slots": None}  # the slots setting from the last check-in
REJECTED = set()  # sha256 of worker files that failed their probe or their check-ins; not tried again (Studio #249)
REJECTED_FILE_NAME = "codex-worker-rejected"  # the same list, kept on disk so a restart doesn't forget it
TRIAL_FILE_NAME = "codex-worker-trial"  # a just-installed worker file, on trial until its first good check-in
ROLLBACK_AFTER = 5 * 60  # seconds of failing check-ins after an update before going back to .prev (Studio #249)
ROLLBACK_FAILURES = 3  # ...and at least this many failures in a row
CHECKINS = {"failures": 0, "first_failure": 0.0}
CHECKIN_LOCK = threading.Lock()


def log(line):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def single_instance_socket():
    """Own a localhost port for this process's lifetime, or return None when another worker owns it."""
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", INSTANCE_PORT))
        guard.listen(1)
        return guard
    except OSError:
        guard.close()
        return None


def slot_count():
    """Studio's slots setting as last saved by this worker, else DIETER_CODEX_SLOTS; 1 or 2, anything else means 1."""
    try:
        saved = (HOME / SLOTS_FILE_NAME).read_text(encoding="utf-8").strip()
    except OSError:
        saved = ""
    try:
        count = int(saved or os.environ.get("DIETER_CODEX_SLOTS") or 1)
    except ValueError:
        count = 1
    return max(1, min(MAX_SLOTS, count))


def note_slots_setting(value):
    """Remember the slots setting a check-in returned (None when Dieter didn't send one)."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return
    WANTED["slots"] = max(1, min(MAX_SLOTS, value))


def slots_change():
    """The slot count Studio wants, when it differs from what this worker runs; else None."""
    wanted = WANTED["slots"]
    return wanted if wanted and wanted != slot_count() else None


def worker_id(slot=None):
    """The PC's name, or `<pc>/slot-<n>` for one slot of a PC that runs slots."""
    host = socket.gethostname().lower()
    return host if slot is None else f"{host}/slot-{int(slot)}"


def slot_clone(slot=None):
    """Dieter's clone for this slot: each slot has its own, so two fetches never fight over one clone's lock."""
    return CLONE if slot is None else HOME / f"codex-clone-slot-{int(slot)}"


def build_marker(slot=None):
    return HOME / ("codex-worker-build-active" if slot is None else f"codex-worker-build-active-slot-{int(slot)}")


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


_GPU_CACHE = {"found": False, "checked": None}


def _gpu_retry_seconds():
    try:
        return max(0.0, float(os.environ.get("DIETER_GPU_RETRY_SECONDS", "300")))
    except ValueError:
        return 300.0


def _nvidia_smi_candidates():
    """nvidia-smi on PATH first, then the standard Windows install places (a Scheduled Task often lacks them)."""
    found = shutil.which("nvidia-smi")
    candidates = [found] if found else []
    if os.name == "nt" or os.environ.get("SystemRoot"):
        root = os.environ.get("SystemRoot") or r"C:\Windows"
        program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
        for path in (Path(root) / "System32" / "nvidia-smi.exe",
                     Path(program_files) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"):
            if str(path) not in candidates and path.is_file():
                candidates.append(str(path))
    return candidates or ["nvidia-smi"]


def _run_nvidia_probe():
    for exe in _nvidia_smi_candidates():
        try:
            result = subprocess.run(
                [exe, "-L"], capture_output=True, text=True, errors="replace",
                timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and any(
                line.strip().startswith("GPU ") for line in result.stdout.splitlines()):
            return True
    return False


def _probe_nvidia():
    """A GPU found is remembered; a miss is retried after DIETER_GPU_RETRY_SECONDS (default 300), so a slow
    boot or a driver still starting never turns GPU builds off for the life of the worker."""
    if _GPU_CACHE["found"]:
        return True
    now = time.monotonic()
    checked = _GPU_CACHE["checked"]
    if checked is not None and now - checked < _gpu_retry_seconds():
        return False
    _GPU_CACHE["checked"] = now
    _GPU_CACHE["found"] = _run_nvidia_probe()
    return _GPU_CACHE["found"]


def _clear_gpu_cache():
    _GPU_CACHE.update(found=False, checked=None)


_probe_nvidia.cache_clear = _clear_gpu_cache


def _detect_gpu():
    override = os.environ.get("DIETER_WORKER_GPU", "").strip().lower()
    return override in {"1", "true", "yes"} if override else _probe_nvidia()


def capabilities(slot=None):
    reported = {"worker_id": worker_id(slot), "dieter_repo": True, "local_repos": sorted(local_repos()),
                "dieter_connector": bool(os.environ.get("DIETER_DEVICE_TOKEN")),
                "gpu": _detect_gpu(),
                "attempts": True}  # sends this attempt's token on every call and stops when refused (Studio #180)
    if slot is not None:
        reported["slots"] = slot_count()
    return reported


WORKER_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def attempt_marker(number, attempt):
    return {"build": number, "attempt_hash": hashlib.sha256(attempt.encode()).hexdigest(),
            "version": WORKER_VERSION}


def checkin(slot=None):
    """(the next build number waiting for Codex or None, the repository it runs in: owner/repo, or "" for Dieter's
    own, the approved local checkout or "", this attempt's token or "")."""
    # Each slot checks in only between builds. A marker surviving cleanup is restart evidence.
    marker = build_marker(slot)
    caps = capabilities(slot)
    if marker.exists():
        try:
            prior = json.loads(marker.read_text(encoding="ascii"))
            if isinstance(prior, dict) and prior.get("version"):
                caps["interrupted"] = {"build": prior.get("build"), "attempt_hash": prior.get("attempt_hash"),
                                       "changed": prior["version"] != WORKER_VERSION}
        except (OSError, ValueError):
            pass
    body = json.dumps(caps).encode()
    req = urllib.request.Request(f"{DIETER}/chat/api/runners/codex/claim", method="POST", data=body,
                                 headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        got = json.loads(r.read() or b"{}")
    if "interrupted" in caps:
        marker.unlink(missing_ok=True)
    note_slots_setting(got.get("slots_setting"))
    return (int(got["build"]) if got.get("build") else None), str(got.get("repo") or ""), \
        str(got.get("local_repo") or ""), str(got.get("attempt") or "")[:100]


MODEL_LINE = re.compile(r"^\s*model:\s*([A-Za-z0-9][A-Za-z0-9._:/-]{0,59})\s*$", re.MULTILINE)
CONFIG_MODEL = re.compile(r"""^\s*model\s*=\s*["']([^"'\n]{1,60})["']""")
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,59}$")


def observed_model(header=""):
    """The model Codex says it is running (Studio #215): the "model:" line in the header `codex exec` prints on
    stderr before the session starts. Only the block between the header's first two "--------" lines (within its
    first 30 lines) is read, so nothing the agent itself writes later can pass for it. "" when there's no header."""
    lines = []
    rules = 0
    for line in (header or "").splitlines()[:30]:
        if line.strip().startswith("--------"):
            rules += 1
            if rules == 2:
                break
            continue
        if rules == 1:
            lines.append(line)
    if rules < 2:
        return ""
    found = MODEL_LINE.search("\n".join(lines))
    return found.group(1) if found else ""


def event_model(value):
    """A model name from an App Server message (thread/start's result, token usage or thread events), or ""."""
    if not isinstance(value, dict):
        return ""
    for holder in (value, value.get("thread") if isinstance(value.get("thread"), dict) else {}):
        model = holder.get("model")
        if isinstance(model, str) and MODEL_NAME.match(model.strip()):
            return model.strip()
    return ""


def configured_model():
    """The top-level `model = "..."` in Codex's config.toml: what Codex is set to use, not proof of what ran.
    Dieter shows it marked "(configured)". "" when unset."""
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        lines = config.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.strip().startswith("["):
            break  # only the top-level setting, not a profile's
        found = CONFIG_MODEL.match(line)
        if found:
            return found.group(1).strip()
    return ""


def runner_model_env(observed):
    """What the reply step is told (Studio #215): the observed model, and the configured one kept apart."""
    env = {}
    if observed:
        env["DIETER_RUNNER_MODEL"] = observed
    configured = configured_model()
    if configured:
        env["DIETER_RUNNER_MODEL_CONFIGURED"] = configured
    return env


def failure_model(observed):
    """The model to record on a failed build: observed, else configured and marked, else ""."""
    if observed:
        return observed
    configured = configured_model()
    return (configured[:47] + " (configured)") if configured else ""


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


ACADEMY_REVIEW_TOOLS = ("academy_campaign_read", "academy_quest_review_queue",
                        "academy_quest_review", "academy_quest_propose")


def academy_options(env):
    """Give this Dieter process a small, fresh MCP catalog without changing installed app permissions."""
    if (env.get("GITHUB_REPOSITORY") != REPO or env.get("DIETER_LOCAL_REPO")
            or not env.get("DIETER_DEVICE_TOKEN")):
        return []
    # Pin the credential destination just like install_codex_worker.ps1. Never put the token in argv.
    settings = {
        "url": "https://askdieter.ai/mcp",
        "bearer_token_env_var": "DIETER_DEVICE_TOKEN",
        "enabled_tools": ACADEMY_REVIEW_TOOLS,
        **{f"tools.{name}.approval_mode": "approve" for name in ACADEMY_REVIEW_TOOLS},
    }
    return [arg for key, value in settings.items()
            for arg in ("-c", f"mcp_servers.dieter_academy.{key}={json.dumps(value)}")]


def codex_command(worktree, env):
    # The worktree is the sandbox: it needs the network (git push, gh), so Codex runs without its own sandbox.
    return [codex_exe(), "exec", *academy_options(env),
            "--dangerously-bypass-approvals-and-sandbox", "-C", str(worktree), "-"]


def run(cmd, cwd, env=None, **kw):
    return subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, errors="replace", **kw)


def identity_headers(token, worker=None, attempt=""):
    """Every call for a build says which slot and which attempt it comes from (Studio #180)."""
    headers = {"X-Dieter-Build": token, "Content-Type": "application/json", "X-Dieter-Worker": worker or worker_id()}
    if attempt:
        headers["X-Dieter-Attempt"] = attempt
    return headers


def build_api(number, token, suffix="", body=None, worker=None, attempt=""):
    if body is not None:
        body = {**body, "worker_id": worker or worker_id()}
        if attempt:
            body["attempt"] = attempt
    request = urllib.request.Request(f"{DIETER}/chat/api/builds/{int(number)}{suffix}",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers=identity_headers(token, worker, attempt))
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def lost_answer(exc):
    """Dieter answered 409: this attempt no longer owns the build (taken back, or another slot has it)."""
    return isinstance(exc, urllib.error.HTTPError) and exc.code == 409


def heartbeat(number, token, stop, every=None, post=None, worker=None, attempt="", lost=None):
    """While a build runs, tell Dieter frequently that this worker (or slot) is alive (so it never shows as
    offline mid-build, and Claude doesn't take its queue). When Dieter says this attempt lost the build, or that he
    stopped it, set `lost` and stop beating: the build then ends without changing anything (Studio #180)."""
    every = float(os.environ.get("DIETER_HEARTBEAT_SECONDS") or 15) if every is None else every
    post = post or (lambda: build_api(number, token, body={"status": "working"}, worker=worker, attempt=attempt))
    while not stop.wait(every):
        try:
            answer = post()
        except Exception as exc:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            print(f"runner renewal error at {stamp} for {worker or worker_id()}: {type(exc).__name__}",
                  file=sys.stderr, flush=True)
            if lost_answer(exc):
                if lost is not None:
                    lost.set()
                return
            continue
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(f"runner renewal received at {stamp} for {worker or worker_id()}", file=sys.stderr, flush=True)
        if isinstance(answer, dict) and answer.get("status") == "stopped":
            if lost is not None:
                lost.set()
            return


def kill_process_tree(child):
    """Terminate the agent and everything it spawned, so git, gh, and tests cannot outlive a stopped build."""
    if child.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)], capture_output=True,
                           timeout=10, check=True)
        except (OSError, subprocess.SubprocessError):
            # Windows can deny tree termination even when we can still stop our own agent.
            child.kill()
        return
    try:
        os.killpg(os.getpgid(child.pid), signal.SIGTERM)
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(child.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        child.kill()


def stop_fence(lost):
    """Reject a post-stop publishing step even if it races with process termination."""
    if lost is not None and lost.is_set():
        raise RuntimeError("build stopped before publishing")


def kill_when(lost, child, done):
    """Stop the agent as soon as its attempt loses the build: it must not push or open a pull request after that."""
    while not done.is_set():
        if lost is not None and lost.wait(1):
            kill_process_tree(child)
            return
        if lost is None:
            done.wait(1)


def run_watched(cmd, cwd, env=None, input=None, timeout=None, lost=None):
    """`run` for the agent itself, stopped early when `lost` is set (Studio #180)."""
    process_group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {
        "start_new_session": True}
    with subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, errors="replace", **process_group) as child:
        done = threading.Event()
        threading.Thread(target=kill_when, args=(lost, child, done), daemon=True).start()
        try:
            out, err = child.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(child)
            child.communicate()
            raise
        finally:
            done.set()
        return subprocess.CompletedProcess(cmd, child.returncode, out, err)


def _codex_usage_payload(thread, params, outcome, started_at, ended_at=None):
    """Translate only App Server's numeric cumulative counters; ignore all other event data."""
    usage = params.get("tokenUsage") or {}
    total = usage.get("total") or usage.get("totalTokenUsage") or {}
    names = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
             "outputTokens": "output_tokens", "reasoningOutputTokens": "reasoning_tokens"}
    payload = {"provider": "openai", "runner": "codex_local", "session_id": thread,
               "source_kind": "codex_app_server", "availability": "current",
               "started_at": started_at, "ended_at": ended_at or time.time(), "outcome": outcome}
    for source, target in names.items():
        value = total.get(source)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            payload[target] = value
    payload["duration_seconds"] = max(0, payload["ended_at"] - started_at)
    model = params.get("model")
    if isinstance(model, str) and model.strip():
        payload["model"] = model.strip()[:100]
    return payload


def interactive_turn(send, receive, poll, progress, worktree, prompt, deadline, telemetry=None, observed=None):
    """Drive one App Server turn and forward Dieter redirects while it runs. `observed["model"]` gets the model App
    Server says the session runs (Studio #215)."""
    sequence = 0
    observed = observed if observed is not None else {}

    def see(value):
        model = event_model(value)
        if model:
            observed["model"] = model

    def see_error(error):
        message = error.get("message") if isinstance(error, dict) else error
        if isinstance(message, str):
            observed["error"] = message

    def request(method, params):
        nonlocal sequence
        sequence += 1
        send({"id": sequence, "method": method, "params": params})
        return sequence

    def listen(timeout):
        event = receive(timeout)
        if event is None:
            raise RuntimeError("Codex App Server went away")
        if "method" in event and "id" in event:
            send({"id": event["id"], "error": {"code": -32601, "message": "Unavailable in the Dieter worker"}})
        return event

    def call(method, params):
        identifier = request(method, params)
        while time.monotonic() < deadline:
            try:
                event = listen(min(1, max(0, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if "method" not in event and event.get("id") == identifier:
                if "error" in event:
                    see_error(event["error"])
                    raise RuntimeError(f"Codex App Server rejected {method}")
                return event["result"]
        raise TimeoutError("Codex App Server timed out")

    def text_input(value):
        return {"type": "text", "text": value, "text_elements": []}

    call("initialize", {"clientInfo": {"name": "dieter_worker", "version": "1.0.0"}})
    send({"method": "initialized"})
    account = call("account/read", {"refreshToken": False}).get("account") or {}
    if account.get("type") != "chatgpt":
        raise RuntimeError("The Dieter bridge requires a ChatGPT sign-in")
    started_at = time.time()
    started = call("thread/start", {"cwd": str(worktree), "approvalPolicy": "never",
                                    "sandbox": "workspace-write"})
    see(started)
    thread = started["thread"]["id"]
    progress(f"Started Codex session {thread}")
    turn = call("turn/start", {"threadId": thread, "input": [text_input(prompt)]})["turn"]["id"]
    next_poll = 0
    pending = None
    token_params = None

    def finish(outcome):
        if telemetry:
            if token_params:
                telemetry(_codex_usage_payload(thread, token_params, outcome, started_at))
            else:
                telemetry({"provider": "openai", "runner": "codex_local", "session_id": thread,
                           "source_kind": "runner_unavailable", "availability": "unavailable",
                           "unavailable_reason": "App Server supplied no token counters", "outcome": outcome,
                           "started_at": started_at, "ended_at": time.time()})
        return outcome

    while time.monotonic() < deadline:
        if pending is None and time.monotonic() >= next_poll:
            updates = poll()
            next_poll = time.monotonic() + 3
            if updates.get("stopped"):
                request("turn/interrupt", {"threadId": thread, "turnId": turn})
                return finish("stopped")
            if updates.get("messages"):
                pending = request("turn/steer", {"threadId": thread, "expectedTurnId": turn,
                                                  "input": [text_input(m) for m in updates["messages"]]})
        try:
            event = listen(min(1, max(0, deadline - time.monotonic())))
        except queue.Empty:
            continue
        if pending is not None and event.get("id") == pending and "method" not in event:
            if "error" in event:
                see_error(event["error"])
                raise RuntimeError("Codex could not accept the redirect")
            pending = None
        params = event.get("params") or {}
        if params.get("threadId") == thread or (params.get("thread") or {}).get("id") == thread:
            see(params)
        if event.get("method") == "thread/tokenUsage/updated" and params.get("threadId") == thread:
            token_params = params
        if event.get("method") == "turn/completed" and params.get("threadId") == thread:
            completed = params.get("turn") or {}
            if completed.get("id") == turn:
                see_error(completed.get("error"))
                observed["turn_status"] = completed.get("status")
                return finish("completed" if completed.get("status") == "completed" else "failed")
    request("turn/interrupt", {"threadId": thread, "turnId": turn})
    raise TimeoutError("Codex turn timed out")


# App Server can include prompts, filenames and credentials even in a diagnostic. Keep only
# recognized fragments, never arbitrary log lines, JSON events or exception arguments.
_DIAGNOSTIC = re.compile(
    r"\b(?:Codex App Server (?:went away|timed out|rejected (?:initialize|account/read|thread/start|turn/start))"
    r"|Codex turn timed out|The Dieter bridge requires a ChatGPT sign-in|Codex could not accept the redirect"
    r"|HTTP (?:Error )?\d{3}|(?:WinError|Errno|os error) -?\d{1,6}|permission denied|access (?:is )?denied"
    r"|no such file or directory|no space left on device|disk (?:is )?full|too many open files|out of memory"
    r"|broken pipe|connection (?:reset(?: by peer)?|refused|closed|aborted)|bad file descriptor"
    r"|the system cannot find the (?:file|path) specified|the pipe (?:has been ended|is being closed)"
    r"|remote end closed connection without response|an existing connection was forcibly closed by the remote host"
    r"|getaddrinfo failed|certificate verify failed|bad gateway|gateway timeout|invalid argument"
    r"|(?:connection|read|operation|request) timed out|timed out|stream disconnected|unexpected (?:EOF|end of file)"
    r"|failed to connect|error sending request|network is unreachable|service unavailable|internal server error"
    r"|too many requests|(?:usage|rate|plan) limit|unsupported model|unauthorized|forbidden)\b", re.I)


def diagnostic_line(line):
    return " ".join(_DIAGNOSTIC.findall(line))[:90]


def read_diagnostics(stream, tail):
    """Drain stderr separately from the private JSON conversation, even after the tail fills."""
    for line in iter(lambda: stream.readline(8192), ""):
        detail = diagnostic_line(line)
        if detail:
            tail.append(detail)


def session_excerpt(summary, observed, error):
    lines = [summary, diagnostic_line(error), *observed.get("diagnostics", ())]
    return " | ".join(line for line in lines if line)[:500]


def exception_excerpt(exc, observed, error):
    detail = diagnostic_line(str(exc))
    if not detail:
        detail = "OS error running Codex" if isinstance(exc, OSError) else "Codex session interrupted"
    # Leave room for the exception even when the provider's final message is very long.
    return session_excerpt(f"{type(exc).__name__}: {detail}", observed, error)


def run_interactive(number, token, worktree, env, prompt, timeout, worker=None, attempt="", lost=None,
                    observed=None):
    child_env = {k: v for k, v in env.items() if k != "OPENAI_API_KEY"}
    with subprocess.Popen([codex_exe(), "app-server", *academy_options(child_env),
                           "-c", "sandbox_workspace_write.network_access=true"],
                          cwd=worktree, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", errors="replace") as child:
        events = queue.Queue()
        diagnostics = deque(maxlen=3)
        stderr_reader = threading.Thread(target=read_diagnostics, args=(child.stderr, diagnostics), daemon=True)
        stderr_reader.start()

        def read():
            try:
                for line in child.stdout:
                    try:
                        events.put(json.loads(line))
                    except ValueError:
                        continue
            finally:
                events.put(None)

        def send(message):
            child.stdin.write(json.dumps(message) + "\n")
            child.stdin.flush()

        threading.Thread(target=read, daemon=True).start()
        done = threading.Event()
        threading.Thread(target=kill_when, args=(lost, child, done), daemon=True).start()
        try:
            def telemetry(payload):
                try:
                    build_api(number, token, "/token-usage", payload, worker=worker, attempt=attempt)
                except Exception:
                    pass

            return interactive_turn(send, events.get,
                                    lambda: build_api(number, token, "/messages", worker=worker, attempt=attempt),
                                    lambda line: build_api(number, token, body={"status": "working", "progress": line},
                                                           worker=worker, attempt=attempt),
                                    worktree, prompt, time.monotonic() + timeout, telemetry, observed)
        finally:
            done.set()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
            stderr_reader.join(timeout=1)
            if observed is not None:
                observed["diagnostics"] = diagnostics.copy()


def ensure_clone(runner=run, repo="", slot=None):
    """The worker's own clone (Dieter's, or one per other repository; per slot when the PC runs slots) and the branch
    builds start from. Returns (clone folder, its default branch)."""
    repos = HOME / ("codex-repos" if slot is None else f"codex-repos-slot-{int(slot)}")
    clone = slot_clone(slot) if not repo else repos / repo.replace("/", "__")
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", f"https://github.com/{repo or REPO}.git", str(clone)], clone.parent)
    if not repo:
        runner(["git", "fetch", "origin", "main"], clone)
        # Keep the clone's local `main` aligned with `origin/main` so any agent running `git checkout -b ... main`
        # never branches from a months-old local ref (e.g. PR #690).
        runner(["git", "reset", "--hard", "origin/main"], clone)
        return clone, "main"
    runner(["git", "fetch", "origin"], clone)
    runner(["git", "remote", "set-head", "origin", "-a"], clone)
    head = runner(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone)
    branch = (getattr(head, "stdout", "") or "").strip()
    return clone, branch if branch.startswith("origin/") else "origin/main"


def dieter_file(path, runner=run, clone=None):
    """A file from Dieter's own clone at origin/main: another repository has no copy of Dieter's script or prompt."""
    return runner(["git", "show", f"origin/main:{path}"], clone or CLONE).stdout or ""


def build(number, runner=run, token=None, repo="", local_repo="", slot=None, attempt=""):
    """One build, start to finish, in one slot (None: the PC's only lane). Returns a one-word outcome for the log
    (never the repository's name). `attempt` is the token Dieter gave this attempt: every call carries it, and once
    Dieter says the attempt lost the build, the agent is stopped and nothing more is sent (Studio #180)."""
    token = token or os.environ["DIETER_BUILD_TOKEN"]
    repo = repo or ""
    if repo and not REPO_NAME.match(repo):
        return "bad-repo"
    configured = local_repos()
    if local_repo and local_repo not in configured:
        return "bad-local-repo"
    if repo and local_repo:
        return "bad-repo"
    dieter_clone, _ = ensure_clone(runner, slot=slot)  # Dieter's clone: its script and prompts come from here
    me = worker_id(slot)
    if local_repo:
        clone = configured[local_repo].resolve()
        if not (clone / ".git").exists():
            return "missing-local-repo"
        fetched = runner(["git", "fetch", "origin"], clone)
        if fetched.returncode != 0:
            return "local-fetch-failed"
        head = runner(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone)
        base = (head.stdout or "").strip()
        if not base.startswith("origin/"):
            return "no-default-branch"
    else:
        clone, base = ensure_clone(runner, repo, slot) if repo else (dieter_clone, "origin/main")
    worktree = HOME / f"codex-build-{number}"
    env = {**os.environ, "BUILD_ID": str(number), "DIETER_BUILD_TOKEN": token, "DIETER_URL": DIETER,
           "GITHUB_REPOSITORY": repo or REPO, "DIETER_WORKER_ID": me}
    env.pop("DIETER_ATTEMPT", None)
    if attempt:
        env["DIETER_ATTEMPT"] = attempt  # dieter_chat.py sends it with every call the agent makes
    script = SCRIPT
    HOME.mkdir(parents=True, exist_ok=True)
    marker = build_marker(slot)
    marker.write_text(json.dumps(attempt_marker(number, attempt)), encoding="ascii")
    stop_beat, lost = threading.Event(), threading.Event()
    threading.Thread(target=heartbeat, args=(number, token, stop_beat),
                     kwargs={"worker": me, "attempt": attempt, "lost": lost}, daemon=True).start()
    try:
        if runner(["git", "worktree", "add", "--detach", str(worktree), base], clone).returncode != 0:
            return "no-worktree"
        if local_repo:
            if runner(["git", "switch", "-C", f"codex/{number}-work"], worktree).returncode != 0:
                return "no-feature-branch"
            script = str(HOME / f"dieter_chat-{number}.py")
            Path(script).write_text(dieter_file(SCRIPT, runner, dieter_clone), encoding="utf-8")
            env["DIETER_LOCAL_REPO"] = local_repo
            env["DIETER_TESTS_WAIT_MINUTES"] = "2"
        elif repo:
            script = str(HOME / f"dieter_chat-{number}.py")
            Path(script).write_text(dieter_file(SCRIPT, runner, dieter_clone), encoding="utf-8")
            env["DIETER_TESTS_WAIT_MINUTES"] = "2"  # another repository may have no `tests` check
        # The reply helper looks up the pull request after an agent merges it. Give it the same GitHub access for
        # Dieter's own repository as for outside repositories, otherwise a merged Codex build loses its PR number.
        token_out = runner(["gh", "auth", "token"], worktree)
        if token_out.returncode == 0 and (token_out.stdout or "").strip():
            env["GH_TOKEN"] = token_out.stdout.strip()
        if runner([sys.executable, script, "fetch"], worktree, env).returncode != 0:
            return "fetch-failed"
        env["RUN_URL"] = ""
        minutes = float(os.environ.get("DIETER_CODEX_MINUTES") or 60)
        observed = {}  # the model Codex itself reported running (Studio #215)
        exit_code = None
        outcome = None
        prompt = ""
        try:
            prompt = prompt_text(worktree) if not (repo or local_repo) else \
                dieter_file(OTHER_PROMPT, runner, dieter_clone).split("\n---\n", 1)[-1].strip()
            if os.environ.get("DIETER_CODEX_INTERACTIVE") == "1":
                outcome = run_interactive(number, token, worktree, env, prompt, minutes * 60, worker=me,
                                          attempt=attempt, lost=lost, observed=observed)
                if lost.is_set():
                    return "lease-lost"
                if outcome == "stopped":
                    return outcome
                tail = strip_echoed_prompt(observed.get("error"), prompt)[-3000:]
            else:
                if runner is run:  # the real agent: stopped the moment this attempt loses the build
                    out = run_watched(codex_command(worktree, env), worktree, env, input=prompt, timeout=minutes * 60,
                                      lost=lost)
                else:
                    out = runner(codex_command(worktree, env), worktree, env, input=prompt, timeout=minutes * 60)
                observed["model"] = observed_model(out.stderr or "")
                exit_code = out.returncode
                tail = strip_echoed_prompt((out.stdout or "") + "\n" + (out.stderr or ""), prompt)[-3000:]
        except subprocess.TimeoutExpired:
            tail = ""
            report_failure(number, tail, token, worker=me, attempt=attempt, reason="worker_timeout",
                           exception_type="TimeoutExpired")
            return "failed"
        except (OSError, RuntimeError) as exc:
            if lost.is_set():
                return "lease-lost"
            tail = strip_echoed_prompt(observed.get("error"), prompt)[-3000:]
            report_failure(number, tail, token, worker=me, attempt=attempt,
                           runner_model=failure_model(observed.get("model")), exception_type=type(exc).__name__,
                           reason="worker_timeout" if isinstance(exc, TimeoutError) else "worker_exception",
                           excerpt=exception_excerpt(exc, observed, tail))
            return "failed"
        if lost.is_set():
            return "lease-lost"  # another attempt or slot owns it now: no reply, no failure report
        reply_file = Path(worktree) / ".dieter-reply.json"
        if reply_file.exists():
            stop_fence(lost)  # final fence before the helper reports or publishes any completed work
            env.pop("DIETER_RUNNER_MODEL", None)
            env.pop("DIETER_RUNNER_MODEL_CONFIGURED", None)
            env.update(runner_model_env(observed.get("model")))  # dieter_chat.py sends it (Studio #215)
            reply = runner([sys.executable, script, "reply"], worktree, env)
            return "replied" if reply.returncode == 0 else "reply-failed"
        reason, excerpt = "", None
        if outcome is not None:
            # A turn can end normally from the worker's perspective but leave no reply file.
            # Never forward arbitrary status or error text from the App Server.
            status = observed.get("turn_status", outcome)
            if status not in ("completed", "failed", "interrupted"):
                status = "ended"
            reason = {"completed": "no_reply", "interrupted": "turn_interrupted"}.get(status, "turn_failed")
            excerpt = session_excerpt(f"Codex turn {status} without a reply", observed, tail)
        report_failure(number, tail, token, worker=me, attempt=attempt,
                       runner_model=failure_model(observed.get("model")), exit_code=exit_code,
                       reason=reason, excerpt=excerpt)
        return "failed"
    finally:
        marker.unlink(missing_ok=True)
        stop_beat.set()
        runner(["git", "worktree", "remove", "--force", str(worktree)], clone)
        shutil.rmtree(worktree, ignore_errors=True)
        if repo or local_repo:
            Path(script).unlink(missing_ok=True)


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


def report_failure(number, tail, token, post=None, worker=None, attempt="", runner_model="", reason="", exit_code=None,
                   exception_type="", excerpt=None):
    """No reply file: tell Dieter. Codex's wording for a reached limit pauses only the Codex lane."""
    words = ("usage limit", "rate limit", "limit reached", "hit your limit", "plan limit")
    tail = strip_echoed_prompt(tail)
    unsupported = MODEL_UNSUPPORTED_RE.search(tail)
    hit = not unsupported and any(w in tail.lower() for w in words)
    if unsupported:
        reason = "nonzero_exit"
    elif hit:
        reason = "provider_quota"
    body = {"status": "failed", "run_url": "", "plan_limit": hit, "limit_reset": None,
            "reply": "Codex didn't finish this one"
                     + (" (the ChatGPT plan's limit was reached: Codex builds pause until it resets)" if hit
                        else " (it ran out of time or hit an error)")
                     + ". Nothing was merged. Send it again, or say what to change.",
            "worker_id": worker or worker_id()}
    body["failure"] = {"reason": reason or ("nonzero_exit" if exit_code is not None else "unknown"),
                       "phase": "agent", "exit_code": exit_code, "exception_type": exception_type,
                       "stderr_excerpt": tail[-500:] if excerpt is None else excerpt[:500],
                       "recovery_disposition": "retry_scheduled" if hit else "intervention_required"}
    if unsupported:
        body["reply"] = ("The configured model isn't supported. Choose a supported model in "
                         "~/.codex/config.toml and retry the build.")
    if attempt:
        body["attempt"] = attempt
    if runner_model:
        body["runner_model"] = runner_model  # a failed build still used its allowance (Studio #215)
    req = urllib.request.Request(f"{DIETER}/chat/api/builds/{int(number)}", method="POST",
                                 data=json.dumps(body).encode(), headers=identity_headers(token, worker, attempt))
    (post or urllib.request.urlopen)(req, timeout=30)


USAGE_SCRIPTS = ("collect_ai_usage.py", "report_ai_usage.py", "refresh_claude_usage.py")


def usage_scripts(runner=run, clone=None):
    """The folder to run the usage scripts from: main's newest copies (Studio #213). The clone's own working tree is
    never updated after it's made (builds use worktrees from origin/main), so its scripts/ folder can be weeks old and
    miss fixes such as the refresh's failure reports. Best effort: when main can't be read, the clone's copies run."""
    clone = clone or CLONE
    fallback = clone / "scripts"
    try:
        runner(["git", "fetch", "origin", "main"], clone, timeout=60)
        fresh = {}
        for name in USAGE_SCRIPTS:
            got = runner(["git", "show", f"origin/main:scripts/{name}"], clone, timeout=60)
            text = getattr(got, "stdout", "") or ""
            if getattr(got, "returncode", 1) or not isinstance(text, str) or not text.strip():
                return fallback
            fresh[name] = text
        folder = HOME / "usage-scripts" / clone.name
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in fresh.items():
            target = folder / name
            if not target.exists() or target.read_text(encoding="utf-8") != text:
                partial = target.with_suffix(".new")
                partial.write_text(text, encoding="utf-8")
                os.replace(partial, target)
        return folder
    except Exception:
        return fallback


def collect_usage(runner=run, clone=None):
    """Send Codex's newest local rate-limit reading to Dieter (scripts/collect_ai_usage.py, main's copy).
    Best effort: it never raises and never reads anything but Codex's own session files; the log says only ok/skipped."""
    clone = clone or CLONE
    try:
        script = usage_scripts(runner, clone) / "collect_ai_usage.py"
        if not script.exists():
            return "skipped"
        done = runner([sys.executable, str(script), "--codex"], clone, timeout=120)
        return "ok" if done.returncode == 0 else "failed"
    except Exception:
        return "failed"


def collect_claude_usage(runner=run, clone=None):
    """Refresh Claude's plan reading using the worker's unattended Claude Code sign-in (main's copy of the script)."""
    clone = clone or CLONE
    try:
        script = usage_scripts(runner, clone) / "refresh_claude_usage.py"
        if not script.exists():
            return "skipped"
        done = runner([sys.executable, str(script)], clone, timeout=240)
        return "ok" if done.returncode == 0 else "failed"
    except Exception:
        return "failed"


def collect_all_usage(clone=None):
    """Run both providers' best-effort collectors once per machine."""
    return collect_usage(clone=clone), collect_claude_usage(clone=clone)


def active_build_exists():
    return any(HOME.glob("codex-worker-build-active*"))


def file_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rejected(text):
    """True for a worker file that failed its probe or its check-ins on this PC (Studio #249)."""
    digest = file_hash(text)
    if digest in REJECTED:
        return True
    try:
        return digest in (HOME / REJECTED_FILE_NAME).read_text(encoding="utf-8").split()
    except OSError:
        return False


def reject(text):
    """Never install this worker file again, even after a restart. Keeps the last 20."""
    digest = file_hash(text)
    REJECTED.add(digest)
    path = HOME / REJECTED_FILE_NAME
    try:
        kept = path.read_text(encoding="utf-8").split() if path.exists() else []
        kept = [d for d in kept if d != digest][-19:] + [digest]
        HOME.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    except OSError:
        pass


def self_update(runner=run, clone=None, installed=None):
    """Install origin/main's worker between builds. The caller restarts after an update. The new file replaces the
    old one only once it has reached Dieter (`--probe`, Studio #200); the old one is kept beside it as `.prev`."""
    if active_build_exists():
        return "busy"
    clone = clone or CLONE
    installed = Path(installed or __file__).resolve()
    try:
        if not (clone / ".git").exists():
            return "skipped"
        if runner(["git", "fetch", "origin", "main"], clone, timeout=120).returncode:
            return "failed"
        result = runner(["git", "show", "origin/main:scripts/codex_build_worker.py"], clone, timeout=60)
        fresh = result.stdout or ""
        if result.returncode or not fresh.strip() or fresh == installed.read_text(encoding="utf-8"):
            return "current" if not result.returncode else "failed"
        if rejected(fresh):
            return "rejected"
        replacement = installed.with_suffix(installed.suffix + ".new")
        replacement.write_text(fresh, encoding="utf-8")
        try:
            probed = runner([sys.executable, str(replacement), "--probe"], HOME, timeout=PROBE_SECONDS).returncode
        except Exception:
            probed = 1  # it didn't answer in time
        if probed:
            reject(fresh)
            replacement.unlink(missing_ok=True)
            return "rejected"
        shutil.copyfile(installed, installed.with_suffix(installed.suffix + ".prev"))
        os.replace(replacement, installed)
        # On trial until it checks in (Studio #249): if its check-ins keep failing, it goes back to .prev by itself.
        (HOME / TRIAL_FILE_NAME).write_text(json.dumps({"since": time.time(), "sha256": file_hash(fresh)}),
                                            encoding="utf-8")
        return "updated"
    except Exception:
        return "failed"


def code_waiting(installed=None, fetch=None):
    """True when main has a worker file this one hasn't installed (read from the public repository, so it never touches
    a clone a build is using). Used only to stop new claims while builds run; installing still waits for no build."""
    installed = Path(installed or __file__).resolve()
    try:
        if fetch is None:
            with urllib.request.urlopen(RAW_WORKER, timeout=30) as r:
                fresh = r.read().decode("utf-8")
        else:
            fresh = fetch()
        return bool(fresh.strip()) and fresh != installed.read_text(encoding="utf-8") and not rejected(fresh)
    except Exception:
        return False


def save_slots(count):
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / SLOTS_FILE_NAME).write_text(str(int(count)), encoding="utf-8")


def apply_updates(clone=None, code=True, update=None, restart=None):
    """Between builds only: install a new worker file (when `code`) and follow Studio's slots setting, then restart
    if either changed. Returns what happened: "busy", "restarted" or "".  """
    if active_build_exists():
        return "busy"
    update, restart = update or self_update, restart or restart_after_update
    changed = []
    if code:
        got = update(clone=clone)
        if got == "updated":
            changed.append("worker updated from main")
        elif got == "rejected":
            log("new worker file was refused (it failed its probe or its check-ins here); kept the old one")
    wanted = slots_change()
    if wanted:
        save_slots(wanted)
        changed.append(f"slots set to {wanted} by Studio")
    DRAINING.clear()
    if changed:
        log("; ".join(changed) + "; restarting")
        restart()
        return "restarted"
    return ""


def probe():
    """`--probe`: can this file reach Dieter? Exit 0 when Dieter answered, never takes a build (Studio #200). It asks
    on the runner path its claims use (Studio #249), so an update whose claims can't get past sign-in is refused.
    When Dieter says it understands dry runs, it then sends the very claim a check-in sends (same address, token and
    body) marked as a dry run, which Dieter answers without recording a check-in or handing out a build."""
    headers = {"X-Dieter-Build": os.environ.get("DIETER_BUILD_TOKEN", ""), "Content-Type": "application/json"}
    req = urllib.request.Request(f"{DIETER}/chat/api/runners/codex/probe", method="POST", data=b"{}",
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        got = json.loads(r.read() or b"{}")
    if not got.get("ok"):
        return False
    if not got.get("dry_run_claim"):
        return True  # an older Dieter: the probe on the claim path is all it offers
    req = urllib.request.Request(f"{DIETER}/chat/api/runners/codex/claim", method="POST",
                                 data=json.dumps(capabilities(1)).encode(),
                                 headers={**headers, "X-Dieter-Dry-Run": "1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        claimed = json.loads(r.read() or b"{}")
    return bool(claimed.get("dry_run")) and not claimed.get("build")


def roll_back(installed=None, runner=run, restart=None):
    """After an update whose check-ins keep failing (Studio #249): put back `.prev`, the file that last worked, mark
    the failing file so it's never installed again, and restart. Only between builds, and only when `.prev` itself
    still reaches Dieter, so an outage on Dieter's side doesn't throw out a good update."""
    installed = Path(installed or __file__).resolve()
    previous = installed.with_suffix(installed.suffix + ".prev")
    trial = HOME / TRIAL_FILE_NAME
    if active_build_exists():
        return "busy"
    if not previous.exists():
        trial.unlink(missing_ok=True)
        log("check-ins failing after an update, but there's no previous worker file to go back to")
        return "no previous"
    try:
        probed = runner([sys.executable, str(previous), "--probe"], HOME, timeout=PROBE_SECONDS).returncode
    except Exception:
        probed = 1
    if probed:
        log("check-ins failing after an update, but the previous worker file can't reach Dieter either; kept this one")
        return "dieter unreachable"
    reject(installed.read_text(encoding="utf-8"))
    shutil.copyfile(previous, installed)
    trial.unlink(missing_ok=True)
    log("check-ins kept failing after the update; went back to the previous worker file; restarting")
    (restart or restart_after_update)()
    return "rolled back"


def note_checkin(ok, now=None, rollback=None):
    """Count check-ins (Studio #249). A good one ends a new file's trial. While a new file is on trial, failures for
    ROLLBACK_AFTER seconds (and at least ROLLBACK_FAILURES in a row) send the worker back to `.prev`."""
    now = time.time() if now is None else now
    trial = HOME / TRIAL_FILE_NAME
    with CHECKIN_LOCK:
        if ok:
            CHECKINS.update(failures=0, first_failure=0.0)
            if trial.exists():
                trial.unlink(missing_ok=True)
                log("new worker file checked in; it stays")
            return ""
        if not CHECKINS["failures"]:
            CHECKINS["first_failure"] = now
        CHECKINS["failures"] += 1
        due = CHECKINS["failures"] >= ROLLBACK_FAILURES and now - CHECKINS["first_failure"] >= ROLLBACK_AFTER
        if not due or not trial.exists():
            return ""
        got = (rollback or roll_back)()
        if got != "rolled back":
            CHECKINS.update(failures=0, first_failure=0.0)  # look again after another ROLLBACK_AFTER
        return got


def restart_after_update():
    os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])


CLAUDE_USAGE_CHECK = {"at": 0.0}
CLAUDE_USAGE_EVERY = 10 * 60


def refresh_claude_usage_if_due(now=None, collector=None):
    """Idle check-ins retry the Claude Code usage reading too, so it doesn't wait for a build to finish (Studio #213).
    The refresh script skips itself while the reading is under an hour old; this keeps the checks ten minutes apart."""
    now = time.time() if now is None else now
    if now - CLAUDE_USAGE_CHECK["at"] < CLAUDE_USAGE_EVERY:
        return None
    CLAUDE_USAGE_CHECK["at"] = now
    return (collector or collect_claude_usage)()


def loop_once(slot=None):
    where = "" if slot is None else f"slot {int(slot)}: "
    try:
        got = checkin(slot)
        number, repo, local_repo = got[:3]
        attempt = got[3] if len(got) > 3 else ""
    except Exception as exc:
        log(f"{where}check-in failed: {type(exc).__name__}")
        try:
            note_checkin(False)
        except Exception as error:
            log(f"{where}rollback check failed: {type(error).__name__}")
        return None
    try:
        note_checkin(True)
    except Exception:
        pass
    if number:
        log(f"{where}build {number}: started")
        try:
            outcome = build(number, repo=repo, local_repo=local_repo, slot=slot, attempt=attempt)
        except Exception as exc:
            outcome = f"error {type(exc).__name__}"
        log(f"{where}build {number}: {outcome}")
        codex_usage, claude_usage = collect_all_usage(clone=slot_clone(slot))
        log(f"{where}usage: {codex_usage}; Claude {claude_usage}")
    else:
        got_usage = refresh_claude_usage_if_due(collector=lambda: collect_claude_usage(clone=slot_clone(slot)))
        if got_usage:
            log(f"{where}idle Claude usage refresh: {got_usage}")
    return number


def slot_loop(slot, stop, once=None, pause=60):
    """One slot's loop: check in, build, repeat. A crash in this slot is logged and the loop carries on; it never
    stops the other slot. While an update waits (DRAINING) it takes no new build."""
    once = once or loop_once
    while not stop.is_set():
        if DRAINING.is_set():
            stop.wait(pause)
            continue
        try:
            got = once(slot)
        except Exception as exc:
            log(f"slot {int(slot)}: error {type(exc).__name__}")
            got = None
        if not got:
            stop.wait(pause)


def start_slots(count, stop, target=None):
    """One daemon thread per slot. Returns {slot: thread}."""
    threads = {}
    for slot in range(1, count + 1):
        threads[slot] = threading.Thread(target=target or slot_loop, args=(slot, stop), daemon=True,
                                         name=f"codex-slot-{slot}")
        threads[slot].start()
    return threads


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
    if "--detect-gpu" in sys.argv:
        print(int(_detect_gpu()))
        return
    if "--probe" in sys.argv:
        try:
            ok = probe()
        except Exception as exc:
            ok = False
            print(f"probe: {type(exc).__name__}")
        sys.exit(0 if ok else 1)
    if "--self-test" in sys.argv:
        HOME.mkdir(parents=True, exist_ok=True)
        result = self_test()
        log(f"self-test: {result}")
        print(f"self-test: {result}")
        sys.exit(0 if result == "ok" else 1)
    if not os.environ.get("DIETER_BUILD_TOKEN"):
        sys.exit("DIETER_BUILD_TOKEN isn't set.")
    instance_guard = single_instance_socket()
    if instance_guard is None:
        log("worker already running; stopped duplicate")
        return
    slots = slot_count()
    log("worker started" + (f" with {slots} slots" if slots > 1 else ""))
    last_alive = time.time()
    last_usage = 0.0
    last_update = 0.0
    if slots > 1:
        stop = threading.Event()
        threads = start_slots(slots, stop)
        while True:
            time.sleep(60)
            for slot, thread in list(threads.items()):
                if not thread.is_alive():  # slot_loop catches its own errors; this is the last guard
                    log(f"slot {slot}: restarted")
                    threads[slot] = threading.Thread(target=slot_loop, args=(slot, stop), daemon=True,
                                                     name=f"codex-slot-{slot}")
                    threads[slot].start()
            if time.time() - last_usage >= USAGE_EVERY:
                last_usage = time.time()
                collect_all_usage(clone=slot_clone(1))  # once per machine, not per slot
            due = time.time() - last_update >= SELF_UPDATE_EVERY
            if due and active_build_exists():
                last_update, due = time.time(), False  # look once an hour, not every minute
                if not DRAINING.is_set() and code_waiting():
                    DRAINING.set()  # a new worker file waits: finish what's running, take nothing new
                    log("update waiting; slots finish their builds first")
            if slots_change() and not DRAINING.is_set():
                DRAINING.set()
                log("slots setting changed; slots finish their builds first")
            if (due or DRAINING.is_set()) and not active_build_exists():
                apply_updates(clone=slot_clone(1), code=due or DRAINING.is_set())
                last_update = time.time()
            if time.time() - last_alive >= 3600:
                log("alive")
                last_alive = time.time()
    while True:
        # One slot builds one thing at a time, so here it is always between builds.
        due = time.time() - last_update >= SELF_UPDATE_EVERY
        if (due or slots_change()) and not active_build_exists():
            if due:
                last_update = time.time()
            apply_updates(code=due)
        if not loop_once():
            time.sleep(60)
        if time.time() - last_usage >= USAGE_EVERY:
            last_usage = time.time()
            collect_all_usage()
        if time.time() - last_alive >= 3600:
            log("alive")
            last_alive = time.time()


if __name__ == "__main__":
    main()
