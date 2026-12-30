"""Opt-in, one public Studio report at a time. See docs/deepseek_lane_plan.md.
The wrapper owns all credentials, routing, file writes, tests and publication.
OpenCode receives a reviewed public brief and public source text only.
"""
import contextlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

HOME = Path(__file__).resolve().parent
REPO = "DrEaston/agent_assistant"
MODEL = "openrouter/deepseek/deepseek-v4.1-flash"
GLOBAL = "https://openrouter.ai/api/v1"
US = "https://us.openrouter.ai/api/v1"
KEY_URL = "https://openrouter.ai/api/v1/auth/key"
DIETER = "https://askdieter.ai/chat/api"
WORKER = socket.gethostname() + "/deepseek-1"
PROTECTED = [".github/workflows/" + name + ".yml" for name in ("deploy", "undo", "automerge")]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, headers, body=None):
    data = None if body is None else json.dumps(body, allow_nan=False).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **headers})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(req, timeout=30)


def api(path, body=None, attempt=""):
    headers = {"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"], "X-Dieter-Worker": WORKER,
               "X-Dieter-Attempt": attempt}
    with request(DIETER + path, headers, body) as reply:
        return json.load(reply)


def router_headers():
    return {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"], "Cache-Control": "no-cache"}


def money(n):
    return type(n) in (int, float) and 0 <= n < 1e9


def budget(cap):
    with request(KEY_URL, router_headers()) as response:
        if int(response.headers.get("Age", "0")) != 0:
            raise ValueError("stale")
        data = json.load(response)["data"]
    limit, remaining = data["limit"], data["limit_remaining"]
    if (not money(limit) or not money(cap) or not money(remaining) or not 0 < limit <= cap
            or remaining > limit or data["limit_reset"] is not None):
        raise ValueError("invalid limit")
    return remaining


def allowed_repo(repo, local_repo=""):
    if local_repo:
        return "local-repo-disallowed"
    allowed = {REPO, *os.getenv("DIETER_DEEPSEEK_ALLOWED_REPOS", "").split(",")}
    if not re.fullmatch(r"[\w-]+/[\w-]+(?:\.[\w-]+)*", repo, re.ASCII) or repo not in allowed:
        return "repo-disallowed"
    with request("https://api.github.com/repos/" + repo, {"User-Agent": "Dieter"}) as response:
        info = json.load(response)
    if info.get("full_name") != repo or info.get("visibility") != "public" or info.get("private") is not False:
        return "unverified"
    return ""


def endpoint():
    url = os.getenv("DIETER_DEEPSEEK_ENDPOINT", GLOBAL).removesuffix("/")
    if url not in (GLOBAL, US):
        raise ValueError("unsupported OpenRouter endpoint")
    return url


def opencode_path():
    override = os.environ.get("DIETER_OPENCODE")
    for name in ([override] if override else ["opencode.exe", "opencode.cmd"]):
        found = shutil.which(name)
        if found and Path(found).is_absolute() and Path(found).suffix.lower() in (".exe", ".cmd"):
            return str(Path(found).resolve())
    return None


def routing(model):
    if len(model) > 60 or not re.fullmatch(r"openrouter/(?!openrouter/)[a-z0-9][a-z0-9.-]*/[a-z0-9][a-z0-9._-]*", model):
        raise ValueError("explicit model required")
    policy = {"zdr": True, "data_collection": "deny", "allow_fallbacks": False}
    for key in ("only", "ignore"):
        slugs = os.getenv("DIETER_DEEPSEEK_PROVIDER_" + key.upper(), "")
        if slugs:
            policy[key] = [s.strip() for s in slugs.split(",")]
            if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", s) for s in policy[key]):
                raise ValueError("invalid provider")
    ignored = policy.setdefault("ignore", [])
    if "DeepSeek" not in ignored:
        ignored.append("DeepSeek")
    if any(s.split("/")[0].lower() == "deepseek" for s in policy.get("only", [])):
        raise ValueError("first-party DeepSeek routing excluded")
    return policy


def inference(body, model):
    """Reconstruct the only allowed upstream request. Never forward client headers or tools."""
    name = model.split("/", 1)[1]
    if body.get("model") != name or not isinstance(body.get("messages"), list):
        raise ValueError("unexpected model")
    messages = []
    for msg in body["messages"]:
        content = msg["content"]
        if msg["role"] not in ("system", "user", "developer"):
            raise ValueError("unexpected role")
        if isinstance(content, list):
            if any(part["type"] != "text" for part in content):
                raise ValueError("text only")
            content = "\n".join(part["text"] for part in content)
        if not isinstance(content, str):
            raise ValueError("text only")
        messages.append({"role": msg["role"], "content": content})
    return request(endpoint() + "/chat/completions", router_headers(),
                   {"model": name, "stream": True, "stream_options": {"include_usage": True},
                    "messages": messages, "provider": routing(model)})


@contextlib.contextmanager
def relay(model, marker):
    """One-shot loopback proxy. Reject auxiliary calls and retries."""
    path = "/" + secrets.token_urlsafe(32)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if self.path != path + "/chat/completions" or not 0 < size < 2000000 or self.server.used:
                    return self.send_error(403)
                body = json.loads(self.rfile.read(size))
                if marker not in json.dumps(body["messages"]):
                    return self.send_error(403)
                self.server.used = True
                with inference(body, model) as stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for line in stream:
                        self.wfile.write(line)
            except Exception:
                self.close_connection = True

    class Server(http.server.HTTPServer):
        used = False

        def handle_error(self, *args):
            pass

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(30)
            return conn, addr

    with Server(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}"
        finally:
            server.shutdown()


def agent_env(profile, model, url, exe=""):
    name = model.split("/", 1)[1]
    config = {"model": model, "small_model": model, "share": "disabled", "autoupdate": False,
              "enabled_providers": ["openrouter"], "plugin": [], "compaction": {"auto": False},
              "permission": {"*": "deny", "bash": "deny", "external_directory": "deny",
                             "read": {"*": "deny", "**/Dieter/read_*.ps1": "deny", "~/.ssh/**": "deny"},
                             "edit": {"*": "deny", **{p: "deny" for p in PROTECTED}}},
              "provider": {"openrouter": {"npm": "@ai-sdk/openai-compatible",
                           "options": {"baseURL": url, "apiKey": "loopback-only"},
                           "models": {name: {"name": name, "options": {"provider": routing(model)}}}}}}
    path = profile / "opencode.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SystemDrive") if k in os.environ}
    env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
                              "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "TMP", "TEMP"), str(profile)))
    env.update(OPENCODE_CONFIG=str(path), OPENCODE_DISABLE_PROJECT_CONFIG="1", OPENCODE_DISABLE_AUTOUPDATE="1",
               OPENCODE_DISABLE_DEFAULT_PLUGINS="1", OPENCODE_DISABLE_CLAUDE_CODE="1",
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_EXTERNAL_SKILLS="1", PATH="")
    if exe.lower().endswith(".cmd"):
        # npm shims invoke node by name. Never pass through the parent PATH.
        node = shutil.which("node.exe")
        if node and Path(node).is_absolute():
            env["PATH"] = str(Path(node).parent)
    return env


