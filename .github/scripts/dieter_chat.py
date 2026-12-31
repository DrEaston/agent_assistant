"""The claude-chat workflow's calls to Dieter (core/chat/builds.py). Standard library only.

fetch: mark the build as working and save the conversation to .dieter-chat.json (never printed).
checkout (part of fetch): when the build continues earlier work, switch to that work's branch.
progress "<line>": tell Dieter what Claude is deciding (one short line; prints only "progress sent").
(progress and ask also print "He says: ..." for a message he sent while the build runs)
ask "<question>" ["choice", ...]: post a question to him and wait up to 10 minutes; prints his answer, or "no answer".
claim: post .dieter-claims.json (a list of files or folders you expect to change, or {"claims": [...]}) before your
first edit; run it again to widen. If it says "blocked", stop: another build holds those files, and this one resumes later.
reply: send .dieter-reply.json back as Dieter's reply in the conversation. With a pull request, first wait for its
tests (the `tests` check) so the reply can say whether they passed; a passing one goes in his For you list.
"""

import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai").rstrip("/")
BUILD = os.environ.get("BUILD_ID", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "DrEaston/agent_assistant")
CHAT_FILE, REPLY_FILE = ".dieter-chat.json", ".dieter-reply.json"


def identity():
    """Which Codex slot and attempt this run is (set by the PC worker; empty in GitHub runs). Dieter refuses calls
    from an attempt that no longer owns the build (Studio #180)."""
    headers = {}
    if os.environ.get("DIETER_WORKER_ID"):
        headers["X-Dieter-Worker"] = os.environ["DIETER_WORKER_ID"]
    if os.environ.get("DIETER_ATTEMPT"):
        headers["X-Dieter-Attempt"] = os.environ["DIETER_ATTEMPT"]
    return headers


def dieter(method, data=None, path=""):
    req = urllib.request.Request(f"{DIETER}/chat/api/builds/{BUILD}{path}", method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"X-Dieter-Build": os.environ["DIETER_BUILD_TOKEN"],
                                          "Content-Type": "application/json", **identity()})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read() or b"{}"
        try:
            lost = exc.code == 409 and json.loads(body).get("lost") is True
        except (ValueError, AttributeError):
            lost = False
        if lost:
            print("This build now belongs to another worker (or was taken back); stopping without changing anything.")
            sys.exit(3)
        raise urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.hdrs, io.BytesIO(body)) from None


def finish(data):
    """All workflow replies enter Dieter through the provider-keyed finish operation (Studio #218)."""
    provider = os.environ.get("DIETER_RUNNER_PROVIDER") or ("claude" if os.environ.get("GITHUB_ACTIONS") == "true"
                                                            else "codex")
    return dieter("POST", {**data, "provider": provider}, "/finish")