def usage(raw, before, after):
    steps = {}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
            part = event["part"]
            if event["type"] == "step_finish" and part.get("id"):
                steps[part["id"]] = part
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    result = {"usd": None, "source": "unknown"}
    for key, path in (("input_tokens", "input"), ("output_tokens", "output"),
                      ("cache_read", "cache.read"), ("cache_write", "cache.write")):
        values = []
        for step in steps.values():
            n = step.get("tokens")
            for field in path.split("."):
                n = n.get(field) if isinstance(n, dict) else None
            if type(n) is int and 0 <= n < 2**53:
                values.append(n)
        result[key] = sum(values) if values and len(values) == len(steps) else None
    if steps and all(money(s.get("cost")) for s in steps.values()) and sum(s["cost"] for s in steps.values()):
        result.update(usd=sum(s["cost"] for s in steps.values()), source="reported")
    elif money(before) and money(after) and before > after:
        result.update(usd=round(before - after, 10), source="estimate")
    return result


def run(cmd, cwd, deadline, lost, env=None, prompt=None):
    if lost.is_set() or time.monotonic() >= deadline:
        raise TimeoutError
    if env is None:
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "USERPROFILE", "HOME", "LOCALAPPDATA",
                                        "APPDATA", "TEMP", "TMP", "WINDIR") if k in os.environ}
        env.update(GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1")
    with tempfile.TemporaryFile() as stdin:
        stdin.write(prompt or b"")
        stdin.seek(0)
        child = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, start_new_session=os.name != "nt")
    while True:
        try:
            raw, _ = child.communicate(timeout=1)
            if child.returncode or lost.is_set():
                raise RuntimeError("command failed")
            return raw.decode("utf-8")
        except subprocess.TimeoutExpired:
            if lost.is_set() or time.monotonic() >= deadline:
                if os.name == "nt":
                    subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(child.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    os.killpg(child.pid, 9)
                child.wait()
                raise TimeoutError


def safe_path(root, name):
    if not re.fullmatch(r"(?:apps|core|tests)/(?:[\w-]+/)*[\w-]+\.py", name, re.ASCII):
        raise ValueError("unsupported file")
    path = root / name
    if (any(Path(part).is_reserved() for part in Path(name).parts) or path.resolve() != path
            or name.lower().startswith("apps/kitchen/thanksgiving/")):
        raise ValueError("unsafe path")
    return path


def changes(raw, files):
    text = []
    for line in raw.splitlines():
        event = json.loads(line)
        if event["type"] == "error":
            raise ValueError("agent error")
        if event["type"] == "text":
            text.append(event["part"]["text"])
    result = json.loads("".join(text))
    if not isinstance(result, dict) or not result or not set(result) <= files.keys():
        raise ValueError("unexpected changes")
    if not any(p.startswith("tests/test_") for p in result):
        raise ValueError("test required")
    for name, value in result.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 500000 or "\0" in value:
            raise ValueError("invalid source")
    return result


def preflight(job):
    model = os.getenv("DIETER_DEEPSEEK_MODEL", MODEL)
    policy = routing(model)
    url = endpoint()
    verified = job.get("us_zdr_verified" if url == US else "zdr_verified")
    repo = job.get("repo", REPO)
    floor = float(os.getenv("DIETER_DEEPSEEK_MIN_BUDGET_USD", "0.50"))
    minutes = float(os.getenv("DIETER_DEEPSEEK_MINUTES", "45"))
    if (job["model"] != model or not 0 < floor < 1e9 or not 0 < minutes <= 1440
            or not job["approved_until"] > time.time() or job["prepaid_no_refill"] is not True
            or verified is not True or job["policy"] != policy
            or type(job["report_id"]) is not int or job["report_id"] <= 0
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", job["test_image"])
            or not job["public_brief"].strip() or not job["files"] or allowed_repo(repo)):
        return None
    for name in job["files"]:
        safe_path(HOME, name)
    exe = opencode_path()
    if not exe or not shutil.which("docker.exe") or not os.environ.get("DIETER_BUILD_TOKEN") or not os.environ.get("OPENROUTER_API_KEY"):
        return None
    with request(url + "/models", router_headers()) as response:
        if not any(m["id"] == model.split("/", 1)[1] for m in json.load(response)["data"]):
            return None
    run(["docker", "image", "inspect", job["test_image"]], HOME, time.monotonic() + 30, threading.Event())
    before = budget(job["cap_usd"])
    if before < floor:
        return None
    return model, repo, exe, minutes, before


def build(job, claim, ready):
    model, repo, exe, minutes, before = ready
    number, attempt = int(claim["build"]), claim["attempt"]
    reason = allowed_repo(claim.get("repo") or REPO, claim.get("local_repo"))
    if reason or (claim.get("repo") or REPO) != repo or not attempt:
        return reason or "repo-disallowed"
    start = time.monotonic()
    deadline = start + minutes * 60
    lost, stop = threading.Event(), threading.Event()
    tree, clone = HOME / f"deepseek-build-{number}", HOME / "deepseek-clone"
    branch = f"deepseek/{number}-studio-{job['report_id']}"
    url = f"https://github.com/{repo}.git"

    def post(body=None, suffix=""):
        if lost.is_set():
            raise RuntimeError("lease lost")
        return api(f"/builds/{number}" + suffix, body, attempt)

    def renew():
        if post({"status": "working"}).get("status") != "working":
            lost.set()
            raise RuntimeError("lease lost")

    def heartbeat():
        while not stop.wait(45):
            try:
                renew()
            except Exception:
                lost.set()
                return

    def command(*args, cwd=tree, **kwargs):
        return run(list(args), cwd, deadline, lost, **kwargs).strip()

    outcome, raw, pr = "failed", "", None
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    attached = False
    try:
        if post() != {"build_id": number, "report_id": job["report_id"], "repo": repo}:
            raise ValueError("wrong build")
        if not post({"claims": job["files"]}, "/claims").get("ok"):
            lost.set()
            return "blocked"
        if not clone.exists():
            command("git", "clone", "--no-checkout", url, str(clone), cwd=HOME)
        if command("git", "remote", "get-url", "origin", cwd=clone) != url:
            raise ValueError("wrong remote")
        command("git", "fetch", "origin", "main", cwd=clone)
        command("git", "worktree", "add", "--detach", str(tree), "FETCH_HEAD", cwd=clone)
        attached = True
        checker = tree / "scripts/check_public_files.py"
        if checker.read_bytes() != (HOME / checker.name).read_bytes():
            raise ValueError("public file checker changed")
        command("python", "-I", "scripts/check_public_files.py", "--install")
        files = {name: safe_path(tree, name) for name in job["files"]}
        source = {name: path.read_text(encoding="utf-8") if path.exists() else "" for name, path in files.items()}
        marker = secrets.token_hex(16)
        prompt = ("Return only a JSON object mapping changed paths to complete new Python source strings. "
                  "Include a unit test. No markdown. Public code only. " + marker + "\n"
                  + json.dumps({"task": job["public_brief"], "files": source}))
        with tempfile.TemporaryDirectory() as folder, relay(model, marker) as local:
            profile = Path(folder)
            if time.time() >= job["approved_until"] or not prompt or len(prompt.encode()) > 900000:
                raise ValueError("approval expired or input too large")
            raw = command(exe, "run", "--format", "json", "--model", model, "--title", "Public change", cwd=profile,
                          env=agent_env(profile, model, local, exe), prompt=prompt.encode())
        updated = changes(raw, files)
        for name, value in updated.items():
            files[name].write_text(value, encoding="utf-8", newline="\n")
        command("git", "add", "--", *updated)
        command("git", "diff", "--cached", "--check")
        staged = command("git", "diff", "--cached", "--name-only", "-z").split("\0")[:-1]
        if set(staged) != set(updated) or not any(p.startswith("tests/test_") for p in staged):
            raise ValueError("unexpected diff")
        command("python", "-I", "scripts/check_public_files.py", "--staged")
        tests = [p[:-3].replace("/", ".") for p in staged if p.startswith("tests/test_")]
        container = "deepseek-" + secrets.token_hex(12)
        try:
            command("docker", "run", "--name", container, "--pull=never", "--rm", "--network=none", "--read-only",
                    "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=2g",
                    "--user=65534:65534", "--tmpfs=/tmp", "-v", f"{tree}:/src:ro", "-w", "/src",
                    "--entrypoint=python", job["test_image"], "-B", "-m", "unittest", *tests)
        except Exception:
            with contextlib.suppress(Exception):
                run(["docker", "rm", "-f", container], HOME, time.monotonic() + 30, threading.Event())
            raise
        renew()
        title = f"Public coding trial (Studio #{job['report_id']})"
        command("git", "commit", "-m", title)
        actual = command("git", "diff", "--name-only", "-z", "HEAD^", "HEAD").split("\0")[:-1]
        if set(actual) != set(updated):
            raise ValueError("unexpected committed diff")
        if allowed_repo(repo):
            raise ValueError("repository changed")
        command("git", "push", "origin", f"HEAD:refs/heads/{branch}")
        renew()
        link = command("gh", "pr", "create", "--repo", repo, "--head", branch, "--base", "main",
                       "--title", title, "--body", job["public_brief"] + "\n\nCheck with python -m unittest "
                       + " ".join(tests) + "\n\nBuilt by: DeepSeek")
        pr = int(link.rsplit("/", 1)[1])
        outcome = "submitted"
    except TimeoutError:
        outcome = "timeout"
    except Exception:
        outcome = "failed"
    finally:
        if attached:
            with contextlib.suppress(Exception):
                run(["git", "worktree", "remove", "--force", str(tree)], clone,
                    time.monotonic() + 30, threading.Event())
        stop.set()
        thread.join()
    if lost.is_set():
        return "lost"
    after = None
    with contextlib.suppress(Exception):
        after = budget(job["cap_usd"])
    payload = dict(usage(raw, before, after), provider="deepseek", model=model,
                   elapsed=time.monotonic() - start, outcome=outcome)
    renew()
    if not post(payload, "/token-usage").get("saved"):
        raise RuntimeError("accounting unavailable")
    post({"status": "replied" if pr else "failed", "runner_model": model, "pull_request": pr,
          "reply": f"DeepSeek opened PR #{pr} for CI." if pr else "DeepSeek stopped before submitting a PR.",
          "branch": branch if pr else "", "report_status": "in_progress"})
    return outcome


def loop_once():
    ticket = HOME / "deepseek-trial.json"
    if not ticket.exists():
        return "idle"
    job = json.loads(ticket.read_text(encoding="utf-8-sig"))
    ready = preflight(job)
    if not ready:
        return "idle"
    claim = api("/runners/deepseek/claim", {"worker_id": WORKER, "model": ready[0], "dieter_repo": True,
                                           "public_repos": [ready[1]], "report_id": job["report_id"]})
    if not claim.get("build"):
        return "idle"
    ticket.replace(HOME / f"deepseek-used-{int(claim['build'])}.json")
    return build(job, claim, ready)


if __name__ == "__main__":
    with socket.socket() as lock:
        lock.bind(("127.0.0.1", 47655))
        lock.listen(1)
        while True:
            try:
                loop_once()
            except Exception:
                print("DeepSeek idle: preflight or build failed.", flush=True)
            time.sleep(60)