def github(path):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}",
                                 headers={"Authorization": f"Bearer {os.environ.get('GH_TOKEN', '')}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def merged_pull_request(branch):
    """The pull request this run merged (the reply leaves "pull_request" null once merged), so Dieter can start the
    report's next step. Found by the reply's branch, or, when the reply left it out, by this build's branch name
    (chat-<build id>-...). None when there isn't one or GitHub can't say."""
    branch = str(branch or "").strip()
    owner = REPO.split("/")[0]
    try:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", branch):
            pulls = github(f"pulls?state=closed&head={owner}:{branch}&per_page=5")
            merged = [p["number"] for p in pulls if p.get("merged_at")]
            if merged:
                return merged[0]
        if BUILD.isdigit():
            pulls = github("pulls?state=closed&sort=updated&direction=desc&per_page=30")
            merged = [p["number"] for p in pulls if p.get("merged_at")
                      and str((p.get("head") or {}).get("ref") or "").startswith(f"chat-{BUILD}-")]
            if merged:
                return merged[0]
    except Exception as exc:
        print(f"Looking up the merged pull request: {type(exc).__name__}")
    return None


def tests_result(number, wait_minutes=None):
    """'passed', 'failed', or '' (still running or unknown). Another repo's build waits only a little
    (DIETER_TESTS_WAIT_MINUTES): it may have no `tests` check at all."""
    wait_minutes = wait_minutes or float(os.environ.get("DIETER_TESTS_WAIT_MINUTES") or 20)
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
    checkout()


def checkout():
    """A follow-up carries on the earlier work: switch to its branch (when it's still there)."""
    try:
        with open(CHAT_FILE, encoding="utf-8") as f:
            work = json.load(f).get("work") or {}
    except Exception:
        work = {}
    branch = str(work.get("branch") or "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", branch):
        print("New work: staying on the default branch.")
        return
    fetched = subprocess.run(["git", "fetch", "origin", branch], capture_output=True).returncode == 0
    if fetched and subprocess.run(["git", "checkout", "-B", branch, "FETCH_HEAD"], capture_output=True).returncode == 0:
        print("Continuing earlier work: on its branch.")
    else:
        print("The earlier branch is gone: staying on the default branch.")


LIMIT_WORDS = re.compile(r"usage limit|plan limit|limit reached|hit your limit|rate limit|"
                         r"credit balance is too low|out of (?:extra usage )?credits", re.I)
LIMIT_RESET = re.compile(r"limit reached\|(\d{9,11})")


def limit_info(text):
    """(hit the Claude plan's limit, when it resets as epoch seconds or None) from the end of the action's output."""
    text = str(text or "")
    try:
        transcript = json.loads(text)
    except ValueError:
        transcript = []
        for line in text.splitlines():
            try:
                transcript.append(json.loads(line))
            except ValueError:
                continue
    events = transcript if isinstance(transcript, list) else [transcript]
    for event in reversed(events):
        if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        if isinstance(info, dict) and info.get("status") == "rejected":
            reset = info.get("resetsAt")
            return True, reset if type(reset) is int else None
        if isinstance(info, dict) and info.get("status") in ("allowed", "allowed_warning"):
            break
    tail = text[-3000:]
    if not LIMIT_WORDS.search(tail):
        return False, None
    found = LIMIT_RESET.search(tail)
    return True, int(found.group(1)) if found else None


def read_limit():
    """Did a failed run stop because the plan's usage limit was reached? Reads the action's output file."""
    if os.environ.get("CLAUDE_OUTCOME") == "success":
        return False, None
    path = os.path.join(os.environ.get("RUNNER_TEMP", ""), "claude-execution-output.json")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return limit_info(f.read())
    except OSError:
        return False, None


def report_claude_token_availability(post=dieter):
    """Claude's supported action output has no machine-readable token counters; record that fact once per run."""
    outcome = os.environ.get("CLAUDE_OUTCOME")
    if not outcome:
        return False
    runner = "claude_cloud" if os.environ.get("GITHUB_ACTIONS") == "true" else "claude_local"
    payload = {"provider": "anthropic", "runner": runner, "source_kind": "runner_unavailable",
               "availability": "unavailable", "unavailable_reason": "Runner exposes no token counters",
               "outcome": outcome}
    run_id = str(os.environ.get("GITHUB_RUN_ID") or "").strip()
    if run_id:
        payload["session_id"] = run_id
    try:
        post("POST", payload, "/token-usage")
        return True
    except Exception:
        return False


def model_from_execution_file(path):
    """The model Claude Code says it ran (Studio #215): the "model" of the run's system/init message in the
    claude-code-action execution file (a JSON list of messages, or one message per line). "" if it isn't there."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, TypeError, ValueError):
        return ""
    try:
        messages = json.loads(text)
    except ValueError:
        messages = []
        for line in text.splitlines():
            try:
                messages.append(json.loads(line))
            except ValueError:
                continue
    if isinstance(messages, dict):
        messages = [messages]
    for message in messages if isinstance(messages, list) else []:
        if isinstance(message, dict) and message.get("type") == "system" and isinstance(message.get("model"), str):
            return message["model"].strip()[:60]
    return ""


CONFIGURED = " (configured)"  # a model a setting asked for, not one the run was seen using (Studio #215)


def configured_label(model):
    """A configured model, marked so Dieter never shows it as the model that actually ran."""
    model = " ".join(str(model or "").split())
    return (model[:60 - len(CONFIGURED)] + CONFIGURED) if model else ""


def runner_model(out=None):
    """Which model ran this build (Studio #215). Only what the runner itself observed counts as the model: Claude
    Code's execution file, then DIETER_RUNNER_MODEL (the Codex worker sets it from Codex's own output). Failing those,
    a configured model (DIETER_RUNNER_MODEL_CONFIGURED, CLAUDE_MODEL) is sent marked "(configured)". The reply file is
    written by the AI and is never used for this. "" when nothing says: Dieter then shows "not reported"."""
    observed = model_from_execution_file(os.environ.get("CLAUDE_EXECUTION_FILE") or "") \
        or os.environ.get("DIETER_RUNNER_MODEL") or ""
    observed = " ".join(str(observed).split())[:60]
    if observed:
        return observed
    return configured_label(os.environ.get("DIETER_RUNNER_MODEL_CONFIGURED") or os.environ.get("CLAUDE_MODEL"))


def reply():
    report_claude_token_availability()
    run_url = os.environ.get("RUN_URL", "")
    try:
        with open(REPLY_FILE, encoding="utf-8") as f:
            out = json.load(f)
    except Exception:
        out = None
    if not isinstance(out, dict) or not str(out.get("reply") or "").strip():
        hit, reset = read_limit()
        print("Claude fallback: plan limit detected" if hit else "Claude fallback: no plan-limit signal detected")
        dieter("POST", {"status": "failed", "run_url": run_url, "plan_limit": hit, "limit_reset": reset,
                        "reply": "Claude Code didn't finish this one"
                                 + (" (the Claude plan's limit was reached: builds pause until it resets)" if hit else
                                    " (it ran out of time or hit an error)" if os.environ.get("CLAUDE_OUTCOME") != "success" else "")
                                 + ". Nothing was merged. Send it again, or say what to change."})
        return
    text, number = str(out["reply"]).strip(), out.get("pull_request")
    passed = False
    if number:
        # Tell Dieter about the pull request before waiting for CI. Build-system pull requests are held for
        # Curtis, so this callback lets Dieter create and push their merge item while the runner is still waiting.
        dieter("POST", {"status": "working", "pull_request": number,
                        "title": out.get("title") or "", "what": out.get("what") or ""})
        result = tests_result(number)
        passed = result == "passed"
        text += {"passed": f"\n\nTests passed. #{number} is in your For you list: say \"merge {number}\" when you want it.",
                 "failed": f"\n\nThe tests failed on #{number}. Say \"fix the tests on {number}\" and I'll sort it out.",
                 "": f"\n\nThe tests on #{number} are still running."}[result]
    merged = None if number else merged_pull_request(out.get("branch"))
    # Leave validation to Studio. Preserve explicit ownership and a null next_phase without adding missing keys.
    handoff = {key: out[key] for key in ("plan_phases", "phases_completed", "next_phase", "next_owner") if key in out}
    finish({**handoff, "status": "replied", "reply": text, "pull_request": number, "run_url": run_url,
                    "merged_pull_request": merged,
                    "runner_model": runner_model(),
                    "title": out.get("title") or "", "what": out.get("what") or "", "tests_passed": passed,
                    "branch": out.get("branch") or "", "notes": out.get("notes") or "",
                    "project": out.get("project") if isinstance(out.get("project"), dict) else None,
                    "report_status": out.get("report_status") or "", "status_note": out.get("status_note") or "",
                    "merge_into": out.get("merge_into"), "merge_text": out.get("merge_text") or "",
                    "execution_requirements": out.get("execution_requirements"),
                    "question": out.get("question") if isinstance(out.get("question"), (dict, str)) else None})
    print(f"Build {BUILD}: replied" + (f", pull request #{number}" if number else "") + ".")


def heard():
    """What he has said to this running build since it last looked; prints it for Claude. A stopped build exits."""
    try:
        got = dieter("GET", path="/messages")
    except Exception:
        return
    if got.get("stopped"):
        print("He stopped this build. Finish nothing more: stop now.")
        return
    for text in got.get("messages") or []:
        print(f"He says: {text}")


def progress():
    line = " ".join(sys.argv[2:]).strip()
    if BUILD.isdigit() and line:
        try:
            dieter("POST", {"progress": line})
        except Exception:
            pass  # a missed line never stops the build
    print("progress sent")
    if BUILD.isdigit():
        heard()


def claim():
    try:
        data = json.load(open(".dieter-claims.json"))
    except (OSError, ValueError):
        print("claim: write .dieter-claims.json first (a JSON list of paths)")
        sys.exit(1)
    claims = data.get("claims") if isinstance(data, dict) else data
    try:
        result = dieter("POST", {"claims": claims}, "/claims")
    except urllib.error.HTTPError as exc:
        result = json.loads(exc.read() or b"{}")
    if result.get("blocked_by"):
        held = ", ".join(f"build {b['build']} ({b['claim']})" for b in result["blocked_by"])
        print(f"blocked: {held} holds these files. Stop now; this build resumes when it finishes.")
        sys.exit(3)
    if not result.get("ok"):
        print("claim rejected: " + str(result.get("error", "unknown")))
        sys.exit(1)
    print("claimed: " + ", ".join(result.get("added") or ["(no change)"]))


def ask():
    """Post a question to him, then check every 15 seconds for his answer (up to DIETER_ASK_MINUTES, 10)."""
    question = sys.argv[2].strip() if len(sys.argv) > 2 else ""
    if not BUILD.isdigit() or not question:
        print("no answer")
        return
    try:
        if not dieter("POST", {"ask": {"question": question, "options": sys.argv[3:7]}}).get("ok"):
            print("no answer")
            return
    except Exception:
        print("no answer")
        return
    deadline = time.time() + float(os.environ.get("DIETER_ASK_MINUTES") or 10) * 60
    while time.time() < deadline:
        time.sleep(float(os.environ.get("DIETER_ASK_POLL") or 15))
        try:
            answer = dieter("GET", path="/answer").get("answer")
        except Exception:
            continue
        if answer:
            print(f"His answer: {answer}")
            return
        heard()
    print("no answer")


if __name__ == "__main__":
    {"fetch": fetch, "reply": reply, "progress": progress, "ask": ask, "claim": claim}[sys.argv[1]]()
