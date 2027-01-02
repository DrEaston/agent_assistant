"""Builds from the Chat page (docs/chat_plan.md, step 3): Claude Code answers in the same conversation.

When he asks for something built, fixed, approved or merged, Dieter starts the `claude-chat` GitHub workflow at once
(workflow_dispatch). It runs Claude Code on his Claude subscription; the run fetches the conversation from Dieter,
does the work (branch, tests, pull request), and posts its reply back here. Builds run on GitHub, so a Dieter deploy
or restart doesn't stop one; several can run at once.

The repository is public, so its Actions pages are too: nothing personal goes in the workflow's inputs (only a build
number). The run reads the conversation from Dieter with DIETER_BUILD_TOKEN, a secret GitHub masks; Claude's
transcript isn't printed. Messages sent while restricted memories were unlocked never leave Dieter.

Settings (environment): DIETER_GITHUB_TOKEN (a fine-grained token: this repository, Actions read and write) to start
the workflow; DIETER_BUILD_TOKEN (shared with the workflow) for its calls back.
"""

import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone

from database import get_current_user_id
from core.studio_areas import area_lock_key

from . import claims as claims_module
from . import build_caps, lanes, project_waits

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"
WORKFLOW = "claude-chat.yml"
REPO_WORKFLOW = "claude-build.yml"  # installed in each other repo a project lives in (scripts/install_claude_build.py)
STATUSES = {"starting": "Starting", "working": "Claude is working on it", "replied": "Claude replied",
            "failed": "Didn't finish", "stopped": "Stopped", "not_set_up": "Not set up yet", "queued": "Waiting its turn"}
MANUAL_READING_HOURS = 6  # a typed Claude usage reading older than this counts as unknown
MAX_RUNNING = 3  # Claude builds at once, across everything (docs/answer_restarts_plan.md, Decided)
CONTEXT_MESSAGES = 30
BRANCH_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")
FRESH = re.compile(r"\b(start fresh|start over|new pull request|new pr|from scratch)\b", re.I)
NAMED_PR = re.compile(r"(?:\bon|#|pull request|\bpr)\s*#?(\d{1,6})\b", re.I)
PROGRESS_GAP, PROGRESS_KEEP = 5, 30
# A build's own pull request named in its progress or notes ("Opened pull request #475", "PR #478 is open",
# "Draft pull request #472 is open", "PR 474 merged"). Lines that name another build's pull request as something
# to wait for are left out (Studio #197).
OWN_PR = re.compile(r"\b(?:pull request|PR)\s*#?\s*(\d{1,6})\b", re.I)
OTHER_PR = re.compile(r"\b(?:wait(?:s|ing)? (?:for|on)|depends? on|blocked (?:by|on)|after|behind|another|other)\b"
                      r"[^.;]{0,40}\b(?:pull request|PR)\s*#?\s*\d", re.I)
PR_URL = re.compile(r"/pull/(\d{1,6})\b")


def pr_number(value):
    """A pull request number from what a runner sends: 482, "482", "#482" or a GitHub pull request link. None
    otherwise (Studio #197: Duet sent links, which int() dropped)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value).strip()
    found = PR_URL.search(text) or re.fullmatch(r"#?\s*(\d{1,6})", text)
    number = int(found.group(1)) if found else 0
    return number or None


def pr_in_text(text, last=False):
    """The build's own pull request named in a progress line or notes, or None (Studio #197)."""
    text = str(text or "")
    if OTHER_PR.search(text):
        return None
    found = [int(m.group(1)) for m in OWN_PR.finditer(text) if int(m.group(1)) > 0]
    if not found:
        return None
    return found[-1] if last else found[0]


_BRANCH_BUILDERS = (
    ("deepseek/", lanes.DEEPSEEK),
    ("antigravity/", lanes.ANTIGRAVITY),
    ("codex/", lanes.CODEX),
    ("claude-duet/", lanes.CLAUDE_DUET),
    ("duet/", lanes.CLAUDE_DUET),
    ("claude/", lanes.CLAUDE),
)
_BODY_BUILDERS = {
    "deepseek": lanes.DEEPSEEK,
    "antigravity": lanes.ANTIGRAVITY,
    "codex": lanes.CODEX,
    "claude": lanes.CLAUDE,
    "claude code": lanes.CLAUDE,
    "claude duet": lanes.CLAUDE_DUET,
    "duet": lanes.CLAUDE_DUET,
}


def pull_request_builder(branch, body):
    """Standard explicit PR attribution across coding agents (Studio #380).

    GitHub's author is Curtis for externally created pull requests, so author identity is not evidence. Recognize a
    documented `<agent>/` branch prefix or a standalone `Built by: <Agent>` line in the PR body (Antigravity, Codex,
    Claude / Claude Code, Claude Duet); neither grants the builder any additional authority.
    """
    head = str(branch or "").strip().lower()
    for prefix, lane in _BRANCH_BUILDERS:
        if head.startswith(prefix):
            return lane
    match = re.search(
        r"(?im)^\s*Built by:\s*(DeepSeek|Antigravity|Codex|Claude\s+Code|Claude\s+Duet|Claude|Duet)\s*$",
        str(body or ""),
    )
    if match:
        key = " ".join(match.group(1).lower().split())
        return _BODY_BUILDERS.get(key, "")
    return ""


def _parse_github_time(value):
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
REDIRECT_SECONDS = 180  # a message the running build hasn't picked up this long: stop it and start again with it
STALE_SECONDS = 10 * 60  # a run that has not sent a heartbeat or progress update
PROGRESS_STALE_SECONDS = 20 * 60  # a live worker cannot hold a slot forever without useful progress (#254)
NARRATION_STALE_SECONDS = 90 * 60  # even a live worker must occasionally say what it is doing (#254 g)
IDLE_PER_DAY = 100  # builds the picker starts by itself in a day, across everything (Studio #69; 100 from Dec 6, his call)
IDLE_PER_PROJECT_DAY = 6  # doubled Dec 6, his call
REPORT_PER_DAY = 2  # non-progress runs; successful merged steps do not consume this loop budget
REPORT_MAX_PER_DAY = 10  # hard ceiling even when every step is making progress
PAUSE_DEFAULT, PAUSE_MAX = 3600, 8 * 86400  # when the plan limit's reset time is unknown, or absurd
PICKER_ZONE = "America/Phoenix"
CODEX_ALIVE = 300  # a Codex worker that checked in this recently counts as running (docs/codex_fallback_plan.md)
LOCAL_REPO_ALLOWLIST = {"dieter-research", "calcium-explorer", "residency-study"}
CODEX_SLOTS_MAX = 2  # Codex builds one PC may run at once (Studio #175, docs/pc_codex_slots_plan.md)
SLOT_ID = re.compile(r"^(.+)/slot-(\d{1,2})$")
LEASE_LOST = "lease_lost"  # a Codex build taken back after its worker went quiet (Studio #180): nothing it sends counts
FAILURE_REASONS = {"worker_timeout", "worker_exception", "lease_released", "lost_heartbeat", "hard_ceiling",
                   "provider_quota", "nonzero_exit", "tests_or_ci", "dependency_blocked", "claim_blocked", "cancelled",
                   "connector_or_network", "turn_failed", "turn_interrupted", "no_reply", "unknown"}
RECOVERY_DISPOSITIONS = {"retry_scheduled", "waiting_dependency", "waiting_claim", "intervention_required",
                         "completed_elsewhere", "none"}
FAILURE_PHASES = {"setup", "fetch", "agent", "tests", "ci", "reply", "reconcile", "scheduler", "unknown"}
_SECRET_EVIDENCE = re.compile(r"(?i)(?:authorization\s*:\s*(?:bearer\s+)?|(?:token|secret|password|api[_-]?key)\s*[=:]\s*)\S+|https?://\S*[?&](?:x-goog-signature|signature|sig|token|key)=[^\s&]+")
_EXCEPTION_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,99}$")
# Claude's limit doesn't always say so in words (Dec 6: ten builds failed in under a minute each, all read as ordinary
# failures, so nothing went to Codex). This many Claude builds in a row failing this fast counts as the limit.
QUICK_FAIL_SECONDS, LIMIT_STREAK, LIMIT_STREAK_WINDOW = 180, 3, 3600
GENERIC_FAIL = "didn't finish this one"  # the run's own words when Claude produced nothing (.github/scripts/dieter_chat.py)
FORGIVE_WINDOW = 24 * 3600  # how far back "Claude was out" clears quick failures from "failed twice"

SCHEMA = build_caps.SCHEMA + """
CREATE TABLE IF NOT EXISTS studio_step_links (
    report_id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    step_id INTEGER NOT NULL UNIQUE,
    step_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS dieter_chat_builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    request TEXT DEFAULT '',
    status TEXT DEFAULT 'starting',
    pull_request INTEGER,
    run_url TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_chat_builds_chat ON dieter_chat_builds (chat_id, id);
CREATE TABLE IF NOT EXISTS dieter_build_work (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    origin TEXT DEFAULT 'chat',
    origin_id INTEGER,
    branch TEXT DEFAULT '',
    pull_request INTEGER,
    state TEXT DEFAULT 'open',
    notes TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_build_work_origin ON dieter_build_work (origin, origin_id, id);
CREATE TABLE IF NOT EXISTS dieter_build_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    build_id INTEGER NOT NULL,
    text TEXT DEFAULT '',
    created_at REAL,
    delivered_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_build_messages_build ON dieter_build_messages (build_id, id);
CREATE TABLE IF NOT EXISTS dieter_chat_settings (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT DEFAULT '',
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS dieter_runner_pause_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, runner TEXT NOT NULL,
    action TEXT NOT NULL, pause_kind TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
    source TEXT NOT NULL, expires_at REAL DEFAULT 0, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dieter_runner_pause_events_user ON dieter_runner_pause_events (user_id, runner, id);
CREATE TABLE IF NOT EXISTS dieter_codex_workers (
    worker_id TEXT PRIMARY KEY, seen_at REAL NOT NULL, capabilities_json TEXT DEFAULT '{}',
    machine_id TEXT DEFAULT '', slot INTEGER DEFAULT 1, slots INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS dieter_build_executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, build_id INTEGER NOT NULL, worker_id TEXT DEFAULT '',
    provider TEXT DEFAULT '', attempt_token TEXT DEFAULT '', started_at REAL NOT NULL,
    ended_at REAL, outcome TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS dieter_build_executions_build ON dieter_build_executions (build_id, id);
CREATE TABLE IF NOT EXISTS dieter_deepseek_usage (
    execution_id INTEGER PRIMARY KEY, model TEXT NOT NULL, elapsed REAL NOT NULL, outcome TEXT NOT NULL,
    input_tokens INTEGER, output_tokens INTEGER, cache_read INTEGER, cache_write INTEGER, usd REAL, source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dieter_build_provider_exclusions (
    build_id INTEGER NOT NULL, provider_key TEXT NOT NULL, reason TEXT DEFAULT '', created_at REAL NOT NULL,
    PRIMARY KEY (build_id, provider_key)
);
CREATE TABLE IF NOT EXISTS studio_plan_phases (
    report_id INTEGER NOT NULL, phase_key TEXT NOT NULL, title TEXT DEFAULT '', position INTEGER NOT NULL,
    PRIMARY KEY (report_id, phase_key)
);
CREATE TABLE IF NOT EXISTS dieter_laptop_permits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, created_at REAL NOT NULL,
    expires_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending', build_id INTEGER, ended_at REAL
);
CREATE TABLE IF NOT EXISTS studio_build_phases (
    report_id INTEGER NOT NULL, phase_key TEXT NOT NULL, started_build_id INTEGER, completed_build_id INTEGER,
    started_at REAL, completed_at REAL, PRIMARY KEY (report_id, phase_key)
);
"""


def slot_identity(worker_id):
    """(machine, slot) for a worker id: "<host>/slot-<n>" is slot n of that PC; anything else is slot 1 of itself."""
    match = SLOT_ID.match(str(worker_id or ""))
    if match and int(match.group(2)) >= 1:
        return match.group(1), int(match.group(2))
    return str(worker_id or ""), 1


def sanitize_failure_evidence(payload):
    """Return the bounded safe failure contract; arbitrary runner text is not retained."""
    payload = payload if isinstance(payload, dict) else {}
    reason, phase = str(payload.get("reason") or "unknown"), str(payload.get("phase") or "unknown")
    disposition = str(payload.get("recovery_disposition") or "intervention_required")
    try:
        exit_code = int(payload["exit_code"]) if payload.get("exit_code") is not None else None
    except (TypeError, ValueError):
        exit_code = None
    exception = str(payload.get("exception_type") or "")
    excerpt = " ".join(str(payload.get("stderr_excerpt") or "").replace("\x00", " ").split())
    return {"reason": reason if reason in FAILURE_REASONS else "unknown",
            "phase": phase if phase in FAILURE_PHASES else "unknown",
            "exit_code": exit_code if exit_code is not None and -255 <= exit_code <= 255 else None,
            "exception_type": exception if _EXCEPTION_NAME.fullmatch(exception) else "",
            "stderr_excerpt": _SECRET_EVIDENCE.sub("[redacted]", excerpt)[:500],
            "recovery_disposition": disposition if disposition in RECOVERY_DISPOSITIONS else "intervention_required"}


def failure_details(row):
    """Use the same safe readback for the Studio timeline and the pipeline connector."""
    evidence = sanitize_failure_evidence({"stderr_excerpt": row["failure_evidence_excerpt"],
                                          "exception_type": row["failure_exception_type"]})
    return {"failure_evidence_excerpt": evidence["stderr_excerpt"],
            "failure_exception_type": evidence["exception_type"]}


def build_label(build):
    if build.get("recovery_note"):
        return build["recovery_note"]
    status = build["status"]
    label = STATUSES.get(status, status)
    lane = build.get("builder_lane") or build.get("model")
    if lane:
        from core.chat import lanes
        runner = lanes.label(lane)
        return label.replace("Claude Code", runner).replace("Claude", runner)
    return label


def ready():
    """What's missing before builds can start ([] when they can)."""
    return [name for name in ("DIETER_GITHUB_TOKEN", "DIETER_BUILD_TOKEN") if not (os.getenv(name) or "").strip()]


def token_ok(given):
    secret = (os.getenv("DIETER_BUILD_TOKEN") or "").strip()
    return bool(secret) and hmac.compare_digest(secret.encode(), str(given or "").encode())


def _default_branch(repo, headers):
    """The branch a repo's workflows run from (some of his repos use master); main if GitHub doesn't say."""
    import httpx

    try:
        r = httpx.get(f"https://api.github.com/repos/{repo}", headers=headers, timeout=10)
        branch = r.json().get("default_branch") if r.status_code == 200 else None
    except Exception:
        branch = None
    return branch if isinstance(branch, str) and branch else "main"


def _dispatch(build_id, repo=None):
    """Start the workflow for this build: claude-chat here, or claude-build in the project's own repo (`repo` is
    owner/repo). Raises with a short reason when GitHub says no."""
    import httpx

    target, workflow = (repo, REPO_WORKFLOW) if repo else (REPO, WORKFLOW)
    headers = {"Authorization": f"Bearer {os.getenv('DIETER_GITHUB_TOKEN', '').strip()}",
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    r = httpx.post(f"https://api.github.com/repos/{target}/actions/workflows/{workflow}/dispatches", timeout=10,
                   headers=headers, json={"ref": _default_branch(target, headers) if repo else "main",
                                          "inputs": {"build_id": str(int(build_id))}})
    if r.status_code != 204:
        raise RuntimeError(f"GitHub said {r.status_code}")


# Read by Claude Code with the conversation (the workflow's prompt says to read this file).
FOLLOW_UP_NOTE = (
    "Follow-ups: if \"work\" is here with \"continue\": true, this continues earlier work and you are already on its "
    "branch. Read its \"notes\" (where you left off), `git log main..HEAD` and the pull request (`gh pr view`) first, "
    "push new commits to that branch (don't open another pull request), and update the pull request description if "
    "what it does changed. Say in your reply which pull request you continued and what you changed this time. If "
    "\"work\" is missing but \"last_work\" is here, that earlier work was merged or closed: start a new branch from "
    "main, using its notes only to know what \"it\" or \"that\" means. A hello, or a question with nothing to build, "
    "is just answered (no branch). Besides reply, pull_request, title and what, .dieter-reply.json also takes "
    "\"branch\" (the branch you pushed, or null) and \"notes\" (where you left off for the next run: what's done, "
    "what's left, any decision he made; short; nothing personal). When \"project\" is here, .dieter-reply.json also "
    "takes \"project\": {\"note\": what you did, a sentence or two; \"add_actions\": [next steps]; \"done_actions\": "
    "[exact text of open actions you finished]; \"waiting_on\": \"nobody\", \"claude\" if more agent work is "
    "coming, or \"you\" if the next step is Curtis's; \"waiting_note\": the one-line action when waiting_on is \"you\"; "
    "\"question\": only if you need him, one short question (it goes to him with a push); \"minutes\": about how long "
    "it takes him}. Dieter applies it to the project. "
    "Stuck on him on a Studio report: if you stop because you need his decision "
    "or something only he can do, also put it in .dieter-reply.json as \"question\": {\"question\": one short "
    "question, \"options\": [2-4 short answers he can tap], \"recommended\": the option you'd pick, word for word, "
    "\"context\": a sentence he needs}. It goes in his For you list with a push; a question only in your reply gets "
    "lost. One question per decision is best; send the most important one. "
    "On a Studio report, also say where it stands with \"report_status\" and \"status_note\": \"done\" when "
    "everything in it is merged and live (check with gh that its pull requests are merged and the latest deploy "
    "succeeded; the note says what you checked, what you couldn't, and \"reopen if ...\"), \"waiting\" only when "
    "you also send a \"question\" for him, or \"in_progress\" when another build can continue. "
    "List only the next step's \"execution_requirements\" when needed ("
    "\"pc_repo\" for a local checkout, \"needs_gpu\" for local GPU tests, \"dieter_connector\" only for "
    "live Dieter tool calls, and \"machine:<name>\" for one known PC by lowercase worker hostname "
    "when the step must run there). Use [] to clear previous requirements. Lab code fixes and local GPU tests alone need no connector. Separate live "
    "verification into a later step when possible. Do not use "
    "\"needs_session\" for new replies. Never leave a report Waiting on him without a question. "
    "For every Studio reply also set \"next_owner\" to \"agent\" when another coding build can act now, \"curtis\" "
    "when the open question or required action is his, or \"external\" when a dependency outside the coding agents "
    "must happen first. Use the field instead of relying on prose such as 'next agent step'. "
    "For a report with structured plan progress, .dieter-chat.json includes plan_progress. Return plan_phases "
    "(ordered key/title objects on the first structured reply), phases_completed (ordered keys completed in this "
    "build), and next_phase (the first unfinished key or null). Completing one phase is progress, not a reason to "
    "end: keep going on the same branch and pull request unless a real blocker or hard run cap stops you. "
    "Add or update an automated unit test for bug fixes or new behavior before reporting a report done. "
    "Progress lines: he sees them on the Now screen while "
    "you work. Post one with `python .github/scripts/dieter_chat.py progress \"<line>\"` (one plain sentence under "
    "100 characters, no code, nothing personal): first the plan, before you change any file (what you understood, "
    "where the change goes, what you're leaving out); then when you choose between two ways or leave something out, "
    "when tests fail and what you try, and when you open or update the pull request (name it: \"Opened pull request #N\"). "
    "Asking him mid-build: if you need his decision to go on (not for passwords, keys or spending money), run "
    "`python .github/scripts/dieter_chat.py ask \"<one short question>\" \"<choice>\" \"<choice>\"` (choices "
    "optional). It waits up to 10 minutes and prints his answer: carry on with it. If it prints \"no answer\", "
    "write your notes (asked what, stopped before what), push your branch, and finish with the question as your "
    "reply; his answer will continue this same work in a new run. "
    "He can redirect you while you work: both `progress` and `ask` print \"He says: ...\" when he sent a message. "
    "Post a progress line after every real step (so you hear him within a minute), change course to what he says, "
    "and commit and push to your branch after each step (small \"work in progress\" commits; he can stop you any "
    "time and what's pushed is kept). Notes go in .dieter-reply.json at the end. Open the pull request as a draft "
    "(`gh pr create --draft`) and run `gh pr ready` only in your last step. "
    "File claims: before your first edit to the repository, write .dieter-claims.json (a JSON list of the files or "
    "folders you expect to change; folders end with /; shared areas by name: navigation, notifications, "
    "build-scheduler, service-worker) and run `python .github/scripts/dieter_chat.py claim`; run it again if you "
    "need more files. If it prints \"blocked\", stop at once: another build holds those files and this one "
    "resumes later. Never commit .dieter-claims.json.")


def _pr_state(work):
    """'open', 'merged' or 'closed' for a piece of work's pull request (None when GitHub can't say)."""
    import httpx

    headers = {"Authorization": f"Bearer {os.getenv('DIETER_GITHUB_TOKEN', '').strip()}",
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    repo = work.get("repo") or REPO
    base = f"https://api.github.com/repos/{repo}/pulls"
    if work.get("pull_request"):
        r = httpx.get(f"{base}/{int(work['pull_request'])}", headers=headers, timeout=10)
        pr = r.json() if r.status_code == 200 else None
    elif work.get("branch"):
        r = httpx.get(base, params={"head": f"{repo.split('/')[0]}:{work['branch']}", "state": "all"},
                      headers=headers, timeout=10)
        found = r.json() if r.status_code == 200 else []
        pr = found[0] if found else None
    else:
        return None
    if not pr:
        return None
    return "merged" if pr.get("merged_at") else ("open" if pr.get("state") == "open" else "closed")


def _github_headers():
    return {"Authorization": f"Bearer {os.getenv('DIETER_GITHUB_TOKEN', '').strip()}",
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def _cancel(run_url, repo=None):
    """Cancel a GitHub Actions run (its page address ends .../actions/runs/<number>). Raises when GitHub says no."""
    import httpx

    found = re.search(r"/actions/runs/(\d+)", str(run_url or ""))
    if not found:
        raise RuntimeError("no run to cancel")
    r = httpx.post(f"https://api.github.com/repos/{repo or REPO}/actions/runs/{found.group(1)}/cancel",
                   headers=_github_headers(), timeout=10)
    if r.status_code not in (202, 409):  # 409: it had already finished
        raise RuntimeError(f"GitHub said {r.status_code}")


def _find_branch(build_id, repo=None):
    """The branch a chat build pushed (chat-<build>-...), or '' when GitHub can't say."""
    import httpx

    r = httpx.get(f"https://api.github.com/repos/{repo or REPO}/git/matching-refs/heads/chat-{int(build_id)}-",
                  headers=_github_headers(), timeout=10)
    refs = r.json() if r.status_code == 200 else []
    names = [str(x.get("ref", ""))[len("refs/heads/"):] for x in refs if isinstance(x, dict)]
    return next((n for n in names if BRANCH_OK.match(n)), "")


# Set only from authenticated request context. Never retain cookies or OAuth credentials.
stop_context = contextvars.ContextVar("build_stop_context", default="")


def stop_tag(kind, identity):
    if not identity:
        return ""
    digest = hashlib.sha256(f"build-stop:{kind}:{identity}".encode()).hexdigest()
    return f"{kind} {digest[:12]}"


# Studio supplies the handler at configuration time. Standalone build stores have none.
on_github_merges = None


def voluntary_pick(candidates, starts, person_limit, project_limit):
    """Select among authorized jobs for ONE contributor/device under the queue lock.

    Starts are oldest first across all shares. Charge both people once per start,
    even after a failure. Within one priority, serve the least recently served
    requester first, then FIFO. Private builds never enter this queue.
    """
    people, projects, last = {}, {}, {}
    for turn, row in enumerate(starts):
        last[row["project"], row["priority"], row["requester"]] = turn
        if row["today"]:
            for person in {row["requester"], row["contributor"]}:
                people[person] = people.get(person, 0) + 1
            project = row["project"]
            projects[project] = projects.get(project, 0) + 1

    def order(job):
        key = job["project"], job["priority"], job["requester"]
        return -job["priority"], last.get(key, -1), job["id"]

    return min((j for j in candidates
                if projects.get(j["project"], 0) < project_limit
                and people.get(j["requester"], 0) < person_limit
                and people.get(j["contributor"], 0) < person_limit),
               key=order, default=None)


class Builds:
    # One reservation boundary for the in-process scheduler. Dieter uses one Python
    # process and one shared SQLite connection; the conditional UPDATE below is the
    # second guard against two simultaneous check-ins taking the same row.
    _reservation_lock = threading.RLock()

    def __init__(self, db, chats, dispatch=None, pr_state=None, cancel=None, find_branch=None):
        self.why_not = []  # why the last Always on pick started nothing
        self.db = db
        self.chats = chats  # ChatStore
        self.dispatch = dispatch or _dispatch
        self.pr_state = pr_state or _pr_state
        self.cancel = cancel or _cancel
        self.find_branch = find_branch or _find_branch
        self.claims = claims_module.ClaimStore(lambda: self.db.connect(), lambda: self.db._commit())

    def _conn(self):
        # Requests create separate Builds instances, so guard all column checks and
        # upgrades with the shared database lock until the schema is ready.
        def upgrade(conn):
            if "work_id" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN work_id INTEGER")
            if "project_id" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN project_id INTEGER")
            if "repo" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN repo TEXT DEFAULT ''")  # owner/repo it runs in
            if "repo" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_build_work)")}:
                conn.execute("ALTER TABLE dieter_build_work ADD COLUMN repo TEXT DEFAULT ''")
            if "progress" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN progress TEXT DEFAULT ''")
            have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}
            for column, kind in (("question", "TEXT DEFAULT ''"), ("answer", "TEXT DEFAULT ''"),
                                 ("private_step_id", "INTEGER"), ("step_key", "TEXT"),
                                 ("report_id", "INTEGER"), ("area", "TEXT DEFAULT ''"), ("rank", "INTEGER DEFAULT 1"),
                                 ("chained", "INTEGER DEFAULT 0"), ("chain_done", "INTEGER DEFAULT 0"),
                                 ("next_owner", "TEXT DEFAULT ''"),
                                 ("stop_source", "TEXT DEFAULT ''"), ("stopped_by", "TEXT DEFAULT ''"),
                                 ("stopped_at", "REAL"), ("restart_evidence", "TEXT DEFAULT ''"),
                                 ("idle", "INTEGER DEFAULT 0"), ("plan_limit", "INTEGER DEFAULT 0"),
                                 ("manual_start", "INTEGER DEFAULT 0"), ("queued_at", "REAL DEFAULT 0"),
                                 ("limit_lane", "TEXT DEFAULT ''"), ("transfer_day", "TEXT DEFAULT ''"),
                                 ("nothing_built", "INTEGER DEFAULT 0"), ("project_state", "TEXT DEFAULT ''"),
                                 ("project_wait", "TEXT DEFAULT ''"),
                                 ("model", "TEXT DEFAULT 'claude'"),
                                 ("runner_model", "TEXT DEFAULT ''"),  # the model the runner said it used (#215)
                                 ("github_pr", "INTEGER"), ("github_pr_state", "TEXT DEFAULT ''"),  # from GitHub (#215)
                                 ("github_merge_sha", "TEXT DEFAULT ''"), ("github_checked_at", "REAL DEFAULT 0"),
                                 ("report_done_after_merge", "INTEGER DEFAULT 0"),
                                 ("report_done_note", "TEXT DEFAULT ''"),
                                 ("outcome", "TEXT DEFAULT ''"), ("report_state", "TEXT DEFAULT ''"),
                                 ("blocked_on", "TEXT DEFAULT ''"),  # blocked_on: reports it said it waits for (#176)
                                 ("progress_at", "REAL DEFAULT 0"),
                                 ("narration_at", "REAL DEFAULT 0"),
                                 ("failure_reason", "TEXT DEFAULT ''"), ("failure_observed_at", "REAL DEFAULT 0"),
                                 ("failure_phase", "TEXT DEFAULT ''"), ("failure_exit_code", "INTEGER"),
                                 ("failure_exception_type", "TEXT DEFAULT ''"),
                                 ("failure_evidence_excerpt", "TEXT DEFAULT ''"),
                                 ("recovery_disposition", "TEXT DEFAULT 'none'"),
                                 ("recovery_note", "TEXT DEFAULT ''"),
                                 ("started_at", "REAL DEFAULT 0"), ("finished_at", "REAL DEFAULT 0")):
                if column not in have:  # report_id: the Studio report a build works on; chained: started by chaining;
                    conn.execute(f"ALTER TABLE dieter_chat_builds ADD COLUMN {column} {kind}")  # chain_done: 1 handled
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_private_step ON dieter_chat_builds(private_step_id) "
                         "WHERE private_step_id IS NOT NULL")
            if "claimed_by_worker" not in have:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN claimed_by_worker TEXT DEFAULT ''")
            if "builder_lane" not in have:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN builder_lane TEXT DEFAULT ''")
            if "lease_token" not in have:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN lease_token TEXT DEFAULT ''")
            if "lease_until" not in have:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN lease_until REAL DEFAULT 0")
            if "duet_reserved_until" not in have:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN duet_reserved_until REAL DEFAULT 0")
            execution_columns = {r[1] for r in conn.execute("PRAGMA table_info(dieter_build_executions)")}
            for column in ("requested_model", "observed_model"):
                if column not in execution_columns:
                    conn.execute(f"ALTER TABLE dieter_build_executions ADD COLUMN {column} TEXT")
            worker_have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_codex_workers)")}
            if "capabilities_json" not in worker_have:
                conn.execute("ALTER TABLE dieter_codex_workers ADD COLUMN capabilities_json TEXT DEFAULT '{}'")
            for column, kind in (("machine_id", "TEXT DEFAULT ''"), ("slot", "INTEGER DEFAULT 1"),
                                 ("slots", "INTEGER DEFAULT 1")):
                if column not in worker_have:  # Studio #175: one PC may run more than one slot
                    conn.execute(f"ALTER TABLE dieter_codex_workers ADD COLUMN {column} {kind}")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dieter_external_prs ("
                "user_id INTEGER NOT NULL, "
                "pull_request INTEGER NOT NULL, "
                "builder_lane TEXT NOT NULL, "
                "title TEXT DEFAULT '', "
                "branch TEXT DEFAULT '', "
                "state TEXT DEFAULT '', "
                "merge_sha TEXT DEFAULT '', "
                "url TEXT DEFAULT '', "
                "started_at REAL DEFAULT 0, "
                "ended_at REAL DEFAULT 0, "
                "updated_at REAL DEFAULT 0, "
                "PRIMARY KEY (user_id, pull_request))"
            )
            # Studio #508: pin the outstanding backup-lane installation once. A later
            # handoff can replace or clear the requirement, even after a restart.
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='studio_execution_requirements'").fetchone():
                marker = conn.execute(
                    "INSERT OR IGNORE INTO dieter_chat_settings(user_id,key,value) "
                    "SELECT user_id,'studio_508_routed','1' FROM app_feedback_reports "
                    "WHERE id=504 AND status='in_progress' AND title LIKE '%Antigravity%Bertha%'")
                if marker.rowcount:
                    saved = conn.execute(
                        "SELECT requirements_json FROM studio_execution_requirements WHERE report_id=504").fetchone()
                    required = set(json.loads(saved[0])) if saved else set()
                    if not any(r.startswith("machine:") for r in required):
                        required.update({"machine:bertha", "pc_repo"})
                        conn.execute(
                            "INSERT INTO studio_execution_requirements(report_id,requirements_json,updated_at) "
                            "VALUES (504,?,CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE SET "
                            "requirements_json=excluded.requirements_json, updated_at=CURRENT_TIMESTAMP",
                            (json.dumps(sorted(required)),))
            conn.execute("UPDATE dieter_chat_builds SET queued_at=created_at WHERE queued_at=0")
            conn.execute("CREATE TRIGGER IF NOT EXISTS dieter_enqueue AFTER INSERT ON dieter_chat_builds "
                         "WHEN NEW.queued_at=0 BEGIN UPDATE dieter_chat_builds SET queued_at=NEW.created_at "
                         "WHERE id=NEW.id; END")
            # Reconcile stored evidence even for builds outside GitHub's recent-pulls window.
            for row in conn.execute("SELECT DISTINCT user_id FROM dieter_chat_builds "
                                    "WHERE status IN ('failed','stopped')").fetchall():
                self._recover_merged(conn, row[0])
                self._recover_restarts(conn, row[0])
            self.db._commit()

        return self.db.run_schema_once("dieter_chat_builds", SCHEMA, upgrade)

    def _row(self, build_id):
        row = self._conn().execute("SELECT * FROM dieter_chat_builds WHERE id = ?", (int(build_id),)).fetchone()
        return dict(row) if row else None

    def plan_progress(self, report_id):
        """Structured plan state shared by runners and Now; empty for prose-only plans."""
        if not report_id:
            return {"phases": [], "completed": 0, "total": 0, "next_phase": None}
        rows = self._conn().execute(
            "SELECT p.phase_key, p.title, p.position, x.started_build_id, x.completed_build_id "
            "FROM studio_plan_phases p LEFT JOIN studio_build_phases x "
            "ON x.report_id=p.report_id AND x.phase_key=p.phase_key "
            "WHERE p.report_id=? ORDER BY p.position", (int(report_id),)).fetchall()
        phases = [dict(row) for row in rows]
        remaining = [phase for phase in phases if not phase.get("completed_build_id")]
        return {"phases": phases, "completed": len(phases) - len(remaining), "total": len(phases),
                "next_phase": remaining[0]["phase_key"] if remaining else None}

    def report_plan_complete(self, report_id):
        """True when no registered phase remains (reports without structured plans are complete here)."""
        return self.plan_progress(report_id)["next_phase"] is None

    def record_phase_reply(self, build_id, plan_phases=None, phases_completed=None, next_phase=None):
        """Register and validate ordered phase progress. Return an error instead of guessing."""
        build = self._row(build_id)
        if not build or not build.get("report_id"):
            return ""
        # A callback belongs to one build attempt. Once that attempt is stopped it may save
        # branch details, but it must never advance shared plan state.
        if build.get("status") == "stopped":
            return ""
        report_id = int(build["report_id"])
        if plan_phases:
            clean = []
            for position, phase in enumerate(plan_phases):
                if not isinstance(phase, dict):
                    return "plan_phases must contain objects with key and title"
                key = str(phase.get("key") or "").strip()[:80]
                title = " ".join(str(phase.get("title") or "").split())[:160]
                if not key or any(key == old[0] for old in clean):
                    return "plan phase keys must be non-empty and unique"
                clean.append((key, title, position))
            existing = self.plan_progress(report_id)["phases"]
            if existing and [row["phase_key"] for row in existing] != [row[0] for row in clean]:
                return "plan_phases cannot change after progress has been recorded"
            if not existing:
                self._conn().executemany(
                    "INSERT INTO studio_plan_phases (report_id,phase_key,title,position) VALUES (?,?,?,?)",
                    [(report_id, key, title, position) for key, title, position in clean])
                self.db._commit()
        progress = self.plan_progress(report_id)
        completed = [str(key).strip() for key in (phases_completed or []) if str(key).strip()]
        known = [phase["phase_key"] for phase in progress["phases"]]
        if completed and not known:
            return "phases_completed requires plan_phases on the first structured reply"
        if any(key not in known for key in completed):
            return "phases_completed contains an unknown phase key"
        already = {phase["phase_key"] for phase in progress["phases"] if phase.get("completed_build_id")}
        expected = [key for key in known if key not in already]
        if completed != expected[:len(completed)]:
            return "phases_completed must follow the stored plan order"
        projected_next = expected[len(completed)] if len(completed) < len(expected) else None
        stated_next = str(next_phase or "").strip() or None
        if stated_next != projected_next:
            return "next_phase must name the first unfinished phase (or be null when the plan is complete)"
        now = time.time()
        for key in completed:
            self._conn().execute(
                "INSERT INTO studio_build_phases (report_id,phase_key,started_build_id,completed_build_id,started_at,completed_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(report_id,phase_key) DO UPDATE SET "
                "completed_build_id=excluded.completed_build_id,completed_at=excluded.completed_at,"
                "started_build_id=COALESCE(studio_build_phases.started_build_id,excluded.started_build_id),"
                "started_at=COALESCE(studio_build_phases.started_at,excluded.started_at)",
                (report_id, key, int(build_id), int(build_id), now, now))
        if completed:
            self.db._commit()
        progress = self.plan_progress(report_id)
        if progress["next_phase"]:
            self._conn().execute(
                "INSERT INTO studio_build_phases (report_id,phase_key,started_build_id,started_at) VALUES (?,?,?,?) "
                "ON CONFLICT(report_id,phase_key) DO UPDATE SET "
                "started_build_id=COALESCE(studio_build_phases.started_build_id,excluded.started_build_id),"
                "started_at=COALESCE(studio_build_phases.started_at,excluded.started_at)",
                (report_id, progress["next_phase"], int(build_id), now))
            self.db._commit()
        return ""

    def report_eligibility(self, report_id):
        """The build-system gate shared by every way a Studio build can start.

        Approval requirements are created by Studio intake, but the runner owns the
        final check so queued cloud and laptop work cannot bypass them.
        """
        if not report_id:
            return {"eligible": True, "pending_approval": []}
        conn = self._conn()
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                             "AND name = 'studio_approval_requirements'").fetchone()
        rows = [] if not table else conn.execute(
            "SELECT approval_class, state, question_id FROM studio_approval_requirements "
            "WHERE report_id = ? AND state != 'approved' ORDER BY approval_class",
            (int(report_id),)).fetchall()
        pending = [dict(row) for row in rows]
        return {"eligible": not pending, "pending_approval": pending}

    def _lanes_table(self):
        """studio_report_lanes, made on first use, with the additive `source` column (Studio #217)."""
        conn = self._conn()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS studio_report_lanes (report_id INTEGER PRIMARY KEY, "
            "lane TEXT NOT NULL DEFAULT '', updated_at TEXT DEFAULT CURRENT_TIMESTAMP, "
            "source TEXT NOT NULL DEFAULT '')")
        if "source" not in {r[1] for r in conn.execute("PRAGMA table_info(studio_report_lanes)")}:
            conn.execute("ALTER TABLE studio_report_lanes ADD COLUMN source TEXT NOT NULL DEFAULT ''")
        return conn

    def report_lane(self, report_id):
        """The lane on a report's record, whoever set it: start() routes its next build there."""
        if not report_id:
            return ""
        row = self._lanes_table().execute(
            "SELECT lane FROM studio_report_lanes WHERE report_id = ?", (int(report_id),)).fetchone()
        return row[0] if row else ""

    def pinned_lane(self, report_id):
        """The lane Curtis chose for a report on its page, or "" (Studio #217). Dieter's own picks ("auto": Always on,
        the Duet spill) are where a build started, not a rule, so another runner may still take its queued build when
        that lane can't. Rows from before the source was kept count as his, except "codex": Always on wrote those
        for every report it started from Dec 15 (PR #562), which held queued work on a silent laptop."""
        if not report_id:
            return ""
        row = self._lanes_table().execute(
            "SELECT lane, source FROM studio_report_lanes WHERE report_id = ?", (int(report_id),)).fetchone()
        if not row or not row[0]:
            return ""
        lane, source = row[0], row[1] or ""
        if source == "curtis" or (source == "" and lane != lanes.CODEX):
            return lane
        return ""

    DUET_LEASE_SECONDS = 15 * 60
    STARTING_LEASE_SECONDS = 3 * 60  # unacknowledged /claim responses expire quickly; first heartbeat extends to 15m
    DUET_WAKE_MINUTE_UTC = 33
    DUET_WAKE_GRACE_SECONDS = 5 * 60

    @classmethod
    def duet_reservation_deadline(cls, now=None):
        """Five minutes after the next hourly Duet poll."""
        now = time.time() if now is None else float(now)
        current = datetime.fromtimestamp(now, timezone.utc)
        wake = current.replace(minute=cls.DUET_WAKE_MINUTE_UTC, second=0, microsecond=0)
        if current > wake:
            wake += timedelta(hours=1)
        return wake.timestamp() + cls.DUET_WAKE_GRACE_SECONDS

    def _duet_credit_until(self, user_id):
        """Retired UsageMonitor credit probe; returns 0 (use simple lane pause instead)."""
        return 0

    def duet_available(self, user_id):
        """Whether the Duet lane is unpaused."""
        return not self.provider_paused_until(user_id, lanes.CLAUDE_DUET)

    def duet_room(self, user_id):
        """Duet is capped at one queued or live attempt."""
        if not self.duet_available(user_id):
            return False
        row = self._conn().execute(
            "SELECT 1 FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
            "AND status IN ('queued','starting','working') LIMIT 1",
            (int(user_id), lanes.CLAUDE_DUET)).fetchone()
        return row is None

    def _set_report_lane(self, report_id, lane, source="auto"):
        """Dieter's own lane pick for a report (Studio #217: marked "auto", so it never passes for Curtis's)."""
        self._lanes_table().execute(
            "INSERT INTO studio_report_lanes (report_id,lane,updated_at,source) VALUES (?,?,CURRENT_TIMESTAMP,?) "
            "ON CONFLICT(report_id) DO UPDATE SET lane=excluded.lane,updated_at=CURRENT_TIMESTAMP,"
            "source=excluded.source", (int(report_id), str(lane or ""), str(source or "")))
        self.db._commit()

    def recover_duet(self, user_id, checking_worker=None):
        """Atomically return Duet attempts to the normal scheduler: a queued reservation once it lapses or the
        credit reading is unknown or ends first; a working attempt only once its lease has expired."""
        now = time.time()
        credit_until = self._duet_credit_until(user_id)
        rows = self._conn().execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
            "AND status IN ('queued','working') ORDER BY id",
            (int(user_id), lanes.CLAUDE_DUET)).fetchall()
        recovered = []
        for raw in rows:
            build = dict(raw)
            if build.get("transfer_day") == self._local_day():
                continue
            reserved_until = float(build.get("duet_reserved_until") or 0)
            stale = build["status"] == "queued" and reserved_until <= now
            expired = (build["status"] == "working" and build["lease_until"] <= now)
            credit_ended = credit_until <= max(now, reserved_until)
            if build["status"] == "working":
                # A live lease stays with Duet whatever the credit reading says (Studio #172): an unknown reading
                # only stops new Duet work. The attempt comes back once its lease has expired.
                if not expired:
                    continue
            elif not credit_ended and not stale:
                continue
            checking_worker_can_run = (checking_worker is not None
                                       and self._worker_can_run(build, checking_worker))
            recent_worker_can_run = any(
                self._worker_can_run(build, capabilities) for _, capabilities in self._recent_workers())
            fallback = (lanes.CODEX if not self.codex_paused_until(user_id)
                        and (checking_worker_can_run or recent_worker_can_run)
                        else self.background_runner(user_id))
            conn = self._conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                changed = conn.execute(
                    "UPDATE dieter_chat_builds SET status='queued', model=?, builder_lane=?, "
                    "claimed_by_worker='',lease_token='',lease_until=0,duet_reserved_until=0,updated_at=? "
                    "WHERE id=? AND user_id=? AND builder_lane=? AND status=? AND lease_until=? "
                    "AND duet_reserved_until=?",
                    (fallback, fallback, now, build["id"], int(user_id), lanes.CLAUDE_DUET,
                     build["status"], build["lease_until"], reserved_until)).rowcount
                if changed:
                    conn.execute(
                        "INSERT INTO studio_report_lanes (report_id,lane,updated_at,source) "
                        "VALUES (?,'',CURRENT_TIMESTAMP,'auto') "
                        "ON CONFLICT(report_id) DO UPDATE SET lane='',updated_at=CURRENT_TIMESTAMP,source='auto'",
                        (build["report_id"],))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            if changed:
                recovered.append(build["id"])
        return recovered

    def duet_claim(self, worker_id, model="", report_id=None):
        """Atomically lease one queued Duet attempt, optionally naming its Studio report."""
        user_id, now = get_current_user_id(), time.time()
        worker_id = str(worker_id or "").strip()[:100]
        if not user_id or not worker_id:
            return None
        conn = self._conn()
        if report_id:
            if (self.failed_twice(report_id=report_id)
                    or self._count("report_id = ?", (int(report_id),)) >= REPORT_MAX_PER_DAY
                    or self._report_non_progress_count(report_id) >= REPORT_PER_DAY
                    or self._recent_empty("report_id", report_id) >= EMPTY_PER_HOUR):
                return None
            held = conn.execute(
                "SELECT report_id FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
                "AND status='working' AND claimed_by_worker=? AND lease_until>? ORDER BY id LIMIT 1",
                (user_id, lanes.CLAUDE_DUET, worker_id, now)).fetchone()
            if held and int(held["report_id"] or 0) != int(report_id):
                return None
        if not self.duet_available(user_id):
            # Unknown or ended credit: no new Duet work, but a worker keeps the live lease it already holds.
            target_sql = " AND report_id=?" if report_id else ""
            target_params = (report_id,) if report_id else ()
            active = conn.execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? AND status='working' "
                "AND claimed_by_worker=? AND lease_until>?" + target_sql + " ORDER BY id LIMIT 1",
                (user_id, lanes.CLAUDE_DUET, worker_id, now, *target_params)).fetchone()
            return self._row(active["id"]) if active else None
        # Studio #217 (ChatGPT's review 68 of #590): Duet chooses and takes its build under the same lock the laptop's
        # claim and Claude Code's share_backlog take, and checks collisions again against a fresh list of what's
        # going right before the write, so a build another lane started meanwhile can't end up beside one that
        # shares its files, area, repo or conversation.
        with self._reservation_lock:
            return self._duet_claim_locked(conn, user_id, worker_id, now, model, report_id)

    def _duet_claim_locked(self, conn, user_id, worker_id, now, model, report_id=None):
        report_id = int(report_id) if report_id else None
        report_filter = " AND report_id=?" if report_id else ""
        params = (user_id, lanes.CLAUDE_DUET, now, report_id) if report_id else (
            user_id, lanes.CLAUDE_DUET, now)
        candidates = conn.execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
            "AND (status='queued' OR (status='working' AND lease_until<=?))" + report_filter +
            " ORDER BY rank, id", params).fetchall()
        if report_id and not candidates:
            candidates = conn.execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id=? AND report_id=? "
                "AND (status='queued' OR (status='working' AND lease_until<=?)) ORDER BY id DESC LIMIT 1",
                (user_id, report_id, now)).fetchall()
        eligible = [dict(row) for row in candidates
                    if (report_id or self.report_lane(row["report_id"]) == lanes.CLAUDE_DUET)
                    and self.can_run(dict(row), lanes.CLAUDE_DUET, user_id)
                    and self._report_may_start(dict(row), lanes.CLAUDE_DUET)
                    and not self.claim_blockers(user_id, self._claims_for(dict(row)), exclude=row["id"])]
        # Studio #196: with nothing assigned to Duet, a ready build waiting behind a busy Codex comes to Duet.
        spill = [] if eligible or report_id else self._duet_spill_candidates(user_id, worker_id, now)
        if spill:
            going = self.running(user_id)
            spill = [build for build in spill if not self._blocked(build, going)]
        moved = False
        claimed = False
        conn.execute("BEGIN IMMEDIATE")
        try:
            active_target_sql = " AND report_id=?" if report_id else ""
            active_target_params = (report_id,) if report_id else ()
            active = conn.execute(
                "SELECT id FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
                "AND status='working' AND claimed_by_worker=? AND lease_until>?" + active_target_sql +
                " ORDER BY id LIMIT 1",
                (user_id, lanes.CLAUDE_DUET, worker_id, now, *active_target_params)).fetchone()
            if active:
                build_id = active["id"]
            else:
                build_id = None
                for candidate in eligible:
                    token = secrets.token_urlsafe(24)
                    lane_guard = "" if report_id else "builder_lane=? AND "
                    values = (lanes.CLAUDE_DUET, lanes.CLAUDE_DUET, worker_id, token,
                              now + self.DUET_LEASE_SECONDS, now, candidate["id"])
                    if not report_id:
                        values += (lanes.CLAUDE_DUET,)
                    values += (now,)
                    changed = conn.execute(
                        "UPDATE dieter_chat_builds SET status='working', model=?, builder_lane=?, claimed_by_worker=?, "
                        "lease_token=?, lease_until=?, updated_at=? WHERE id=? AND "
                        + lane_guard + "(status='queued' OR (status='working' AND lease_until<=?))",
                        values).rowcount
                    if changed:
                        build_id = candidate["id"]
                        claimed = True
                        break
                for candidate in spill if build_id is None else ():
                    # Only a build Codex hasn't reserved moves: a reservation sets status 'starting' (and a worker),
                    # so this guard and Codex's own (status='queued') can't both win.
                    token = secrets.token_urlsafe(24)
                    changed = conn.execute(
                        "UPDATE dieter_chat_builds SET status='working', model=?, builder_lane=?, "
                        "claimed_by_worker=?, lease_token=?, lease_until=?, duet_reserved_until=0, transfer_day=?, updated_at=? "
                        "WHERE id=? AND user_id=? AND builder_lane=? AND status='queued' "
                        "AND COALESCE(claimed_by_worker,'')=''",
                        (lanes.CLAUDE_DUET, lanes.CLAUDE_DUET, worker_id, token, now + self.DUET_LEASE_SECONDS,
                         self._local_day(), now, candidate["id"], user_id, lanes.CODEX)).rowcount
                    if changed:
                        conn.execute(
                            "INSERT INTO studio_report_lanes (report_id,lane,updated_at,source) "
                            "VALUES (?,?,CURRENT_TIMESTAMP,'auto') ON CONFLICT(report_id) DO UPDATE SET "
                            "lane=excluded.lane,updated_at=CURRENT_TIMESTAMP,source='auto'",
                            (int(candidate["report_id"]), lanes.CLAUDE_DUET))
                        build_id, moved, claimed = candidate["id"], True, True
                        break
                if build_id is None:
                    conn.rollback()
                    return None
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        if claimed:
            self._start_execution(build_id, lanes.CLAUDE_DUET, worker_id, token, now)
        self.record_runner(build_id, lanes.CLAUDE_DUET, model)
        if moved:
            self.add_progress(build_id, "Moved from Codex's queue to Claude Duet: Codex had no free slot for it.")
        return self._row(build_id)

    def record_duet_review(self, chat_id, report_id, worker_id, result, started_at, ended_at, model=""):
        """Record review-only Duet work as a completed execution on the existing timeline."""
        user_id = get_current_user_id()
        started_at, ended_at = float(started_at), float(ended_at)
        if not user_id or ended_at < started_at:
            return None
        result = " ".join(str(result or "").split())[:200]
        worker_id = str(worker_id or "").strip()[:100]
        if not result or not worker_id:
            return None
        progress = json.dumps([{"at": ended_at, "line": result}])
        cur = self._conn().execute(
            "INSERT INTO dieter_chat_builds "
            "(chat_id,user_id,request,status,created_at,updated_at,report_id,model,builder_lane,"
            "claimed_by_worker,progress,progress_at,started_at,finished_at,outcome,runner_model) "
            "VALUES (?,?,?,'replied',?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(chat_id), int(user_id), "Review-only work", started_at, ended_at, int(report_id),
             lanes.CLAUDE_DUET, lanes.CLAUDE_DUET, worker_id, progress, ended_at, started_at, ended_at,
             "checked", " ".join(str(model or "").split())[:60]))
        self.db._commit()
        build_id = cur.lastrowid
        self._start_execution(build_id, lanes.CLAUDE_DUET, worker_id, "review-only", started_at)
        self._finish_execution(build_id, "checked", ended_at)
        return self._row(build_id)

    def provider(self, user_id, provider_key):
        """One configured runner provider, or None."""
        key = str(provider_key or "").strip()[:60]
        record = lanes.PROVIDERS.get(key)
        return dict(record) if record and record.get("switch", "on") == "on" else None

    def runner_claim(self, provider_key, worker_id, model="", capabilities=None):
        """Shared atomic claim for every lane.

        Claims builds assigned to `provider_key` first, then unassigned (`''` / `'any'`) queued builds
        not pinned to another lane, enforcing area locks and pause gates.
        """
        user_id = get_current_user_id()
        provider_key = str(provider_key or "").strip()[:60]
        worker_id = str(worker_id or "").strip()[:100]
        provider = self.provider(user_id, provider_key) if user_id else None
        if not provider or provider.get("gets_work") != "claims" or not worker_id:
            return None
        if self.provider_paused_until(user_id, provider_key):
            return None
        if provider_key == lanes.CLAUDE_DUET:
            return self.duet_claim(worker_id, model)
        if provider_key == lanes.CODEX:
            result = self.codex_work({**(capabilities or {}), "worker_id": worker_id, "model": model,
                                      "attempts": True})
            return self._row(result["build"]) if result.get("build") else None
        with self._reservation_lock:
            return self._pull_claim_locked(user_id, provider_key, worker_id, model, capabilities)

    def _pull_claim_locked(self, user_id, provider_key, worker_id, model, capabilities):
        raw_capabilities = capabilities if isinstance(capabilities, dict) else {}
        now = time.time()
        conn = self._conn()
        claimed_token = ""
        conn.execute("BEGIN IMMEDIATE")
        try:
            active = conn.execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? AND status='working' "
                "AND claimed_by_worker=? AND lease_until>? ORDER BY id LIMIT 1",
                (user_id, provider_key, worker_id, now)).fetchone()
            def eligible(row):
                if provider_key != lanes.DEEPSEEK:
                    return True
                verified = raw_capabilities.get("public_repos", ["DrEaston/agent_assistant"])
                return (self._deepseek_allowed(row) and isinstance(verified, list)
                        and (row.get("repo") or REPO) in verified
                        and (not raw_capabilities.get("report_id")
                             or row.get("report_id") == raw_capabilities["report_id"]))

            # Repeat polls skip new reservations. Recheck the current project home
            # before returning a lease that may now refer to local work.
            if active and provider_key == lanes.ANTIGRAVITY and not self._worker_can_run(
                    dict(active), self._antigravity_repo_only(raw_capabilities)):
                conn.rollback()
                return None
            if active and not eligible(dict(active)):
                conn.rollback()
                return None
            build_id = active["id"] if active else None
            if build_id is None:
                rows = conn.execute(
                    "SELECT * FROM dieter_chat_builds WHERE user_id=? "
                    "AND (builder_lane=? OR builder_lane IN ('', 'any')) "
                    "AND id NOT IN (SELECT build_id FROM dieter_build_provider_exclusions WHERE provider_key=?) "
                    "AND (status='queued' OR (status='working' AND lease_until<=?)) "
                    "ORDER BY CASE WHEN builder_lane=? THEN 0 ELSE 1 END, rank, id",
                    (user_id, provider_key, provider_key, now, provider_key)).fetchall()
                if provider_key == lanes.ANTIGRAVITY:
                    rows = list(rows) + [b for b in self._backlog_for(user_id, now)
                                         if b["builder_lane"] == lanes.CODEX]
                for raw in rows:
                    row = dict(raw)
                    if row.get("builder_lane") == lanes.CODEX and provider_key == lanes.ANTIGRAVITY:
                        row["builder_lane"] = ""
                        row["limit_lane"] = lanes.CODEX
                    if not eligible(row) or not self.runner_may_claim(row, provider_key, capabilities):
                        continue
                    reservation = build_caps.reserve(self, row, provider_key, now)
                    if not reservation:
                        continue
                    token = secrets.token_urlsafe(24)
                    changed = conn.execute(
                        "UPDATE dieter_chat_builds SET status='working',model=?,builder_lane=?,claimed_by_worker=?,"
                        "lease_token=?,lease_until=?,updated_at=?,transfer_day=?,limit_lane='',plan_limit=0 WHERE id=? "
                        "AND builder_lane=? "
                        "AND (status='queued' OR (status='working' AND lease_until<=?))",
                        (provider_key, provider_key, worker_id, token, now + self.DUET_LEASE_SECONDS, now,
                         self._claimed_day(row, provider_key), row["id"], raw["builder_lane"], now)
                    ).rowcount
                    if changed:
                        build_id = row["id"]
                        claimed_token = token
                        break
                    conn.execute("DELETE FROM dieter_daily_starts WHERE id=?", (reservation,))
            if build_id is None:
                conn.rollback()
                return None
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        if claimed_token:
            requested = str(model or "").removesuffix(" (configured)") if provider_key == lanes.ANTIGRAVITY else ""
            if not lanes.antigravity_company(requested):
                requested = ""
            self._start_execution(build_id, provider_key, worker_id, claimed_token, now, requested)
            if provider_key == lanes.ANTIGRAVITY:
                # A retry must not inherit the previous attempt's observed model.
                self._set(build_id, runner_model=f"{requested} (configured)" if requested else "not reported")
        if provider_key != lanes.ANTIGRAVITY:
            self.record_runner(build_id, provider_key, model)
        return self._row(build_id)

    def runner_may_claim(self, build, provider_key, capabilities=None):
        """Apply lane pin, dependency, capability, collision, and pause gates before leasing work."""
        user_id = int((build or {}).get("user_id") or 0)
        lane = (build or {}).get("builder_lane") or ""
        raw_caps = capabilities if isinstance(capabilities, dict) else {}
        if provider_key == lanes.ANTIGRAVITY:
            clean_caps = self._antigravity_repo_only(raw_caps)
        elif provider_key == lanes.DEEPSEEK:
            clean_caps = self._deepseek_capabilities(user_id)
        else:
            clean_caps = self._clean_capabilities(raw_caps, on_pc=raw_caps.get("on_pc") is True)
        if (not build or build.get("status") not in ("queued", "working")
                or (lane not in (provider_key, "", "any"))
                or ((build.get("limit_lane") or build.get("transfer_day"))
                    and not self._transfer_allowed(build, provider_key))
                or (build.get("limit_lane") and len(self.running(user_id)) >= MAX_RUNNING)
                or not self._report_may_start(build, provider_key)
                or not self._worker_can_run(build, clean_caps)
                or self._blocked(build, [b for b in self.running(user_id) if b["id"] != build.get("id")])):
            return False
        option = next((item for item in self.provider_options(
            build, user_id, claiming=True, claiming_capabilities=clean_caps)
                       if item["provider"] == provider_key), None)
        return bool(option and option["can_run"])

    def runner_renew(self, provider_key, build_id, lease_token, worker_id, progress=""):
        """Renew only the exact provider/worker/attempt tuple that owns this lease."""
        now = time.time()
        changed = self._conn().execute(
            "UPDATE dieter_chat_builds SET lease_until=?,updated_at=? WHERE id=? AND user_id=? "
            "AND builder_lane=? AND status IN ('starting','working') AND claimed_by_worker=? "
            "AND lease_token=? AND lease_until>?",
            (now + self.DUET_LEASE_SECONDS, now, int(build_id), get_current_user_id(),
             str(provider_key or "")[:60], str(worker_id or "")[:100], str(lease_token or ""), now)).rowcount
        self.db._commit()
        if changed and progress:
            self.add_progress(build_id, progress)
        return bool(changed)

    def runner_release(self, provider_key, build_id, lease_token, worker_id, reason="", capability=False):
        """Give an owned attempt back. Capability releases keep this provider from receiving it again."""
        if not self.runner_renew(provider_key, build_id, lease_token, worker_id):
            return False
        reason = " ".join(str(reason or "Not buildable").split())[:180]
        if capability:
            self._conn().execute(
                "INSERT OR REPLACE INTO dieter_build_provider_exclusions "
                "(build_id,provider_key,reason,created_at) VALUES (?,?,?,?)",
                (int(build_id), str(provider_key or "")[:60], reason, time.time()))
        self.add_progress(build_id, "Released: " + reason)
        self.claims.release(build_id)
        self._set(build_id, status="queued", claimed_by_worker="", lease_token="", lease_until=0)
        self._finish_execution(build_id, "released")
        return True

    @staticmethod
    def _local_day():
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime.fromtimestamp(time.time(), ZoneInfo(PICKER_ZONE)).date().isoformat()

    def _transfer_allowed(self, build, destination):
        """A limit releases the attempt. Only an actual change of runner spends today's move."""
        source = build.get("limit_lane") or build.get("builder_lane")
        if source == destination:
            return True
        if build.get("transfer_day") == self._local_day():
            return False
        if destination != lanes.CODEX:
            needs = self._requirements_for(build)
            if not needs or needs[1] or needs[0] & {"pc_repo", "needs_gpu", "gpu", "on_pc"}:
                return False
        return not self._conn().execute(
            "SELECT 1 FROM dieter_build_provider_exclusions WHERE build_id=? AND provider_key=?",
            (build["id"], destination)).fetchone()

    def _claimed_day(self, build, destination):
        source = build.get("limit_lane") or build.get("builder_lane")
        return self._local_day() if source and source != destination else build.get("transfer_day", "")

    def _codex_cannot_start(self, user_id, build=None):
        """Codex can't start another build now: it's paused, no worker is checked in, or its running builds already
        fill every live slot (Studio #196)."""
        if self.codex_paused_until(user_id) or not build_caps.room(self, build or {"user_id": user_id}, lanes.CODEX):
            return True
        machines = self._live_machines()
        if not machines:
            return True
        active = self._conn().execute(
            "SELECT count(*) FROM dieter_chat_builds WHERE user_id = ? AND builder_lane = ? AND "
            "status IN ('starting', 'working') AND updated_at > ?",
            (user_id, lanes.CODEX, time.time() - STALE_SECONDS)).fetchone()[0]
        capacity = sum(self.machine_capacity(user_id, m)["capacity"] for m in machines)
        return active >= max(1, capacity)

    def _duet_spill_candidates(self, user_id, worker_id, now):
        """Studio #196: Studio builds queued for Codex that Duet may take instead, best first. Only when Codex can't
        start them now, Duet has no other attempt going, and each build passes the same gates a Duet build does:
        Duet can do it (not PC-only), its approvals are in, no lane is pinned on its report, and nothing going
        shares its conversation, repo, area or files."""
        conn = self._conn()
        # Studio #217 (Dec 16): only Duet work that is actually going counts. A queued Duet build that can't start
        # yet (waiting on a dependency, a file claim or its own chained step) used to block every spill, so Duet sat
        # idle while Codex's queue grew.
        other = conn.execute(
            "SELECT 1 FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? AND (status='starting' "
            "OR (status='working' AND lease_until>? AND claimed_by_worker!=?)) LIMIT 1",
            (user_id, lanes.CLAUDE_DUET, now, worker_id)).fetchone()
        if other or not self._codex_cannot_start(user_id):
            return []
        rows = conn.execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? AND status='queued' "
            "AND report_id IS NOT NULL AND COALESCE(claimed_by_worker,'')='' ORDER BY rank, id",
            (user_id, lanes.CODEX)).fetchall()
        going = self.running(user_id)
        out = []
        for raw in rows:
            build = dict(raw)
            if (not self._codex_cannot_start(user_id, build)
                    or not self._transfer_allowed(build, lanes.CLAUDE_DUET) or self.pinned_lane(build["report_id"])
                    or not self.can_run(build, lanes.CLAUDE_DUET, user_id)
                    or not self._report_may_start(build, lanes.CLAUDE_DUET)
                    or self._blocked(build, going)
                    or not self._may_take_backlog(build, lanes.CLAUDE_DUET, user_id)):
                continue
            out.append(build)
        return out

    def _may_take_backlog(self, build, provider_key, user_id):
        """Studio #217: may this lane take a build out of another lane's backlog? Its own record-driven gates must
        pass (switched on, active, the work's capabilities, and its allowance above its reserve, with fresh or
        stale-budget readings). Only a free slot is ignored, because the caller already counted the slot."""
        try:
            options = self.provider_options(dict(build, rebalance=True), user_id)
        except Exception:
            return False
        result = next((item for item in options if item["provider"] == provider_key), None)
        return bool(result) and set(result["reasons"]) <= {"no free slot"}

    def _backlog_for(self, user_id, now):
        """Studio #217: queued Codex builds the laptop can't start now (every live slot is busy, it's paused or it's
        quiet), best first. Pinned reports stay put: Curtis's own lane pick on a report's page is the only pin."""
        if not self._codex_cannot_start(user_id):
            return []
        rows = self._conn().execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id=? AND (builder_lane=? OR (builder_lane IN ('','any') AND model='codex')) AND status='queued' "
            "AND report_id IS NOT NULL AND COALESCE(claimed_by_worker,'')='' ORDER BY rank, id",
            (user_id, lanes.CODEX)).fetchall()
        return [dict(row) for row in rows if not self.pinned_lane(row["report_id"])
                and (not row["manual_start"] or self._codex_cannot_start(user_id, dict(row)))]

    def share_backlog(self, user_id):
        """Studio #217 (Curtis, Dec 15: "Fix it so you get work"): when Codex has more queued builds than free slots,
        Claude Code takes the next one it can do, if it is switched on, not paused, has a free slot and its allowance
        is above its reserve. (Claude Duet pulls its share through duet_claim's spill.) Each build's needs, approvals,
        file claims and areas still apply. Returns the build id it started, or None. Never raises."""
        try:
            if self.paused_until(user_id) or not self.claude_on_weekly_pace(user_id):
                return None
            if self._claude_lane_full(user_id):
                return None
            for build in self._backlog_for(user_id, time.time()):
                if (not self.can_run(build, lanes.CLAUDE, user_id)
                        or not self._report_may_start(build, lanes.CLAUDE)
                        or not self._may_take_backlog(build, lanes.CLAUDE, user_id)):
                    continue
                # Collisions (files, area, repo, conversation) are checked and the build is moved under the same
                # lock the laptop's claim takes, with a fresh list of what's going, so a Codex build claimed between
                # the two can't end up beside one that shares its files (ChatGPT's review 67 of #590). The limits
                # are checked again inside the UPDATE too, so two sweeps at once start at most one (review 66).
                with self._reservation_lock:
                    build = self._row(build["id"])
                    if (build["status"] != "queued" or build.get("builder_lane") not in ("", "any", lanes.CODEX)
                            or not self.provider(user_id, lanes.CLAUDE)
                            or not self._codex_cannot_start(user_id, build) or self._claude_lane_full(user_id)
                            or not self.claude_on_weekly_pace(user_id)
                            or not self._transfer_allowed(build, lanes.CLAUDE)
                            or not self._report_may_start(build, lanes.CLAUDE)
                            or not self._may_take_backlog(build, lanes.CLAUDE, user_id)):
                        continue
                    going = self.running(user_id)
                    if self._blocked(build, going):
                        continue
                    now = time.time()
                    fresh = now - STALE_SECONDS
                    reservation = build_caps.reserve(self, build, lanes.CLAUDE, now)
                    if not reservation:
                        self.db._commit()
                        continue
                    changed = self._conn().execute(
                        "UPDATE dieter_chat_builds SET status='starting', model=?, builder_lane=?, created_at=?, "
                        "updated_at=?, transfer_day=?, limit_lane='', plan_limit=0 WHERE id=? AND builder_lane=? AND status='queued' "
                        "AND COALESCE(claimed_by_worker,'')='' "
                        "AND NOT EXISTS (SELECT 1 FROM dieter_chat_builds o WHERE o.user_id=? AND o.builder_lane=? "
                        "AND o.status IN ('starting','working') AND o.updated_at>?) "
                        "AND (SELECT COUNT(*) FROM dieter_chat_builds o WHERE o.user_id=? "
                        "AND o.status IN ('starting','working') AND o.updated_at>?) < ?",
                        (lanes.CLAUDE, lanes.CLAUDE, now, now, self._local_day(), build["id"], build["builder_lane"],
                         user_id, lanes.CLAUDE, fresh, user_id, fresh, MAX_RUNNING)).rowcount
                    if not changed:
                        build_caps.release(self, reservation)
                    self.db._commit()
                if not changed:
                    if self._claude_lane_full(user_id):
                        return None  # another sweep started a Claude Code build first
                    continue  # the laptop claimed it first
                self.add_progress(build["id"], "Moved from Codex's queue to Claude Code: Codex had no free slot for it.")
                work, _ = self.continue_work("chat", build["chat_id"], build["request"])
                if work:
                    self._set(build["id"], work_id=work["id"])
                try:
                    self._send(build["id"], reservation)
                except Exception:
                    self._set(build["id"], status="failed")
                return build["id"]
        except Exception as exc:
            print(f"Warning: sharing Codex's queue failed: {exc!r}")
        return None

    def _claude_lane_full(self, user_id):
        """Studio #217: Claude Code already has a build going, or every build slot is taken."""
        going = self.running(user_id)
        return len(going) >= MAX_RUNNING or any(b.get("builder_lane") == lanes.CLAUDE for b in going)

    def duet_renew(self, build_id, lease_token, worker_id, progress=""):
        return self.runner_renew(lanes.CLAUDE_DUET, build_id, lease_token, worker_id, progress)

    def duet_release(self, build_id, lease_token, worker_id, reason):
        if not self.duet_renew(build_id, lease_token, worker_id):
            return False
        if reason:
            self.add_progress(build_id, "Released: " + " ".join(str(reason).split())[:180])
        self.claims.release(build_id)
        self._set(build_id, status="failed", lease_token="", lease_until=0)
        self._finish_execution(build_id, "released")
        return True

    def _report_may_start(self, build, runner=""):
        if (build or {}).get("private_step_id") and runner != lanes.CODEX:
            return False
        if self._report_dependencies((build or {}).get("report_id")):
            return False
        assigned = self.pinned_lane((build or {}).get("report_id"))
        if assigned and assigned != runner:
            return False
        return self.report_eligibility((build or {}).get("report_id"))["eligible"]

    def _send(self, build_id, reservation=None):
        """Start the build's workflow: in the project's own repo when it has one, else here."""
        with self._reservation_lock:
            row = self._row(build_id)
            reservation = reservation or build_caps.reserve(self, row, lanes.CLAUDE, time.time())
            if not reservation:
                self._set(build_id, status="queued")
                return False
            self.db._commit()
        try:
            if row.get("repo"):
                self.dispatch(build_id, row["repo"])
            else:
                self.dispatch(build_id)
        except Exception:
            build_caps.release(self, reservation)
            raise
        return True

    def _set(self, build_id, **fields):
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._conn().execute(f"UPDATE dieter_chat_builds SET {sets} WHERE id = ?", (*fields.values(), int(build_id)))
        self.db._commit()

    # --- Work: one branch and one pull request that follow-ups carry on (docs/build_followups_plan.md, part 2) ---

    def _work(self, work_id):
        row = self._conn().execute("SELECT * FROM dieter_build_work WHERE id = ?", (int(work_id),)).fetchone()
        return dict(row) if row else None

    def _refresh(self, work):
        """Ask GitHub whether this work's pull request is still open; mark it merged or closed if not."""
        if work["state"] != "open" or not (work["pull_request"] or work["branch"]):
            return work
        try:
            state = self.pr_state(work)
        except Exception:
            state = None  # can't tell: leave it as it was
        if state in ("merged", "closed"):
            self._conn().execute("UPDATE dieter_build_work SET state = ?, updated_at = ? WHERE id = ?",
                                 (state, time.time(), work["id"]))
            self.db._commit()
            work = self._work(work["id"])
        return work

    def work_for(self, origin, origin_id, request="", fresh=False):
        """(work to continue or None, the newest earlier work). Open work from the same place is continued: the one
        his message names ("on 120, ..."), else the newest. Merged or closed work, or "start fresh", means new work,
        but the newest earlier work still tells Claude what "it" is."""
        rows = self._conn().execute(
            "SELECT * FROM dieter_build_work WHERE origin = ? AND origin_id = ? AND user_id = ? ORDER BY id DESC LIMIT 10",
            (origin, int(origin_id), get_current_user_id())).fetchall()
        works = [self._refresh(dict(r)) for r in rows[:5]]
        last = works[0] if works else None
        if fresh or FRESH.search(str(request or "")):
            return None, last
        opened = [w for w in works if w["state"] == "open"]
        named = {int(n) for n in NAMED_PR.findall(str(request or ""))}
        pick = next((w for w in opened if w["pull_request"] in named), None) or (opened[0] if opened else None)
        return pick, last

    def continue_work(self, origin, origin_id, request, fresh=False):
        """The one entry point for carrying work on: the chat calls it with the conversation, and a project answer
        (#61) calls it with origin="project". Returns (work to continue or None, the newest earlier work)."""
        work, last = self.work_for(origin, origin_id, request, fresh)
        return work, last

    def start(self, chat_id, request, fresh=False, report_id=None, area="", rank=1, chained=False, idle=False,
              studio_start=False, manual_start=False):
        """His request goes to Claude Code (as him: get_current_user_id). Returns the build, with what to tell him.
        A follow-up in a conversation with open work continues that branch and pull request. A Studio report's build
        (report_id) waits its turn instead when 3 builds are going or another build is on the same area."""
        self.chats.chat(chat_id)  # his conversation, or NotFound
        now = time.time()
        conn = self._conn()
        work, _ = self.continue_work("chat", chat_id, request, fresh)
        missing = ready()
        me = get_current_user_id()
        claude_capacity = self.claude_capacity(me)
        claude_limited = not claude_capacity["allowed"]
        claude_busy = any(b["model"] == "claude" for b in self.running(me))
        admission = {"report_id": report_id, "user_id": me, "manual_start": manual_start, "area": area}
        codex_free = (self.codex_alive(me) and not self.codex_paused_until(me)
                      and build_caps.room(self, admission, lanes.CODEX))
        codex_first = self.runner_preference(me) == "codex" and codex_free
        # No automatic Claude builds (Studio #213, Curtis Dec 13 "Do both"): idle picks, chained next steps and
        # Studio's Start now go to Codex whenever a Codex worker is alive and not paused, even with Claude free,
        # unless he saved the Claude preference. They fall back to Claude only when no Codex worker can take them.
        # This replaces #187's independent Claude lane for automatic work. Claude's last day before its weekly reset
        # still takes chat requests.
        automatic = idle or chained or studio_start
        claude_lane = claude_capacity["final_day"] and not claude_limited and not claude_busy
        codex = codex_free and (bool(self.paused_until(me)) or claude_limited
                                or (codex_first and (automatic or not claude_lane)))
        paused = self.paused_until(me)
        approval = self.report_eligibility(report_id)
        approval_wait = not approval["eligible"]
        pinned_lane = self.pinned_lane(report_id) if report_id else ""
        assigned_lane = pinned_lane or self.preferred_provider(
            dict(admission, automatic=automatic), me)
        needs_other = bool(report_id) and not self.can_run({"report_id": report_id, "user_id": me}, "claude")
        wait = not missing and (approval_wait or assigned_lane in (lanes.CLAUDE_DUET, lanes.CODEX, lanes.ANTIGRAVITY, lanes.DEEPSEEK)
                                or bool(paused) or codex or needs_other or claude_limited
                                or (bool(report_id) and self._must_wait(me, chat_id, area)))
        cur = conn.execute("INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, "
                           "work_id, report_id, area, rank, chained, idle, manual_start) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (int(chat_id), get_current_user_id(), str(request or "")[:2000],
                            "queued" if wait else "starting", now, now, work["id"] if work else None,
                            report_id, str(area or "")[:60], int(rank), 1 if chained else 0, 1 if idle else 0, int(manual_start)))
        self.db._commit()
        build_id = cur.lastrowid
        if report_id:
            # Notes written after the previous build took its snapshot belong to this build, once.
            try:
                conn.execute(
                    "UPDATE studio_deferred_notes SET delivered_build_id = ?, delivered_at = CURRENT_TIMESTAMP "
                    "WHERE report_id = ? AND delivered_build_id IS NULL AND source_build_id != ?",
                    (build_id, int(report_id), build_id))
                self.db._commit()
            except Exception:
                pass  # Studio creates this additive table on first use.
        if codex or (needs_other and self.codex_alive(me)):
            self._set(build_id, model="codex")
        selected = assigned_lane or self._row(build_id)["model"]
        build = self._row(build_id)
        requirements = self._requirements_for(build)
        provider = self.provider(me, selected)
        pull_work = (wait and not pinned_lane and provider and provider.get("gets_work") == "claims"
                     and selected != lanes.CLAUDE_DUET)
        # A provider preference chooses who gets first refusal, not an exclusive reservation. Unpinned pull-lane
        # work stays unassigned until a capable pull runner atomically claims it (capability checks still block
        # runners without on_pc/local_repos/connector/gpu). Keep model=codex so the legacy Codex admission path
        # still recognizes the queued row; the winning claim records the actual lane and model.
        self._set(build_id, model=lanes.CODEX if pull_work else selected,
                  builder_lane="" if pull_work else selected)
        if assigned_lane == lanes.CLAUDE_DUET:
            self._set(build_id, duet_reserved_until=self.duet_reservation_deadline(now))
        if missing:
            self._set(build_id, status="not_set_up")
            return {**self._row(build_id), "say": "Builds from the chat aren't set up yet (" + ", ".join(missing)
                    + " missing), so Claude can't start this now. It's saved here; the twice-a-day Claude run picks "
                      "up Studio requests in the meantime."}
        if wait:
            if approval_wait:
                kinds = ", ".join(item["approval_class"] for item in approval["pending_approval"])
                return {**self._row(build_id), "pending_approval": approval["pending_approval"],
                        "say": f"This waits for Curtis's approval ({kinds}) before a runner can claim it."}
            if needs_other:
                return {**self._row(build_id), "say": "This one needs something Claude in the cloud doesn't have "
                        "(his laptop or live data), so it waits for the laptop worker."}
            if codex:
                reason = ("Claude is paused for its plan limit, so Codex takes this one" if paused else
                          "Claude is at its weekly floor or personal reserve, so Codex takes this one" if claude_limited else
                          "Claude and Codex are working in parallel; this one goes to Codex")
                return {**self._row(build_id), "say": reason + " within a minute or two."}
            if paused:
                return {**self._row(build_id), "say": "Claude is paused. This build is queued until a runner is available."}
            if claude_limited:
                return {**self._row(build_id), "say": "Claude is at its weekly floor, so this waits for another runner or a new usage reading."}
            return {**self._row(build_id), "say": "Claude is busy on other work (at most 3 builds at once, and never "
                    "two on the same area). This one waits its turn and starts by itself."}
        try:
            if not self._send(build_id):
                return {**self._row(build_id), "say": "Queued until a runner has room in its daily limit."}
        except Exception as exc:
            self._set(build_id, status="failed")
            return {**self._row(build_id), "say": f"I couldn't start Claude Code ({exc}). Try again in a minute."}
        return {**self._row(build_id), "say": "Sent to Claude Code. It'll reply right here, usually within a few "
                                              "minutes; you can keep chatting meanwhile."}

    def _must_wait(self, user_id, chat_id, area):
        """3 builds already going, one in this conversation, or (for a report) one on the same area."""
        going = self.running(user_id)
        if len(going) >= MAX_RUNNING or any(b["chat_id"] == int(chat_id) for b in going):
            return True
        if self.claim_blockers(user_id, claims_module.area_claims(area)):
            return True
        area = area_lock_key(area)
        return bool(area) and any(area_lock_key(self._row(b["id"]).get("area")) == area
                                  for b in going if self._row(b["id"]).get("report_id"))

    # --- Project builds: his answer on a project starts Claude on it (docs/answer_restarts_plan.md, step 1) ---

    def _project_chat(self, project_id, name):
        """The one conversation every build on this project replies in (made the first time)."""
        from .store import NotFound

        row = self._conn().execute("SELECT chat_id FROM dieter_chat_builds WHERE project_id = ? AND user_id = ? "
                                   "ORDER BY id DESC LIMIT 1", (int(project_id), get_current_user_id())).fetchone()
        if row:
            try:
                return self.chats.chat(row["chat_id"])["id"]
            except NotFound:
                pass  # he deleted it: make a new one
        return self.chats.create(f"Project: {name}")["id"]

    def start_project(self, project_id, name, asked, answer, unlocked=False, repo=""):
        """His answer on a project. Starts a build for it unless a check says no. Returns {"started", "queued", "say"}.
        No build when restricted memories are unlocked (nothing from then leaves Dieter) or builds aren't set up: the
        project waits on Claude for the scheduled run, as before. A build already on this project, or three running
        at once, queues this one; it starts when there's room (drain)."""
        if unlocked:
            return {"started": False, "queued": False, "say": "Saved. Restricted memories are unlocked, so Claude "
                    "picks it up at its next scheduled run."}
        if ready():
            return {"started": False, "queued": False, "say": "Saved. Claude picks it up at its next scheduled run."}
        user_id = get_current_user_id()
        chat_id = self._project_chat(project_id, name)
        text = (f"Claude asked: {asked}\n" if asked else "") + f"His answer: {answer}"
        self.chats.add(chat_id, "user", text)
        request = (f"He answered on project #{int(project_id)}. Read the project and his answer in this file "
                   "(\"project\"), then work on it in this repository: one pull request at most, never push to main, "
                   "and if you need him, ask in your reply. In your reply say what you did for the project and what's "
                   "next.\n\n" + text) if repo else (f"He answered on project #{int(project_id)}. Read the project and his answer in this file "
                   "(\"project\"), then work it the way docs/claude_runs.md says (steps 3 to 6, and all of \"Never, "
                   "in a run\"): one pull request at most, never push to main, and if you need him, ask in your reply. "
                   "In your reply say what you did for the project and what's next.\n\n" + text)
        cur = self._queue_project(user_id, chat_id, request, project_id, repo=repo)
        self.drain(user_id)
        status = self._row(cur.lastrowid)["status"]
        say = {"starting": "Saved. Claude's starting on it now.",
               "queued": "Saved. Claude's on this project or busy elsewhere; this goes next, as soon as there's room.",
               }.get(status, "Saved. I couldn't start Claude just now; it picks it up at its next scheduled run.")
        return {"started": status == "starting", "queued": status == "queued", "say": say, "chat_id": chat_id,
                "build_id": cur.lastrowid}

    def _queue_project(self, user_id, chat_id, request, project_id, idle=False, repo=""):
        now = time.time()
        cur = self._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, project_id, idle, "
            "repo) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
            (chat_id, user_id, request[:2500], now, now, int(project_id), 1 if idle else 0, str(repo or "")[:200]))
        self.db._commit()
        return cur

    def start_idle_project(self, project_id, name, waiting_note="", repo="", action_id=None):
        """The picker's start on a project nobody asked about today (Studio #69). Returns the build's status."""
        user_id = get_current_user_id()
        chat_id = self._project_chat(project_id, name)
        selected = (f" Selected action #{int(action_id)}: {waiting_note}." if action_id else
                    (f" Where it stands: {waiting_note}." if waiting_note else ""))
        text = "Claude's picking this project up on its own." + selected
        self.chats.add(chat_id, "user", text)
        request = (f"Work on project #{int(project_id)}: read the project in this file (\"project\"), take its next "
                   "action in this repository (one pull request at most, never push to main), and if you need him, ask "
                   "in your reply. In your reply say what you did for the project and what's next.\n\n" + text
                   ) if repo else (f"Work on project #{int(project_id)}: read the project in this file (\"project\"), take its next "
                   "action, and work it the way docs/claude_runs.md says (steps 3 to 6, and all of \"Never, in a "
                   "run\"). Work only in this repository: if the project is research or writing, the result is a "
                   "note on the project or a document in docs/ through a pull request, never another repository. "
                   + "One pull request at most, never push to main, and if you need him, ask in your reply. In your "
                   "reply say what you did for the project and what's next.\n\n" + text)
        cur = self._queue_project(user_id, chat_id, request, project_id, idle=True, repo=repo)
        self.drain(user_id)
        return self._row(cur.lastrowid)["status"]

    def project_open_build(self, project_id):
        """The project's build that is queued or going now (newest), as {id, chat_id, status, machine}, or None.
        The project page's Start now uses it to show a truthful state and never queue a second one."""
        row = self._conn().execute(
            "SELECT id, chat_id, status, claimed_by_worker FROM dieter_chat_builds WHERE project_id = ? "
            "AND status IN ('queued', 'starting', 'working') ORDER BY id DESC LIMIT 1", (int(project_id),)).fetchone()
        if not row:
            return None
        machine, _slot = slot_identity(row["claimed_by_worker"] or "")
        return {"id": row["id"], "chat_id": row["chat_id"], "status": row["status"], "machine": machine}

    def _blocked(self, row, going):
        """A queued build can't start now: another going build is on its project, conversation, repo or area."""
        rows = [self._row(b["id"]) for b in going]
        if row["project_id"] and any(b.get("project_id") == row["project_id"] for b in rows):
            return True
        if any(b["chat_id"] == row["chat_id"] for b in rows):
            return True
        if row.get("repo") and any((b.get("repo") or "").lower() == row["repo"].lower() for b in rows):
            return True  # never two builds in one repo at once
        if self.claim_blockers(row["user_id"], self._claims_for(row), exclude=row["id"]):
            return True
        area = area_lock_key(row.get("area"))
        return bool(row["report_id"] and area and any(area_lock_key(b.get("area")) == area
                                                      for b in rows if b.get("report_id")))

    @staticmethod
    def _build_name(build):
        if build.get("report_id"):
            return f"build #{build['id']} for report #{build['report_id']}"
        if build.get("project_id"):
            return f"build #{build['id']} for project #{build['project_id']}"
        return f"build #{build['id']}"

    def _report_dependencies(self, report_id):
        """Unfinished reports this report follows, without importing the Issues app into the scheduler."""
        if not report_id:
            return []
        conn = self._conn()
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_report_order'").fetchone():
            return []
        row = conn.execute("SELECT after_json FROM studio_report_order WHERE report_id=?", (int(report_id),)).fetchone()
        try:
            after = [int(n) for n in json.loads(row[0] or "[]")] if row else []
        except (TypeError, ValueError):
            after = []
        if not after:
            return []
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_feedback_reports'").fetchone():
            return after
        marks = ",".join("?" for _ in after)
        done = {int(r[0]) for r in conn.execute(
            f"SELECT id FROM app_feedback_reports WHERE id IN ({marks}) AND status IN ('done', 'watching')", after)}
        return [n for n in after if n not in done]

    def codex_blocker_reason(self, build, capabilities, going=None):
        """Why this particular free Codex slot cannot claim a queued build, in scheduler terms."""
        name = self._build_name(build)
        dependencies = self._report_dependencies(build.get("report_id"))
        if dependencies:
            return f"{name} waits for report #{dependencies[0]} to finish"
        assigned = self.pinned_lane(build.get("report_id"))
        if assigned and assigned != lanes.CODEX:
            return f"{name} is assigned to {lanes.label(assigned)}"
        approval = self.report_eligibility(build.get("report_id"))
        if not approval["eligible"]:
            kinds = ", ".join(a["approval_class"] for a in approval["pending_approval"])
            return f"{name} waits for Curtis's {kinds} approval"
        missing = self._missing_capabilities(self._requirements_for(build), capabilities)
        if missing:
            return f"{name} needs " + ", ".join(missing)
        rows = [self._row(b["id"]) for b in (self.running(build["user_id"]) if going is None else going)]
        for other in rows:
            other_name = self._build_name(other)
            if build.get("project_id") and other.get("project_id") == build["project_id"]:
                return f"{name} overlaps {other_name} on project #{build['project_id']}"
            if other["chat_id"] == build["chat_id"]:
                return f"{name} overlaps {other_name} in the same conversation"
            if build.get("repo") and (other.get("repo") or "").lower() == build["repo"].lower():
                return f"{name} overlaps {other_name} in {build['repo']}"
        claims = self.claim_blockers(build["user_id"], self._claims_for(build), exclude=build["id"])
        if claims:
            holder, claim = claims[0]
            work = self._conn().execute(
                "SELECT pull_request FROM dieter_build_work WHERE id=(SELECT work_id FROM dieter_chat_builds WHERE id=?)",
                (holder,)).fetchone()
            pr = f" (pull request #{work[0]})" if work and work[0] else ""
            return f"{name} has a file claim conflict on {claim} with build #{holder}{pr}"
        area = str(build.get("area") or "").strip().lower()
        if build.get("report_id") and area:
            other = next((b for b in rows if b.get("report_id") and
                          str(b.get("area") or "").strip().lower() == area), None)
            if other:
                return f"{name} overlaps {self._build_name(other)} in {area}"
        return f"{name} is not eligible for this slot"

    # --- Claims: which files a build holds (docs/build_collision_plan.md, phase 1) ---

    def _claims_for(self, build):
        """A build's own claims, else the fallback from its Studio Area."""
        return self.claims.claims(build["id"]) or claims_module.area_claims(build.get("area") or "")

    def _holders(self, user_id):
        """{build_id: claims} that count now: builds going, and builds that ended with an open branch or pull request.
        A queued build holds nothing (so two waiting builds can't deadlock). Others' claims are released here."""
        self.claims._conn()  # the claim tables exist before the join below
        rows = self._conn().execute(
            "SELECT DISTINCT b.id, b.status, b.updated_at, w.state AS work_state, w.branch, w.pull_request "
            "FROM dieter_build_claims c JOIN dieter_chat_builds b ON b.id = c.build_id "
            "LEFT JOIN dieter_build_work w ON w.id = b.work_id WHERE c.state = 'active' AND b.user_id = ?",
            (user_id,)).fetchall()
        keep = []
        for r in rows:
            if r["status"] in ("starting", "working") and r["updated_at"] > time.time() - STALE_SECONDS:
                keep.append(r["id"])
            elif r["status"] != "queued" and r["work_state"] == "open" and (r["branch"] or r["pull_request"]):
                keep.append(r["id"])
            elif r["status"] != "queued":
                self.claims.release(r["id"])  # ended with nothing left open
        return self.claims.holders(keep)

    def claim_blockers(self, user_id, claims, exclude=None):
        """[(build id, claim)] for builds holding something that overlaps `claims` (the one gate every start uses)."""
        if not claims:
            return []
        holders = self._holders(user_id)
        if exclude:
            excluded = self._row(exclude)
            holders.pop(int(exclude), None)
            # A continuation build works on the same branch and pull request. Its predecessor's claims protect
            # that work from everybody else, but must not deadlock the continuation itself.
            if excluded and excluded.get("work_id"):
                for holder in list(holders):
                    if (self._row(holder) or {}).get("work_id") == excluded["work_id"]:
                        holders.pop(holder, None)
        return self.claims.conflicts(claims, holders)

    def declare_claims(self, build_id, claims):
        """The agent's claim (or widening), before it edits. Returns {"ok", "added", "blocked_by": [{build, claim}]}.
        A build that overlaps one that started earlier is paused (back to the queue, its branch kept) and resumes when
        that one lets go; widening into a newer build's files pauses the newer one instead."""
        build = self._row(build_id)
        if not build:
            return None
        try:
            added = self.claims.add(build_id, claims)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "blocked_by": []}
        mine = self.claims.claims(build_id)
        blockers = self.claim_blockers(build["user_id"], mine, exclude=build_id)
        older = [(b, c) for b, c in blockers if b < int(build_id)]
        for other, claim in blockers:
            if other > int(build_id) and (self._row(other) or {}).get("status") in ("starting", "working"):
                self._pause_for_claim(other, build_id, claim)
        if older:
            self._pause_for_claim(build_id, older[0][0], older[0][1])
        return {"ok": not older, "added": [c for c, _ in added],
                "blocked_by": [{"build": b, "claim": c} for b, c in older]}

    def _pause_for_claim(self, build_id, holder, claim):
        """Stop a running build that overlaps an earlier one: cancel its run, keep its branch, queue it again."""
        build = self._row(build_id)
        if not build or build["status"] not in ("starting", "working"):
            return
        with self._reservation_lock:  # queued first, atomically, so the paused attempt is fenced from here on (#180)
            changed = self._conn().execute(
                "UPDATE dieter_chat_builds SET status='queued', run_url='', updated_at=? WHERE id=? "
                "AND status IN ('starting', 'working')", (time.time(), int(build_id))).rowcount
            self.db._commit()
        if not changed:
            return  # it ended in the meantime
        if build["run_url"]:
            try:
                self.cancel(build["run_url"], build.get("repo") or None)
            except Exception:
                pass
        try:
            branch = self.find_branch(build_id, build.get("repo") or None) or ""
        except Exception:
            branch = ""
        if branch:
            self._save_work(build, branch, None, f"Paused: build {holder} holds {claim}. Carry on from this branch.")
        self.claims.event(build_id, "wait", f"build {holder}: {claim}"[:280])

    def waiting_for(self, build_id):
        """Words for Now when a queued build is held back by a claim, else ''."""
        build = self._row(build_id)
        if not build:
            return ""
        blockers = self.claim_blockers(build["user_id"], self._claims_for(build), exclude=build_id)
        return f"Waiting for build {blockers[0][0]}: {blockers[0][1]}" if blockers else ""

    # --- The Codex lane: while Claude is paused, a worker on his PC builds one at a time (docs/codex_fallback_plan.md) ---

    def codex_alive(self, user_id):
        """The worker checked in lately, or a Codex build is going (a long build doesn't check in, so it would
        otherwise look offline and Claude would take its queue)."""
        if self._conn().execute("SELECT 1 FROM dieter_codex_workers WHERE seen_at > ? LIMIT 1",
                                (time.time() - CODEX_ALIVE,)).fetchone():
            return True
        try:  # compatibility during the first deploy, before an installed worker has checked in again
            if float(self.setting(user_id, "codex_seen", "0") or 0) > time.time() - CODEX_ALIVE:
                return True
        except ValueError:
            pass
        return bool(self._conn().execute(
            "SELECT 1 FROM dieter_chat_builds WHERE user_id = ? AND model = 'codex' AND status IN ('starting', 'working') "
            "AND updated_at > ?", (user_id, time.time() - STALE_SECONDS)).fetchone())

    def _unclaimable_builds(self, user_id):
        """Check the whole queue against fresh workers, including busy ones. A slot limit is temporary."""
        from core.now import capability_warning

        workers = [caps for _, caps in self._recent_workers()]
        alternate = self._antigravity_capabilities(user_id) if self.antigravity_alive(user_id) else None
        warnings = []
        for row in self._conn().execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id=? AND status='queued' "
                "AND model IN ('codex', 'claude') ORDER BY rank, id", (user_id,)):
            build = dict(row)
            current = self._requirements_for(build)
            if build["model"] != "codex" and not self._missing_capabilities(current, self.CLAUDE_CAPABILITIES):
                continue
            pinned = self.pinned_lane(build["report_id"])
            if pinned and pinned != lanes.CODEX:
                continue
            if any(not self._missing_capabilities(current, caps) for caps in workers):
                continue
            # An unassigned pull job may still be taken by a live Antigravity worker.
            if (alternate and not pinned and build["builder_lane"] in ("", "any")
                    and not build.get("private_step_id") and not self._missing_capabilities(current, alternate)):
                continue
            needs = self._missing_capabilities(current, {})
            warnings.append({"build_id": build["id"], "report_id": build["report_id"],
                             "unclaimable_reason": capability_warning(self._build_name(build), needs, bool(workers))})
        return warnings

    def codex_status(self, user_id):
        """Read the worker heartbeat separately from build activity. Timestamps are Unix seconds."""
        row = self._conn().execute("SELECT max(seen_at) AS seen FROM dieter_codex_workers").fetchone()
        seen = float(row["seen"] or 0)
        rows = self._conn().execute(
            "SELECT id AS build_id, status, repo, pull_request, updated_at, stop_source, stopped_by, stopped_at FROM dieter_chat_builds "
            "WHERE user_id = ? AND model = 'codex' ORDER BY updated_at DESC, id DESC LIMIT 5", (user_id,)
        ).fetchall()
        warnings = self._unclaimable_builds(user_id)
        reasons = {item["build_id"]: item["unclaimable_reason"] for item in warnings}
        return {"last_checkin": seen or None, "checked_in_recently": self.codex_alive(user_id),
                "claude_paused_until": self.paused_until(user_id) or None,
                "codex_paused_until": self.codex_paused_until(user_id) or None,
                "always_on": self.keep_working(user_id),
                "unclaimable_builds": warnings, "unclaimable_reason": next(iter(reasons.values()), ""),
                "recent_builds": [dict(row, unclaimable_reason=reasons.get(row["build_id"], "")) for row in rows],
                "machines": self.codex_slots(user_id)}

    def pipeline_status(self, user_id, *, include_project_waits=True):
        """Inspect the queue without the recovery or dispatch actions of a scheduler pass."""
        self.chats._conn()
        conn = self._conn()
        cutoff = time.time() - STALE_SECONDS
        fields = ("SELECT b.id AS build_id, b.status, b.chat_id, c.title, b.report_id, b.project_id, "
                  "b.model, b.builder_lane, b.runner_model, b.claimed_by_worker, b.created_at, b.updated_at ")
        owned = ("FROM dieter_chat_builds b LEFT JOIN dieter_chats c ON c.id=b.chat_id "
                 "WHERE b.user_id=? AND ")
        active = conn.execute(
            fields + owned + "b.status IN ('queued','starting','working') ORDER BY b.rank, b.id", (user_id,))
        builds = [dict(row, stale=row["status"] != "queued" and (row["updated_at"] or 0) <= cutoff)
                  for row in active]
        failures = conn.execute(
            fields + ", b.failure_reason, b.failure_exception_type, b.failure_evidence_excerpt, "
            "b.failure_exit_code, b.plan_limit " +
            owned + "b.status='failed' ORDER BY b.updated_at DESC, b.id DESC LIMIT 10", (user_id,))
        recent = [dict(row, **failure_details(row)) for row in failures]
        waiting = []
        if include_project_waits:
            latest = conn.execute(
                "SELECT * FROM dieter_chat_builds WHERE id IN (SELECT MAX(id) FROM dieter_chat_builds "
                "WHERE user_id=? AND project_id IS NOT NULL GROUP BY project_id) "
                "AND status='replied' AND project_wait!='' ORDER BY project_id", (user_id,)).fetchall()
            for row in latest:
                reason = self._project_dependency_reason(dict(row))
                if reason:
                    waiting.append({"project_id": row["project_id"], "build_id": row["id"], "reason": reason})
        return {"active_builds": builds, "recent_failures": recent, "waiting_projects": waiting,
                "antigravity_idle": self.antigravity_idle_status(user_id),
                "deepseek_trial": self.deepseek_usage(user_id, "trial"),
                "pauses": {runner: self.runner_pause_status(user_id, runner)
                           for runner in ("claude", "codex", "antigravity", "deepseek")},
                "machines": self.codex_slots(user_id), "stuck_titles": self.stuck(user_id)}

    def save_deepseek_usage(self, build_id, worker, attempt, data):
        """One immutable summary per live execution. Recheck ownership in the insert."""
        counts = [data.get(k) for k in ("input_tokens", "output_tokens", "cache_read", "cache_write")]
        elapsed, usd = data.get("elapsed"), data.get("usd")
        source, outcome = data.get("source"), data.get("outcome")
        model = data.get("model")
        if (any(n is not None and (type(n) is not int or not 0 <= n < 2**63) for n in counts)
                or type(elapsed) not in (int, float) or not 0 <= elapsed < 1e9
                or (usd is not None and (type(usd) not in (int, float) or not 0 <= usd < 1e9))
                or source not in (("unknown",) if usd is None else ("reported", "estimate"))
                or outcome not in ("failed", "timeout", "submitted", "blocked")
                or not isinstance(model, str) or not re.fullmatch(r"openrouter/[a-z0-9.-]+/[a-z0-9._-]+", model)):
            raise ValueError("Invalid DeepSeek usage.")
        cur = self._conn().execute(
            "INSERT OR IGNORE INTO dieter_deepseek_usage "
            "SELECT e.id,?,?,?,?,?,?,?,?,? FROM dieter_build_executions e "
            "JOIN dieter_chat_builds b ON b.id=e.build_id WHERE b.id=? AND b.builder_lane='deepseek' "
            "AND e.provider=b.builder_lane AND e.ended_at IS NULL AND b.status='working' AND b.lease_until>? "
            "AND b.claimed_by_worker=e.worker_id AND e.worker_id=? AND b.lease_token=e.attempt_token "
            "AND e.attempt_token=? AND b.runner_model=?",
            (model, elapsed, outcome, *counts, usd, source, build_id, time.time(), worker, attempt, model))
        self.db._commit()
        return cur.rowcount == 1

    def deepseek_usage(self, user_id, group="build"):
        column = {"build": "b.id", "report": "b.report_id", "pr": "b.pull_request", "trial": "b.user_id"}[group]
        return [dict(row) for row in self._conn().execute(
            f"SELECT {column} AS target, COUNT(*) AS attempts, SUM(u.usd) AS usd, "
            "COUNT(*)-COUNT(u.usd) AS unknown, SUM(u.source='estimate') AS estimates, "
            "SUM(u.elapsed) AS seconds, SUM(u.input_tokens) AS input_tokens, SUM(u.output_tokens) AS output_tokens, "
            "SUM(u.cache_read) AS cache_read, SUM(u.cache_write) AS cache_write "
            "FROM dieter_build_executions e JOIN dieter_chat_builds b ON b.id=e.build_id "
            "LEFT JOIN dieter_deepseek_usage u ON u.execution_id=e.id "
            "WHERE b.user_id=? AND e.provider='deepseek' AND (u.execution_id IS NOT NULL OR e.ended_at IS NOT NULL) "
            f"GROUP BY {column}", (user_id,))]

    def codex_paused_until(self, user_id):
        return self.provider_paused_until(user_id, lanes.CODEX)

    def antigravity_paused_until(self, user_id):
        return self.provider_paused_until(user_id, lanes.ANTIGRAVITY)

    def antigravity_idle(self, reason):
        """Withdraw the single slot from scheduling without touching leases or pauses."""
        status = json.dumps({"reason": reason, "seen_at": time.time()})
        for user_id in self._runner_users():
            self._write_setting(user_id, "antigravity_seen", 0)
            self._write_setting(user_id, "antigravity_idle", status)
        self.db._commit()

    def antigravity_idle_status(self, user_id):
        status = json.loads(self.setting(user_id, "antigravity_idle", "null"))
        if status and status["seen_at"] > time.time() - CODEX_ALIVE:
            return status
        return None

    def antigravity_alive(self, user_id):
        try:
            seen = float(self.setting(user_id, "antigravity_seen", "0") or 0)
        except ValueError:
            seen = 0
        return seen > time.time() - CODEX_ALIVE

    def _antigravity_repo_only(self, reported):
        """A provider-wide check-in cannot prove a PC slot's identity (Studio #504)."""
        reported = reported if isinstance(reported, dict) else {}
        return self._clean_capabilities({"dieter_repo": reported.get("dieter_repo", True) is True}, on_pc=False)

    def _antigravity_capabilities(self, user_id):
        try:
            saved = json.loads(self.setting(user_id, "antigravity_capabilities", "") or "{}")
        except (TypeError, ValueError):
            saved = {}
        # Older check-ins stored the worker's own PC, GPU and local repository flags.
        return self._antigravity_repo_only(saved) if saved else None

    def deepseek_paused_until(self, user_id):
        return self.provider_paused_until(user_id, lanes.DEEPSEEK)

    def deepseek_alive(self, user_id):
        try:
            seen = float(self.setting(user_id, "deepseek_seen", "0") or 0)
        except ValueError:
            seen = 0
        return seen > time.time() - CODEX_ALIVE

    def _deepseek_capabilities(self, user_id):
        return dict(self.CLAUDE_CAPABILITIES)

    def _deepseek_allowed(self, build):
        repo = build.get("repo") or REPO
        allowed = {"DrEaston/agent_assistant", *os.getenv("DIETER_DEEPSEEK_ALLOWED_REPOS", "").split(",")}
        current = self._requirements_for(build)
        return bool(current and not current[1] and current[0] <= {"dieter_repo"}
                    and not build.get("local_repo") and repo in allowed
                    and re.fullmatch(r"[\w-]+/[\w-]+(?:\.[\w-]+)*", repo, re.ASCII))

    def provider_paused_until(self, user_id, runner):
        return max(self._local_pause_until(user_id, runner), self._manual_pause_until(user_id, runner))

    def _local_pause_until(self, user_id, runner):
        key = "paused_until" if runner == "claude" else f"{runner}_paused_until"
        try:
            until = float(self.setting(user_id, key, "0") or 0)
        except ValueError:
            until = 0
        return until if until > time.time() else 0

    def _manual_pause_until(self, user_id, runner):
        try:
            until = float(self.setting(user_id, f"{runner}_manual_paused_until", "0") or 0)
        except ValueError:
            until = 0
        return until if until > time.time() else 0

    def pause_codex(self, user_id, reset_at=None):
        """Codex's own limit was reached: only the Codex lane waits (an hour when its reset isn't known)."""
        now = time.time()
        try:
            reset_at = float(reset_at)
        except (TypeError, ValueError):
            reset_at = 0
        until = reset_at if now < reset_at <= now + PAUSE_MAX else now + PAUSE_DEFAULT
        self.set_setting(user_id, "codex_paused_until", until)
        return until

    def pause_antigravity(self, user_id, reset_at=None):
        """Antigravity's own limit was reached: only the Antigravity lane waits (an hour when its reset isn't known)."""
        now = time.time()
        try:
            reset_at = float(reset_at)
        except (TypeError, ValueError):
            reset_at = 0
        until = reset_at if now < reset_at <= now + PAUSE_MAX else now + PAUSE_DEFAULT
        self.set_setting(user_id, "antigravity_paused_until", until)
        return until

    def pause_deepseek(self, user_id, reset_at=None):
        """DeepSeek's own limit was reached: only the DeepSeek lane waits (an hour when its reset isn't known)."""
        now = time.time()
        try:
            reset_at = float(reset_at)
        except (TypeError, ValueError):
            reset_at = 0
        until = reset_at if now < reset_at <= now + PAUSE_MAX else now + PAUSE_DEFAULT
        self.set_setting(user_id, "deepseek_paused_until", until)
        return until

    def _hand_to_codex(self, user_id):
        """Claude is paused: mark the next ready queued build for Codex (left queued; the worker's check-in takes it)
        when a worker is alive, Codex isn't paused, and none is going or already marked."""
        if not (self.keep_working(user_id) and self.codex_alive(user_id)) or self.codex_paused_until(user_id):
            return
        conn = self._conn()
        if conn.execute("SELECT 1 FROM dieter_chat_builds WHERE user_id = ? AND model = 'codex' AND (status = 'queued' "
                        "OR (status IN ('starting', 'working') AND updated_at > ?))",
                        (user_id, time.time() - STALE_SECONDS)).fetchone():
            return
        going = self.running(user_id)
        queued = conn.execute("SELECT * FROM dieter_chat_builds WHERE user_id = ? AND status = 'queued' "
                              "ORDER BY rank, id", (user_id,)).fetchall()
        for row in (dict(r) for r in queued):
            if (row.get("builder_lane") != lanes.DEEPSEEK and self._transfer_allowed(row, lanes.CODEX)
                    and build_caps.room(self, row, lanes.CODEX)
                    and self._report_may_start(row, lanes.CODEX) and not self._blocked(row, going)):
                self._set(row["id"], model="codex")
                return

    @staticmethod
    def _clean_capabilities(capabilities, on_pc=True):
        """Accept capability names and approved repo slugs only; paths and unknown repos are discarded."""
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        local = {str(r).strip().lower() for r in capabilities.get("local_repos", [])
                 if isinstance(r, str)} & LOCAL_REPO_ALLOWLIST
        return {"dieter_repo": bool(capabilities.get("dieter_repo", True)),
                "dieter_connector": bool(capabilities.get("dieter_connector")),
                "gpu": bool(capabilities.get("gpu")),
                "local_repos": sorted(local),
                "on_pc": bool(on_pc)}

    @staticmethod
    def _local_gpu_fix(conn, build):
        """Older Lab handoffs bundled live verification with local work. Keep ambiguous requests intact."""
        row = conn.execute("SELECT title, raw_feedback, audit_action_history_json FROM app_feedback_reports "
                           "WHERE id=?", (build["report_id"],)).fetchone()
        if not row:
            return False
        task = " ".join(str(value or "") for value in (row[0], row[1], build.get("request")))
        if not (re.search(r"\b(lab|gpu)\b", task, re.I)
                and re.search(r"\b(local|offline|repo|repository|localhost|127\.0\.0\.1)\b|\.py\b", task, re.I)
                and re.search(r"\b(fix|repair|debug|patch|tests?|testing|run)\b", task, re.I)):
            return False
        # A later note can explicitly require live access even when the original fix was local.
        try:
            history = json.loads(row[2] or "[]")
        except (TypeError, ValueError):
            return False
        if not isinstance(history, list):
            return False
        # The automatic start receipt says "laptop or live data" for every PC-only job.
        notes = " ".join(str(event.get("summary") or "") for event in history
                         if isinstance(event, dict) and event.get("action") != "claude_started")
        return not re.search(r"\b(mcp|connector|dieter_connector|live (data|tools?|verification)|"
                             r"(studio|assistant|academy)_\w+|dieter_(use|find)_tools?)\b", task + " " + notes, re.I)

    def _requirements_for(self, build):
        """Read current scheduling state at claim time, so stale builds cannot bypass a changed project home."""
        from . import project_steps

        if build.get("private_step_id") or build.get("step_key"):
            checked = project_steps.verified(self, build)
            return checked[1] if checked else None
        conn, requirements, local_repo = self._conn(), [], ""
        if build.get("report_id"):
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_execution_requirements'").fetchone()
            row = (conn.execute("SELECT requirements_json FROM studio_execution_requirements WHERE report_id=?",
                                (build["report_id"],)).fetchone() if table else None)
            requirements = json.loads(row[0]) if row else []
            if {"needs_gpu", "dieter_connector"} <= set(requirements) and self._local_gpu_fix(conn, build):
                requirements.remove("dieter_connector")
        if build.get("project_id"):
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_board'").fetchone()
            row = (conn.execute("SELECT execution_requirements_json FROM assistant_board WHERE user_id=? AND project_id=?",
                                (build["user_id"], build["project_id"])).fetchone() if table else None)
            requirements = json.loads(row[0]) if row and row[0] else []
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_project_home'").fetchone()
            home = (conn.execute("SELECT lives_in FROM assistant_project_home WHERE user_id=? AND project_id=?",
                                 (build["user_id"], build["project_id"])).fetchone() if table else None)
            lives_in = home[0] if home else "dieter"
            if lives_in.startswith("local:"):
                local_repo = lives_in.partition(":")[2].lower()
                if local_repo not in LOCAL_REPO_ALLOWLIST:
                    return None
            elif "pc_repo" in requirements:
                return None
        return set(requirements), local_repo

    CLAUDE_CAPABILITIES = {"dieter_repo": True, "dieter_connector": False, "gpu": False,
                           "local_repos": [], "on_pc": False}  # Claude in the cloud

    def can_run(self, build, runner, user_id=None):
        """One answer for every start path: can this runner do this build? Claude (cloud) has the Dieter repository
        only. Codex has what its worker last reported at check-in (the Dieter repository until it has)."""
        if runner == lanes.DEEPSEEK:
            return self._deepseek_allowed(build)
        if runner == lanes.ANTIGRAVITY:
            uid = user_id if user_id is not None else build.get("user_id")
            capabilities = self._antigravity_capabilities(uid) or self._antigravity_repo_only({})
            return self._worker_can_run(build, capabilities)
        if runner == "claude":
            capabilities = self.CLAUDE_CAPABILITIES
            return self._worker_can_run(build, capabilities)
        if runner == lanes.CLAUDE_DUET:
            capabilities = dict(self.CLAUDE_CAPABILITIES, dieter_connector=True)
            return self._worker_can_run(build, capabilities)
        workers = self._recent_workers()
        if workers:
            return any(self._worker_can_run(build, capabilities) for _, capabilities in workers)
        uid = user_id if user_id is not None else build.get("user_id")
        try:  # compatibility with the capability snapshot written by the previous release
            capabilities = self._clean_capabilities(json.loads(self.setting(uid, "codex_capabilities", "") or "{}"))
        except (TypeError, ValueError):
            capabilities = self._clean_capabilities({})
        return self._worker_can_run(build, capabilities)

    def _recent_workers(self):
        """Each live machine keeps its own capabilities; check-in order never changes another machine's routing."""
        rows = self._conn().execute(
            "SELECT worker_id, capabilities_json FROM dieter_codex_workers WHERE seen_at > ? ORDER BY worker_id",
            (time.time() - CODEX_ALIVE,)).fetchall()
        workers = []
        for row in rows:
            try:
                capabilities = self._clean_capabilities(json.loads(row["capabilities_json"] or "{}"))
            except (TypeError, ValueError):
                capabilities = self._clean_capabilities({})
            capabilities["machine"] = slot_identity(row["worker_id"])[0].lower()
            workers.append((row["worker_id"], capabilities))
        return workers

    def _someone_can_run(self, build, user_id):
        return any(item["can_run"] for item in self.provider_options(build, user_id))

    @staticmethod
    def _capability_tokens(values):
        """Translate raw worker capability flags into requirement tokens (`pc_repo`, `needs_gpu`, etc.)."""
        if not isinstance(values, dict):
            return set()
        tokens = set()
        if values.get("machine"):
            tokens.add("machine:" + values["machine"])
        if values.get("dieter_repo"):
            tokens.add("dieter_repo")
        if values.get("on_pc"):
            tokens.add("on_pc")
        if (values.get("on_pc") and values.get("dieter_repo")) or values.get("local_repos"):
            tokens.add("pc_repo")
        if values.get("dieter_connector"):
            tokens.add("dieter_connector")
        if values.get("gpu"):
            tokens.add("needs_gpu")
        return tokens

    def provider_options(self, build, user_id, now=None, claiming=False, claiming_capabilities=None):
        """Clean deterministic admission check per lane: pause state, free slots, capabilities."""
        now = float(now or time.time())
        requirements = self._requirements_for(build)
        required = set((requirements or (set(), None))[0])
        preference = self.runner_preference(user_id)
        automatic = bool(build.get("automatic") or build.get("idle") or build.get("chained")
                         or build.get("studio_start"))
        codex_available_for_automatic = (automatic and not build.get("rebalance") and preference != "claude"
                                         and self.codex_alive(user_id) and not self.codex_paused_until(user_id))
        pinned = self.pinned_lane(build.get("report_id")) if build.get("report_id") else ""
        explicit_lane = pinned or (build.get("builder_lane") or "")
        running = self.running(user_id)
        active_claude = any(b.get("builder_lane") == lanes.CLAUDE for b in running)
        try:
            free_codex = len(self.codex_free_slots(user_id))
            if not free_codex and not self._recent_workers() and self.codex_alive(user_id):
                free_codex = 0 if self._codex_busy(user_id) else 1
        except (TypeError, ValueError):
            free_codex = 0 if self._codex_busy(user_id) else 1

        results = []
        order = {lanes.CODEX: 0, lanes.CLAUDE: 1, lanes.ANTIGRAVITY: 2, lanes.CLAUDE_DUET: 3}
        for key, record in lanes.PROVIDERS.items():
            reasons = []
            if not build_caps.room(self, dict(build, user_id=user_id), key):
                reasons.append("daily limit reached")
            paused = bool(self.provider_paused_until(user_id, key))
            if paused:
                reasons.append("paused")
            if key == lanes.CLAUDE:
                if codex_available_for_automatic:
                    reasons.append("deferred to Codex")
                free = 0 if active_claude else int(record.get("slots") or 1)
                capabilities = set(record.get("capabilities") or ())
            elif key == lanes.CODEX:
                if not self.codex_alive(user_id):
                    reasons.append("worker offline")
                free = free_codex
                recent = self._recent_workers()
                if recent:
                    # Report the gap on the closest *single* worker, never a union of different PCs.
                    best = min((caps for _, caps in recent),
                               key=lambda caps: len(self._missing_capabilities(requirements, caps)))
                    capabilities = self._capability_tokens(best)
                else:
                    try:
                        saved = json.loads(self.setting(user_id, "codex_capabilities", "") or "{}")
                    except (TypeError, ValueError):
                        saved = {}
                    capabilities = self._capability_tokens(self._clean_capabilities(saved)) if saved else set(record.get("capabilities") or ())
                    if {"on_pc", "dieter_repo"} <= capabilities:
                        capabilities.add("pc_repo")
            else:
                # A DeepSeek ticket authorizes only one named report. Its check-in must
                # never promise capacity for unrelated automatic work.
                agy_live = key == lanes.ANTIGRAVITY and self.antigravity_alive(user_id)
                if not claiming and explicit_lane != key and not agy_live:
                    reasons.append("pull-only lane")
                active = self._conn().execute(
                    "SELECT count(*) FROM dieter_chat_builds WHERE user_id=? AND builder_lane=? "
                    "AND status IN ('starting','working') AND lease_until>?",
                    (int(user_id), key, now)).fetchone()[0]
                if not claiming and agy_live:
                    codex_unavailable = not self.codex_alive(user_id) or bool(self.codex_paused_until(user_id))
                    queued_sql = ("builder_lane IN (?, '', 'any')" if codex_unavailable else "builder_lane=?")
                    queued_count = self._conn().execute(
                        f"SELECT count(*) FROM dieter_chat_builds WHERE user_id=? AND status='queued' AND {queued_sql}",
                        (int(user_id), key)).fetchone()[0]
                    active += queued_count
                slot_limit = 1 if (not claiming and agy_live) else int(record.get("slots") or 1)
                free = max(0, slot_limit - int(active))
                agy_caps = None
                if key == lanes.DEEPSEEK:
                    capabilities = {"dieter_repo"}
                elif claiming and isinstance(claiming_capabilities, dict):
                    agy_caps = (self._antigravity_repo_only(claiming_capabilities)
                                if key == lanes.ANTIGRAVITY else claiming_capabilities)
                    capabilities = self._capability_tokens(agy_caps)
                elif agy_live:
                    agy_caps = self._antigravity_capabilities(user_id)
                    capabilities = self._capability_tokens(agy_caps) if agy_caps else set(record.get("capabilities") or ())
                else:
                    capabilities = set(record.get("capabilities") or ())
            if free < 1:
                reasons.append("no free slot")
            missing = sorted(required - capabilities)
            if missing:
                reasons.append("missing " + ", ".join(missing))
            if not reasons:
                can_run = (self._worker_can_run(build, agy_caps)
                           if (key == lanes.ANTIGRAVITY and isinstance(agy_caps, dict))
                           else self.can_run(build, key, user_id))
                if not can_run:
                    reasons.append("work requirements are not available")
            rank = (0 if key == preference else 1, order.get(key, 9), key)
            results.append({"provider": key, "can_run": not reasons, "reasons": reasons, "rank": rank})
        return sorted(results, key=lambda item: (not item["can_run"], item["rank"]))

    def preferred_provider(self, build, user_id):
        return next((item["provider"] for item in self.provider_options(build, user_id) if item["can_run"]), None)

    def needs_codex(self, build):
        """Claude can't do it (needs a laptop repository or the connector) but the Codex worker could."""
        return not self.can_run(build, "claude") and self.can_run(build, "codex")

    def _worker_can_run(self, build, capabilities):
        return not self._missing_capabilities(self._requirements_for(build), capabilities)

    @staticmethod
    def _missing_capabilities(current, capabilities):
        """One worker must supply everything. An empty capability map describes the full requirement."""
        if current is None:
            return ["a supported PC repository"]
        requirements, local_repo = current
        missing = []
        for token in requirements:
            if token.startswith("machine:") and token[8:] != capabilities.get("machine"):
                missing.append("the PC named " + token[8:])
        if "needs_gpu" in requirements and not capabilities.get("gpu"):
            missing.append("a GPU")
        if "dieter_connector" in requirements and not capabilities.get("dieter_connector"):
            missing.append("the Dieter connector")
        if local_repo:
            if local_repo not in capabilities.get("local_repos", ()):
                missing.append(f"the {local_repo} PC repository")
        elif "pc_repo" in requirements:
            if not (capabilities.get("on_pc") and capabilities.get("dieter_repo")):
                missing.append("a PC checkout of Dieter")
        elif not capabilities.get("dieter_repo"):
            missing.append("the Dieter repository")
        return missing

    def codex_checkin(self, capabilities=None):
        """The worker on his PC says it's alive and asks for work. Returns the number of the build to do, or None.
        `codex_work()` also says which repository it runs in."""
        # An ended build may still own file claims while its pull request is open. Reconcile GitHub before the
        # reservation boundary only when queued work is actually waiting on a claim: all_pull_requests uses the
        # shared 120-second cache, so this adds no per-slot polling and never performs network I/O under this lock.
        with self._reservation_lock:
            blocked_users = self._claim_blocked_queue_users()
        if blocked_users:
            pulls = all_pull_requests()
            with self._reservation_lock:
                for user_id in blocked_users:
                    self.sync_github_pulls(user_id, pulls)
        # One check-in at a time (Studio #180): Dieter shares one SQLite connection across request threads, and two
        # slots checking in together raced on it before the reservation. Check-ins are short; the lock is reentrant.
        with self._reservation_lock:
            return self._codex_checkin(capabilities)

    def _claim_blocked_queue_users(self):
        """Users with queued work currently held back by a file claim. This is intentionally a narrow trigger for
        cached pull-request reconciliation; every eligibility and collision gate is rechecked at reservation."""
        users = set()
        rows = self._conn().execute(
            "SELECT * FROM dieter_chat_builds WHERE status = 'queued' ORDER BY rank, id").fetchall()
        for row in rows:
            build = dict(row)
            if self.claim_blockers(build["user_id"], self._claims_for(build), exclude=build["id"]):
                users.add(build["user_id"])
        return users

    def _codex_checkin(self, capabilities=None):
        from database import reset_current_user_id, set_current_user_id

        reported = capabilities if isinstance(capabilities, dict) else {}
        worker_id = str(reported.get("worker_id") or "legacy")[:100]
        machine, slot = slot_identity(worker_id)
        slots = self._reported_slots(reported)
        attempts = reported.get("attempts") is True  # a worker that sends its attempt token on every call (Studio #180)
        capabilities = self._clean_capabilities(capabilities)
        capabilities["machine"] = machine.lower()
        self._conn().execute(
            "INSERT INTO dieter_codex_workers (worker_id, seen_at, capabilities_json, machine_id, slot, slots) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(worker_id) DO UPDATE SET seen_at=excluded.seen_at, "
            "capabilities_json=excluded.capabilities_json, machine_id=excluded.machine_id, slot=excluded.slot, "
            "slots=excluded.slots",
            (worker_id, time.time(), json.dumps(capabilities, sort_keys=True), machine, slot, slots))
        self.db._commit()
        now = time.time()
        if self._conn().execute(
            "SELECT 1 FROM dieter_chat_builds WHERE claimed_by_worker = ? AND model = 'codex' "
            "AND status IN ('starting', 'working') AND updated_at > ? "
            "AND (lease_until = 0 OR lease_until > ?)",
            (worker_id, now - STALE_SECONDS, now)
        ).fetchone():
            return None  # one build per slot (a worker without slots is one slot: one lane per machine)
        users = {r["user_id"] for r in self._conn().execute("SELECT DISTINCT user_id FROM dieter_chat_builds")}
        users.add(get_current_user_id())
        users.discard(None)  # the worker sends no session, only the build token
        from core.chat import machine_lanes
        is_laptop = machine_lanes.is_laptop_worker(machine)
        permit = None
        if is_laptop:
            # The laptop never polls on its own (Studio #394): one tap permits one check, then back to standby.
            permit = machine_lanes.consume_permit(self, machine)
            if not permit:
                return None
            users = {permit["user_id"]}
        for user_id in users:
            token = set_current_user_id(user_id)
            try:
                # A Duet reservation is opportunistic. Once it has gone ten minutes
                # without a claim, this check-in may atomically release and claim it.
                self.recover_duet(user_id, capabilities)
                self.revoke_stale_codex(user_id)  # a quiet worker's build is taken back before its slot counts as free
                self.drain(user_id)
                if self.codex_paused_until(user_id):
                    continue
                rows = self._conn().execute("SELECT id FROM dieter_chat_builds WHERE user_id = ? AND status = 'queued' "
                                            "ORDER BY rank, id", (user_id,)).fetchall()
                if self._machine_full(user_id, machine, slot):
                    continue  # this PC already runs all the builds it may (Studio #175)
                for row in rows:
                    if self._reserve_codex_build(row["id"], user_id, worker_id, capabilities, attempts):
                        if permit:
                            machine_lanes.record_permit_build(self, permit["id"], row["id"])
                        return row["id"]
            finally:
                reset_current_user_id(token)
        return None

    def codex_may_take(self, build, user_id, capabilities, going=None):
        """Read-only: would a free Codex slot with these capabilities reserve this build? The one test both the
        reservation and the live audit use (Studio #216, ChatGPT's review 7 of PR #531). A build Claude may run and
        that isn't Codex's yet stays Claude's until it is handed over, paused Claude or not."""
        if build["status"] != "queued" or build["user_id"] != user_id:
            return False
        if self.codex_paused_until(user_id) or not self._report_may_start(build, lanes.CODEX):
            return False
        if (not self.provider(user_id, lanes.CODEX) or not self._transfer_allowed(build, lanes.CODEX)
                or not build_caps.room(self, build, lanes.CODEX)):
            return False
        if (build["model"] != "codex" and self.can_run(build, "claude")
                and build_caps.room(self, build, lanes.CLAUDE)
                and not (build.get("limit_lane") and self.provider_paused_until(user_id, build["limit_lane"]))):
            return False  # the selected policy still assigns this to Claude
        if not self._worker_can_run(build, capabilities):
            return False
        return not self._blocked(build, self.running(user_id) if going is None else going)

    def _reserve_codex_build(self, build_id, user_id, worker_id, capabilities, attempts=False):
        """Atomically recheck every gate and reserve one queued build for one worker.

        Selection happens outside this boundary so workers may scan independently;
        no decision made there is trusted when the reservation is written. A worker that sends attempt tokens gets a
        new one for this attempt: every later call must carry it (Studio #180).
        """
        with self._reservation_lock:
            build = self._row(build_id)
            machine, slot = slot_identity(worker_id)
            if self._machine_full(user_id, machine, slot):
                return False  # rechecked under the lock: two slots of one PC can't pass its limit together
            # Bind the final check to the slot reserving the lease, never a reported capability.
            capabilities = dict(capabilities, machine=machine.lower())
            if not self.codex_may_take(build, user_id, capabilities):
                return False
            if build.get("private_step_id"):
                work = None
            elif build["project_id"]:
                work, _ = self.continue_work("project", build["project_id"], build["request"])
            else:
                work, _ = self.continue_work("chat", build["chat_id"], build["request"])
            now = time.time()
            reservation = build_caps.reserve(self, build, lanes.CODEX, now)
            if not reservation:
                self.db._commit()
                return False
            attempt = secrets.token_urlsafe(24) if attempts else ""
            cur = self._conn().execute(
                "UPDATE dieter_chat_builds SET work_id=?, status='starting', created_at=?, updated_at=?, "
                "model='codex', builder_lane='codex', claimed_by_worker=?, lease_token=?, lease_until=?, "
                "progress_at=?, narration_at=?, restart_evidence='', transfer_day=?, limit_lane='', plan_limit=0 "
                "WHERE id=? AND status='queued'",
                (work["id"] if work else None, now, now, worker_id, attempt,
                 now + self.STARTING_LEASE_SECONDS if attempts else 0, now, now, self._claimed_day(build, lanes.CODEX), build_id))
            if not cur.rowcount:
                build_caps.release(self, reservation)
                return False
            self.db._commit()
            self._start_execution(build_id, lanes.CODEX, worker_id, attempt, now)
            self.record_runner(build_id, lanes.CODEX, capabilities.get("model"))
            return True

    def _start_execution(self, build_id, provider, worker_id="", attempt_token="", now=None, requested_model=""):
        """Record a runner's actual lease, separately from the time the work waited in the queue."""
        now = float(now or time.time())
        conn = self._conn()
        conn.execute(
            "UPDATE dieter_build_executions SET ended_at=?,outcome='reclaimed' "
            "WHERE build_id=? AND ended_at IS NULL", (now, int(build_id)))
        conn.execute(
            "INSERT INTO dieter_build_executions "
            "(build_id,worker_id,provider,attempt_token,started_at,requested_model) VALUES (?,?,?,?,?,?)",
            (int(build_id), str(worker_id or "")[:100], str(provider or "")[:60],
             str(attempt_token or "")[:100], now, requested_model))
        build = self._row(build_id)
        if build:
            self._recover_restarts(conn, build["user_id"], build["chat_id"])
        self.db._commit()

    def save_antigravity_model(self, build_id, worker, attempt, payload):
        """Store only CLI model identity against the live lease. Conflicting evidence stays unknown."""
        if not isinstance(worker, str) or not worker or not isinstance(attempt, str) or not attempt:
            return False
        requested, observed = payload.get("requested_model"), payload.get("model")
        company = lanes.antigravity_company(observed)
        if (not lanes.antigravity_company(requested) or payload.get("runner") != "antigravity_local"
                or payload.get("source_kind") != "agy_cli_json"):
            return False
        if not company or company != payload.get("provider"):
            observed = ""
        changed = self._conn().execute(
            "UPDATE dieter_build_executions AS e SET observed_model=CASE WHEN observed_model IS NULL "
            "THEN ? ELSE '' END WHERE e.build_id=? AND e.provider=? AND e.worker_id=? AND e.attempt_token=? "
            "AND e.requested_model=? AND e.ended_at IS NULL AND e.observed_model IS NOT ? "
            "AND e.observed_model IS NOT '' "
            "AND EXISTS (SELECT 1 FROM dieter_chat_builds b WHERE b.id=e.build_id AND b.builder_lane=e.provider "
            "AND b.claimed_by_worker=e.worker_id AND b.lease_token=e.attempt_token AND b.status='working' "
            "AND b.lease_until>?)",
            (observed, build_id, lanes.ANTIGRAVITY, worker, attempt, requested, observed, time.time())).rowcount
        if changed:
            self._conn().execute(
                "UPDATE dieter_chat_builds SET runner_model=COALESCE(NULLIF((SELECT observed_model "
                "FROM dieter_build_executions WHERE build_id=? AND attempt_token=? AND ended_at IS NULL),''), "
                "'not reported') WHERE id=? AND lease_token=? AND builder_lane=?",
                (build_id, attempt, build_id, attempt, lanes.ANTIGRAVITY))
        self.db._commit()
        return bool(changed)

    def _finish_execution(self, build_id, outcome, now=None):
        """Close only the live attempt; later cleanup cannot lengthen its bar."""
        self._conn().execute(
            "UPDATE dieter_build_executions SET ended_at=?,outcome=? "
            "WHERE id=(SELECT id FROM dieter_build_executions WHERE build_id=? AND ended_at IS NULL "
            "ORDER BY id DESC LIMIT 1)",
            (float(now or time.time()), str(outcome or "")[:40], int(build_id)))
        self.db._commit()

    def finalize_failure(self, build_id, payload=None, now=None):
        """Write first-observed terminal evidence once; PR reconciliation remains independent."""
        evidence, observed = sanitize_failure_evidence(payload), float(now or time.time())
        build = self._row(build_id)
        if not build:
            return False
        execution = self._conn().execute(
            "SELECT started_at FROM dieter_build_executions WHERE build_id=? ORDER BY id DESC LIMIT 1",
            (int(build_id),)).fetchone()
        started = float(execution["started_at"] if execution else (build.get("created_at") or observed))
        changed = self._conn().execute(
            "UPDATE dieter_chat_builds SET failure_reason=?,failure_observed_at=?,failure_phase=?,"
            "failure_exit_code=?,failure_exception_type=?,failure_evidence_excerpt=?,recovery_disposition=?,"
            "started_at=CASE WHEN started_at=0 THEN ? ELSE started_at END,finished_at=? "
            "WHERE id=? AND COALESCE(failure_reason,'')=''",
            (evidence["reason"], observed, evidence["phase"], evidence["exit_code"],
             evidence["exception_type"], evidence["stderr_excerpt"], evidence["recovery_disposition"],
             started, observed, int(build_id))).rowcount
        recovered = self._recover_merged(self._conn(), build["user_id"], build_id)
        if changed or recovered:
            self.db._commit()
        return bool(changed)

    def record_runner(self, build_id, lane, model=""):
        """The runner that actually took this build (Studio #215): the lane is fixed here, not when work was offered.
        Records the model the runner reported, or "not reported", and fixes the decision log's executor to match."""
        lane = str(lane or "")
        model = " ".join(str(model or "").split())[:60]
        build = self._row(build_id)
        if not build or (lane not in lanes.LANES and not self.provider(build.get("user_id"), lane)):
            return
        fields = {"builder_lane": lane}
        if lane == lanes.CLAUDE and build.get("model") != "codex":
            fields["model"] = "claude"
        held = str(build.get("runner_model") or "")
        observed_held = held and held != "not reported" and not held.endswith("(configured)")
        if model.endswith("(configured)") and observed_held:
            model = ""  # a configured model never replaces one the runner observed (Studio #215)
        if model or not held:
            fields["runner_model"] = model or "not reported"
        self._set(build_id, **fields)

    def _note_worker_restart(self, worker_id, marker):
        """A new process found an unfinished attempt. Only annotate lease loss, never cancel work."""
        if not isinstance(marker, dict) or type(marker.get("build")) is not int or not 0 < marker["build"] < 2**63:
            return
        build = self._row(marker["build"])
        if not build or not build.get("lease_token") or build["claimed_by_worker"] != worker_id:
            return
        digest = hashlib.sha256(build["lease_token"].encode()).hexdigest()
        if marker.get("attempt_hash") != digest:
            return
        event = "worker restarted with updated code" if marker.get("changed") is True else "worker restarted"
        evidence = f"{worker_id}: {event} with unfinished build"
        self._conn().execute(
            "UPDATE dieter_chat_builds SET restart_evidence=?, "
            "stop_source=CASE WHEN status='stopped' THEN stop_source || ' (' || ? || ')' ELSE stop_source END "
            "WHERE id=? AND model='codex' AND claimed_by_worker=? AND lease_token=? AND restart_evidence='' "
            "AND (status IN ('starting','working') OR (status='stopped' AND outcome=?))",
            (evidence, evidence, build["id"], worker_id, build["lease_token"], LEASE_LOST))
        self.db._commit()

    def codex_work(self, capabilities=None):
        """checkin plus where the build runs: {"build": number or None, "repo": owner/repo, "" for Dieter's own}."""
        reported = capabilities if isinstance(capabilities, dict) else {}
        worker_id = str(reported.get("worker_id") or "legacy")[:100]
        capabilities = self._clean_capabilities(reported)
        with self._reservation_lock:
            self._note_worker_restart(worker_id, reported.get("interrupted"))
            # The slot count and attempt support survive the clean-up (Studio #180: the HTTP route used to drop them).
            number = self.codex_checkin({**capabilities, "worker_id": worker_id, "slots": reported.get("slots"),
                                         "model": reported.get("model"),
                                         "attempts": reported.get("attempts") is True})
            build = self._row(number) if number else None
            current = self._requirements_for(build) if build else None
            slots_setting = self.codex_slots_wanted()
        result = {"build": number, "repo": (build.get("repo") or "") if build else "",
                  "slots_setting": slots_setting}  # the worker follows it between builds (Studio #200)
        if build and build.get("private_step_id") and not current:
            return {"build": None, "repo": "", "slots_setting": slots_setting}
        if current and current[1]:
            result["local_repo"] = current[1]
        if build and build.get("lease_token"):
            result["attempt"] = build["lease_token"]  # this attempt's token: send it on every call for this build
        return result

    def _runner_users(self):
        users = {r["user_id"] for r in self._conn().execute("SELECT DISTINCT user_id FROM dieter_chat_builds")}
        users.add(get_current_user_id())
        users.discard(None)
        return users

    def runner_work(self, provider_key, capabilities=None):
        """Token-authenticated claim adapter used by polling workers; selection still lives in runner methods."""
        provider_key = str(provider_key or "")
        if provider_key == lanes.CODEX:
            return self.codex_work(capabilities)
        if provider_key in (lanes.ANTIGRAVITY, lanes.DEEPSEEK):
            from database import reset_current_user_id, set_current_user_id

            reported = capabilities if isinstance(capabilities, dict) else {}
            worker_id = str(reported.get("worker_id") or f"{provider_key}/slot-1")[:100]
            model = str(reported.get("model") or "")[:100]
            clean_caps = (dict(self.CLAUDE_CAPABILITIES) if provider_key == lanes.DEEPSEEK
                          else self._antigravity_repo_only(reported))
            for user_id in self._runner_users():
                token = set_current_user_id(user_id)
                try:
                    if provider_key != lanes.DEEPSEEK:
                        self._write_setting(user_id, "antigravity_idle", "null")
                        self.set_setting(user_id, "antigravity_seen", time.time())
                        self.set_setting(user_id, "antigravity_capabilities", json.dumps(clean_caps, sort_keys=True))
                        self.drain(user_id)
                    with self._reservation_lock:
                        if provider_key == lanes.DEEPSEEK:
                            self.set_setting(user_id, "deepseek_seen", time.time())
                            self.set_setting(user_id, "deepseek_capabilities", json.dumps(clean_caps, sort_keys=True))
                        build = self.runner_claim(provider_key, worker_id, model=model, capabilities=reported)
                    if build:
                        current = self._requirements_for(build)
                        if provider_key == lanes.ANTIGRAVITY and self._missing_capabilities(current, clean_caps):
                            return {"build": None, "repo": ""}
                        result = {"build": build["id"], "repo": build.get("repo") or ""}
                        if current and current[1]:
                            result["local_repo"] = current[1]
                        if build.get("lease_token"):
                            result["attempt"] = build["lease_token"]
                        return result
                finally:
                    reset_current_user_id(token)
        return {"build": None, "repo": ""}

    @staticmethod
    def _is_pull_owned(build):
        return bool(build and (build.get("model") == "codex" or build.get("builder_lane") in (lanes.ANTIGRAVITY, lanes.DEEPSEEK)))

    # --- Fencing: a PC pull worker that lost its build can't keep going (Studio #180) ---

    def fence(self, build_id, worker_id="", attempt=""):
        """None while this caller still owns the build, else why it doesn't. Pull-worker builds (Codex or
        Antigravity) are fenced; cloud runs and Duet's lease are unchanged. A worker without attempt tokens (an older
        install) passes on its worker id alone until its build is taken back. A build paused for another build's files
        (queued again) or moved to another lane is refused too, so the old attempt can't write it back to working."""
        build = self._row(build_id)
        if not build:
            return None
        worker_id, attempt = str(worker_id or "")[:100], str(attempt or "")[:100]
        if build.get("limit_lane") and build["status"] == "queued":
            return "This attempt ended at its plan limit."
        if build.get("builder_lane") == lanes.DEEPSEEK and (
                not worker_id or not attempt or build["status"] != "working" or build["lease_until"] <= time.time()):
            return "DeepSeek requires a live worker and attempt."
        pull_owned = self._is_pull_owned(build)
        if worker_id and not pull_owned and build["status"] in ("queued", "starting", "working"):
            return "This build went to another lane; stop without changing anything."  # re-queued to Claude, say
        if not pull_owned or not build.get("claimed_by_worker"):
            return None
        if worker_id and worker_id != build["claimed_by_worker"]:
            return ("Another Codex slot has this build." if build.get("model") == "codex"
                    else "Another worker slot has this build.")
        token = str(build.get("lease_token") or "")
        if token and not hmac.compare_digest(attempt.encode(), token.encode()):
            return "This attempt no longer owns the build."
        if build["status"] in ("failed", "replied", "superseded"):
            return "This attempt already finished."  # A late heartbeat must not reopen its slot.
        if build["status"] == "stopped" and build.get("outcome") == LEASE_LOST:
            return "This build was taken back after its worker went quiet; stop without changing anything."
        if build["status"] == "queued":  # paused for an earlier build's files, or waiting for its next attempt
            return "This build was paused and will start again later; stop without changing anything."
        return None

    def revoke_stale_codex(self, user_id, now=None):
        """Take back Codex builds with an expired lease, a silent worker, or no narration for 90 minutes.

        A working heartbeat refreshes ``progress_at`` so an active laptop keeps its slot between narration lines.
        ``narration_at`` is separate, so heartbeats alone cannot hold a slot beyond the hard ceiling.
        """
        now = now or time.time()
        cutoff = now - PROGRESS_STALE_SECONDS
        narration_cutoff = now - NARRATION_STALE_SECONDS
        taken = []
        with self._reservation_lock:
            conn = self._conn()
            rows = conn.execute(
                "SELECT id, chat_id, lease_until, progress_at, narration_at FROM dieter_chat_builds WHERE user_id = ? "
                "AND model = 'codex' AND status IN ('starting', 'working') AND claimed_by_worker != '' "
                "AND ((lease_until > 0 AND lease_until <= ?) "
                "OR COALESCE(NULLIF(progress_at,0),updated_at,created_at) <= ? "
                "OR COALESCE(NULLIF(narration_at,0),created_at) <= ?) "
                "ORDER BY id", (int(user_id), now, cutoff, narration_cutoff)).fetchall()
            for row in rows:
                reason = "lease expired" if row["lease_until"] and row["lease_until"] <= now else \
                    ("no worker heartbeat for 20 minutes" if row["progress_at"] <= cutoff else
                     "no progress update for 90 minutes")
                changed = conn.execute(
                    "UPDATE dieter_chat_builds SET status='stopped', outcome=?, updated_at=?, "
                    "stop_source=? || CASE WHEN restart_evidence!='' THEN ' (' || restart_evidence || ')' "
                    "ELSE ' (' || claimed_by_worker || ')' END, stopped_by='Dieter', stopped_at=? WHERE id=? "
                    "AND model='codex' AND status IN ('starting', 'working') "
                    "AND ((lease_until > 0 AND lease_until <= ?) "
                    "OR COALESCE(NULLIF(progress_at,0),updated_at,created_at) <= ? "
                    "OR COALESCE(NULLIF(narration_at,0),created_at) <= ?)",
                    (LEASE_LOST, now, reason, now, row["id"], now, cutoff, narration_cutoff)).rowcount
                if changed:
                    conn.execute(
                        "UPDATE dieter_build_executions SET ended_at=?,outcome=? WHERE id=(SELECT id FROM "
                        "dieter_build_executions WHERE build_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1)",
                        (now, LEASE_LOST, row["id"]))
                    taken.append(dict(row, reason=reason))
            if taken:
                self.db._commit()
        from database import reset_current_user_id, set_current_user_id

        for row in taken:
            normalized = "lease_released" if row["reason"] == "lease expired" else (
                "lost_heartbeat" if "heartbeat" in row["reason"] else "hard_ceiling")
            self.finalize_failure(row["id"], {"reason": normalized, "phase": "scheduler",
                                                "recovery_disposition": "retry_scheduled"}, now)
            token = set_current_user_id(int(user_id))
            try:
                build = self._row(row["id"])
                if build.get("report_id"):
                    self.db.append_app_feedback_report_action(
                        build["report_id"], "build lease released",
                        f"Build #{row['id']} was released: {row['reason']}. Its old attempt is fenced and the slot "
                        "is free for ready work.")
                try:  # keep what it pushed, so the next message carries on from there (as stop() does)
                    branch = self.find_branch(row["id"], build.get("repo") or None) or ""
                except Exception:
                    branch = ""
                if branch:
                    self._save_work(build, branch, None,
                                    "Taken back after Codex's worker went quiet; look at the branch's commits to see what's done.")
            except Exception:
                pass
            try:
                self.chats.add(row["chat_id"], "assistant",
                               f"I took this build back because its {row['reason']}. Anything its old attempt sends "
                               "now is ignored, and the work can start again.", actions=[{"type": "build"}])
            except Exception:
                pass
            finally:
                reset_current_user_id(token)
        return [row["id"] for row in taken]

    def _touch_owned(self, build, worker_id="", attempt="", working=False):
        """A live call from the owning attempt keeps its build fresh, checked and written under the reservation lock,
        so the build can't be taken back between the check and the write. False when the caller lost it."""
        with self._reservation_lock:
            if self.fence(build["id"], worker_id, attempt):
                return False
            now = time.time()
            self._conn().execute(
                "UPDATE dieter_chat_builds SET updated_at=?, "
                "lease_until=CASE WHEN lease_until > 0 THEN ? ELSE lease_until END, "
                "progress_at=CASE WHEN ? THEN ? ELSE progress_at END "
                "WHERE id=? AND status IN ('starting', 'working')",
                (now, now + self.DUET_LEASE_SECONDS, 1 if working else 0, now, build["id"]))
            self._conn().execute("UPDATE dieter_codex_workers SET seen_at=? WHERE worker_id=?",
                                 (now, build["claimed_by_worker"]))
            self.db._commit()
            return True

    def drain(self, user_id):
        """Start queued project builds, oldest first, while fewer than MAX_RUNNING are going and none is already
        working the same project (it would be two on one branch). Called when an answer arrives and when a build ends."""
        from database import reset_current_user_id, set_current_user_id

        if self.paused_until(user_id):
            self._hand_to_codex(user_id)  # Claude's plan limit was reached: Codex may take the next one
            return
        if not self.claude_on_weekly_pace(user_id):
            self._hand_to_codex(user_id)  # ahead of Claude's weekly pace: Codex takes the next one (Dec 9)
            return
        # Preserve explicit queued lane assignments; only old preference-based rows are normalized.
        if self.background_runner(user_id) == "claude":
            self._conn().execute("UPDATE dieter_chat_builds SET model = 'claude' WHERE user_id = ? AND status = 'queued' "
                                 "AND model = 'codex' AND limit_lane='' AND transfer_day='' AND builder_lane IN ('','any')", (user_id,))
        else:
            self._conn().execute("UPDATE dieter_chat_builds SET model = 'codex' WHERE user_id = ? AND status = 'queued' "
                                 "AND model = 'claude' AND limit_lane='' AND transfer_day=''", (user_id,))
        self.db._commit()
        token = set_current_user_id(user_id)
        try:
            # report builds by priority (high first), then oldest; project builds by age
            queued = self._conn().execute("SELECT * FROM dieter_chat_builds WHERE user_id = ? AND status = 'queued' "
                                          "ORDER BY rank, id", (user_id,)).fetchall()
            started = 0
            for row in (dict(r) for r in queued):
                if not self._report_may_start(row, lanes.CLAUDE) or not build_caps.room(self, row, lanes.CLAUDE):
                    continue
                if ((row.get("model") == "codex" and (row.get("report_id") or build_caps.room(self, row, lanes.CODEX)))
                        or row.get("builder_lane") in (lanes.DEEPSEEK, lanes.ANTIGRAVITY)
                        or not self._transfer_allowed(row, lanes.CLAUDE)):
                    continue  # waiting for a pull worker
                if not self.can_run(row, "claude"):
                    continue  # needs the laptop worker; its check-in takes it, Claude never starts it
                if started and not self.claude_on_weekly_pace(user_id):
                    # Each start uses up room: look again before every further Claude job (Studio #213).
                    self._hand_to_codex(user_id)
                    break
                going = self.running(user_id)
                if len(going) >= MAX_RUNNING:
                    break
                if self._blocked(row, going):
                    continue
                if row["project_id"]:
                    work, _ = self.continue_work("project", row["project_id"], row["request"])
                else:
                    work, _ = self.continue_work("chat", row["chat_id"], row["request"])
                with self._reservation_lock:
                    current = self._row(row["id"])
                    if (current["status"] != "queued" or self.paused_until(user_id)
                            or not self._transfer_allowed(current, lanes.CLAUDE)
                            or not self._report_may_start(current, lanes.CLAUDE)
                            or self._blocked(current, self.running(user_id))):
                        continue
                    reservation = build_caps.reserve(self, current, lanes.CLAUDE, time.time())
                    if not reservation:
                        self.db._commit()
                        continue
                    self._set(row["id"], work_id=work["id"] if work else None, status="starting",
                              created_at=time.time(), builder_lane=lanes.CLAUDE, model=lanes.CLAUDE,
                              transfer_day=self._claimed_day(current, lanes.CLAUDE), limit_lane="", plan_limit=0)
                started += 1
                try:
                    self._send(row["id"], reservation)
                except Exception:
                    self._set(row["id"], status="failed")
        finally:
            reset_current_user_id(token)

    # --- Always on: Claude keeps working within the plan's limits (Studio #69) ---

    def setting(self, user_id, key, default=""):
        row = self._conn().execute("SELECT value FROM dieter_chat_settings WHERE user_id = ? AND key = ?",
                                   (int(user_id), key)).fetchone()
        return row["value"] if row else default

    def set_setting(self, user_id, key, value):
        self._write_setting(user_id, key, value)
        self.db._commit()

    def _write_setting(self, user_id, key, value):
        self._conn().execute("INSERT INTO dieter_chat_settings (user_id, key, value) VALUES (?, ?, ?) "
                             "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
                             (int(user_id), key, str(value)))

    def keep_working(self, user_id):
        """The "Keep Claude working" switch on Now (on unless he turned it off)."""
        return self.setting(user_id, "keep_working", "1") != "0"

    def background_preference(self, user_id):
        """Compatibility name for the one preference shown on Now."""
        return self.runner_preference(user_id)

    def runner_preference(self, user_id):
        """The saved preference for every build; read the old background-only key during rollout."""
        value = self.setting(user_id, "runner_preference", "") or self.setting(user_id, "background_runner", "codex")
        return "claude" if value == "claude" else "codex"

    def background_runner(self, user_id):
        """The runner background work can use now; unavailable or limited Codex falls back to Claude."""
        if (self.runner_preference(user_id) == "codex" and self.codex_alive(user_id)
                and not self.codex_paused_until(user_id)):
            return "codex"
        return "claude"

    @staticmethod
    def _typed(reading):
        """Was this usage reading typed in by hand (not read by a script)?"""
        return str((reading.get("payload") or {}).get("source_kind") or "").startswith("manual")

    @staticmethod
    def _reserve_taper(minimum, projected, remaining, now, reset_at):
        """Reserve left at *now*. Both the learned and minimum parts reach zero at reset."""
        base = min(float(remaining), max(float(minimum), float(projected)))
        seconds = max(0.0, float(reset_at or 0) - float(now))
        if seconds >= 86400:
            return base
        return base * seconds / 86400 if reset_at else base

    def claude_minimum_reserve(self, user_id):
        """New setting, with #187's floor as the additive rollout fallback."""
        raw = self.setting(user_id, "claude_minimum_reserve", "")
        if raw == "":
            raw = self.setting(user_id, "claude_weekly_floor", "10")
        try:
            return max(10, min(100, int(raw or 10)))
        except ValueError:
            return 10

    def set_claude_minimum_reserve(self, user_id, value):
        try:
            value = max(10, min(100, int(value)))
        except (TypeError, ValueError) as exc:
            raise ValueError("Claude minimum reserve must be 10 to 100%.") from exc
        self.set_setting(user_id, "claude_minimum_reserve", value)
        return value

    def claude_capacity(self, user_id, now=None):
        """Simple pause-based admission summary for the Claude lane."""
        paused = bool(self.paused_until(user_id))
        return {"current": False, "allowed": not paused, "reason": "paused" if paused else "available",
                "minimum_reserve": self.claude_minimum_reserve(user_id), "effective_reserve": None,
                "build_available": None, "weekly_remaining": None, "rolling_remaining": None,
                "typical_build": 20.0, "final_day": False}

    def claude_on_weekly_pace(self, user_id):
        """Whether the Claude lane may take a job (not paused)."""
        return not self.paused_until(user_id)

    def claude_weekly_floor(self, user_id):
        """Compatibility name for callers and old forms during rollout."""
        return self.claude_minimum_reserve(user_id)

    def paused_until(self, user_id):
        """When the pause for the plan's limit ends (0 when not paused)."""
        return max(self._local_pause_until(user_id, "claude"), self._manual_pause_until(user_id, "claude"))

    def runner_pause_status(self, user_id, runner):
        """Read the effective pause state for claude, codex, antigravity, or deepseek."""
        if runner not in {"claude", "codex", "antigravity", "deepseek"}:
            raise ValueError("Runner must be claude, codex, antigravity, or deepseek.")
        local = self._local_pause_until(user_id, runner)
        manual = self._manual_pause_until(user_id, runner)
        latest = self._conn().execute(
            "SELECT action,pause_kind,actor,reason,source,expires_at,created_at FROM dieter_runner_pause_events "
            "WHERE user_id=? AND runner=? ORDER BY id DESC LIMIT 1", (user_id, runner)).fetchone()
        return {"runner": runner, "paused_until": max(local, manual) or None,
                "local_hold_until": local or None, "manual_pause_until": manual or None,
                "active_builds_affected": False, "other_gates": [],
                "latest_change": dict(latest) if latest else None}

    def change_runner_pause(self, user_id, runner, action, pause_kind, actor, reason, source, expires_at=None):
        """Set or clear a manual/local hold. Callers enforce explicit authorization."""
        if runner not in {"claude", "codex", "antigravity", "deepseek"}:
            raise ValueError("Runner must be claude, codex, antigravity, or deepseek.")
        if action not in {"set", "clear"} or pause_kind not in {"manual", "local", "all"}:
            raise ValueError("Use set or clear with a manual or local pause, or clear both with all.")
        if pause_kind == "all" and action != "clear":
            raise ValueError("Use pause_kind 'all' only with clear.")
        reason, source, actor = str(reason or "").strip(), str(source or "").strip(), str(actor or "").strip()
        if not reason or not source or not actor:
            raise ValueError("Actor, reason, and source are required.")
        if action == "set":
            try:
                expires_at = float(expires_at)
            except (TypeError, ValueError):
                raise ValueError("A future expires_at Unix timestamp is required.") from None
            if not time.time() < expires_at <= time.time() + PAUSE_MAX:
                raise ValueError("expires_at must be in the future and within the pause limit.")
        else:
            expires_at = 0
        if pause_kind in ("manual", "all"):
            self._write_setting(user_id, f"{runner}_manual_paused_until", expires_at)
        if pause_kind in ("local", "all"):
            key = "paused_until" if runner == "claude" else f"{runner}_paused_until"
            self._write_setting(user_id, key, expires_at)
        self._conn().execute(
            "INSERT INTO dieter_runner_pause_events "
            "(user_id,runner,action,pause_kind,actor,reason,source,expires_at,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, runner, action, pause_kind, actor, reason, source, expires_at, time.time()))
        self.db._commit()
        if action == "clear":
            try:
                self.drain(user_id)
            except Exception:
                pass  # The change is recorded. The next scheduler pass can retry dispatch.
        return self.runner_pause_status(user_id, runner)

    def pause_for_limit(self, user_id, reset_at=None):
        """The plan's limit was reached: nothing starts until its reset (an hour when we don't know when)."""
        now = time.time()
        try:
            reset_at = float(reset_at)
        except (TypeError, ValueError):
            reset_at = 0
        until = reset_at if now < reset_at <= now + PAUSE_MAX else now + PAUSE_DEFAULT
        self.set_setting(user_id, "paused_until", until)
        return until

    def _looks_like_limit(self, build):
        """This Claude build just failed fast, and so did the LIMIT_STREAK - 1 Claude builds before it, all within the
        last LIMIT_STREAK_WINDOW, with no Claude build finishing in between: that's the plan's limit."""
        now = time.time()
        if now - float(build["created_at"] or now) > QUICK_FAIL_SECONDS:
            return False
        rows = self._conn().execute(
            "SELECT status, plan_limit, created_at, updated_at FROM dieter_chat_builds WHERE user_id = ? AND id < ? "
            "AND model = 'claude' AND status IN ('replied', 'failed') ORDER BY id DESC LIMIT ?",
            (build["user_id"], build["id"], LIMIT_STREAK - 1)).fetchall()
        return len(rows) == LIMIT_STREAK - 1 and all(
            r["status"] == "failed" and r["created_at"] > now - LIMIT_STREAK_WINDOW
            and (r["updated_at"] or 0) - (r["created_at"] or 0) <= QUICK_FAIL_SECONDS for r in rows)

    def forgive_quick_failures(self, user_id, within=FORGIVE_WINDOW):
        """Claude was out: its fast failures in this window were the limit, not the work. Marked as plan-limit runs so
        they don't make anything "failed twice" (stuck). Returns how many."""
        cur = self._conn().execute(
            "UPDATE dieter_chat_builds SET plan_limit = 1 WHERE user_id = ? AND model = 'claude' AND status = 'failed' "
            "AND plan_limit = 0 AND created_at > ? AND updated_at - created_at <= ?",
            (user_id, time.time() - within, QUICK_FAIL_SECONDS))
        self.db._commit()
        return cur.rowcount

    def handoff_all(self, user_id, reset_at=None):
        """"Claude's out" (one tap on Now, or the connector): pause Claude, clear its fast failures from "stuck", and
        queue the latest failed Claude build of each report, project or chat from the last day for Codex. Returns
        {"queued": [build ids], "forgiven": n, "claude_paused_until": t}."""
        if user_id is None:
            raise ValueError("Sign in to Dieter first.")
        forgiven = self.forgive_quick_failures(user_id)
        until = self.pause_for_limit(user_id, reset_at) if reset_at is not None else (
            self.paused_until(user_id) or self.pause_for_limit(user_id))
        rows = self._conn().execute(
            "SELECT b.* FROM dieter_chat_builds b WHERE b.user_id = ? AND b.model = 'claude' "
            "AND b.builder_lane != ? AND b.status IN ('failed','replied','stopped','queued') AND b.created_at > ? "
            "AND NOT EXISTS (SELECT 1 FROM dieter_chat_builds newer WHERE newer.user_id=b.user_id AND newer.id>b.id "
            "AND ((b.report_id IS NOT NULL AND newer.report_id=b.report_id) "
            "OR (b.project_id IS NOT NULL AND newer.project_id=b.project_id) "
            "OR (b.report_id IS NULL AND b.project_id IS NULL AND newer.chat_id=b.chat_id))) "
            "ORDER BY b.id DESC", (user_id, lanes.CLAUDE_DUET, time.time() - FORGIVE_WINDOW)).fetchall()
        queued = []
        for raw in rows:
            row = dict(raw)
            if row["status"] == "replied" and row.get("report_id") and not self.report_eligible(row["report_id"]):
                continue
            active = self._conn().execute(
                "SELECT 1 FROM dieter_chat_builds WHERE user_id=? AND id!=? AND status IN ('queued','starting','working') "
                "AND ((? IS NOT NULL AND report_id=?) OR (? IS NOT NULL AND project_id=?) "
                "OR (? IS NULL AND ? IS NULL AND chat_id=?)) LIMIT 1",
                (user_id, row["id"], row.get("report_id"), row.get("report_id"),
                 row.get("project_id"), row.get("project_id"), row.get("report_id"),
                 row.get("project_id"), row["chat_id"])).fetchone()
            if active:
                continue
            changed = self._conn().execute(
                "UPDATE dieter_chat_builds SET status='queued', model='codex', builder_lane='codex', "
                "plan_limit=1, run_url='', updated_at=? WHERE id=? AND status IN ('failed','replied','stopped','queued')",
                (time.time(), row["id"])).rowcount
            if changed:
                queued.append(row["id"])
        self.db._commit()
        self.drain(user_id)
        return {"queued": queued, "forgiven": forgiven, "claude_paused_until": until}

    def handoff_after_limit(self, user_id, build_id):
        """Retry one failed Claude build after its owner confirms a plan limit."""
        if user_id is None:
            raise ValueError("Sign in to Dieter first.")
        conn = self._conn()
        updated = conn.execute(
            "UPDATE dieter_chat_builds AS b SET status = 'queued', plan_limit = 1, "
            "run_url = '', updated_at = ? WHERE b.id = ? AND b.user_id = ? "
            "AND b.model = 'claude' AND b.status = 'failed' "
            "AND NOT EXISTS (SELECT 1 FROM dieter_chat_builds AS newer "
            "WHERE newer.user_id = b.user_id AND newer.id > b.id AND "
            "(newer.chat_id = b.chat_id OR newer.report_id = b.report_id OR newer.project_id = b.project_id))",
            (time.time(), int(build_id), user_id))
        if updated.rowcount != 1:
            raise ValueError("Choose the latest failed Claude build for this chat, report or project.")
        until = self.paused_until(user_id) or self.pause_for_limit(user_id)
        self.db._commit()
        self.drain(user_id)
        row = self._row(build_id)
        return {"build_id": row["id"], "status": row["status"], "model": row["model"],
                "claude_paused_until": until}

    def always_on(self, user_id):
        """What the Now screen shows about it: the switch, the pause line and the credits reminder."""
        until = self.paused_until(user_id)
        capacity = self.claude_capacity(user_id)
        text = ""
        if until:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            def at(t):
                local = datetime.fromtimestamp(t, ZoneInfo(PICKER_ZONE))
                now = datetime.fromtimestamp(time.time(), ZoneInfo(PICKER_ZONE))
                return (local.strftime("%H:%M") if local.date() == now.date() else
                        f"{local.strftime('%a %b')} {local.day}, {local.strftime('%H:%M')}")

            text = "Paused: Claude plan limit, resumes ~" + at(until)
            if self.keep_working(user_id) and self.codex_alive(user_id):
                text = ("Claude paused until ~" + at(until) + " - Codex's limit is reached too, resumes ~"
                        + at(self.codex_paused_until(user_id))) if self.codex_paused_until(user_id) else \
                       "Claude paused until ~" + at(until) + " - Codex is building"
            elif self.keep_working(user_id) and self.setting(user_id, "codex_seen", "0") != "0":
                text += " (the Codex worker on your PC isn't running, so builds wait)"
        elif not capacity["allowed"]:
            text = f"Claude is waiting at its weekly floor/reserve: {capacity['reason']}; Codex and Duet keep working."
        warnings = self._unclaimable_builds(user_id)
        messages = [item["unclaimable_reason"] for item in warnings]
        messages.append(self.setting(user_id, "idle_warning", ""))
        return {"on": self.keep_working(user_id), "paused": text,
                "claude_weekly_floor": self.claude_weekly_floor(user_id),
                "claude_capacity": capacity,
                "runner_preference": self.runner_preference(user_id),
                "background_preference": self.runner_preference(user_id),
                "credits_reminder": self.setting(user_id, "credits_reminder", "") != "dismissed",
                "unclaimable_builds": warnings, "unclaimable_reason": messages[0] if warnings else "",
                "idle_warning": " ".join(filter(None, messages))}

    def duration_estimates(self, user_id):
        """Rough runner medians from recent completed builds; never promised start times."""
        rows = self._conn().execute(
            "SELECT model, updated_at - created_at AS seconds FROM dieter_chat_builds "
            "WHERE user_id = ? AND status = 'replied' AND updated_at > created_at "
            "AND updated_at - created_at BETWEEN 60 AND 14400 ORDER BY updated_at DESC LIMIT 60",
            (int(user_id),)).fetchall()
        grouped = {"claude": [], "codex": []}
        for row in rows:
            grouped["codex" if row["model"] == "codex" else "claude"].append(float(row["seconds"]) / 60)
        estimates = {}
        for runner, values in grouped.items():
            if values:
                values.sort()
                estimates[runner] = max(1, round(values[len(values) // 2]))
        return estimates

    def duration_samples(self, user_id, days=14):
        """Observed build minutes per runner over the last days: the only ground a forecast bar may stand on (Studio #209)."""
        rows = self._conn().execute(
            "SELECT model, builder_lane, updated_at - created_at AS seconds FROM dieter_chat_builds "
            "WHERE user_id = ? AND status = 'replied' AND updated_at > ? AND updated_at - created_at BETWEEN 60 AND 14400",
            (int(user_id), time.time() - days * 86400)).fetchall()
        samples = {"claude": [], "codex": [], "antigravity": [], "deepseek": []}
        for row in rows:
            runner = row["builder_lane"] if row["builder_lane"] in (lanes.ANTIGRAVITY, lanes.DEEPSEEK) else (
                "codex" if row["model"] == "codex" else "claude")
            samples[runner].append(float(row["seconds"]) / 60)
        return samples

    def _count(self, where, params):
        return self._conn().execute(f"SELECT count(*) AS n FROM dieter_chat_builds WHERE {where} AND created_at > ?",
                                    (*params, time.time() - 86400)).fetchone()["n"]

    def idle_room(self, user_id):
        """May the picker start another build now: switched on, under the daily count, and Duet's reservation is free,
        or a live Codex slot is free when Codex is the runner or Claude is paused (Studio #213), or Claude is the
        runner (no live Codex worker, or the Claude preference) and on its weekly pace with fewer than 3 going."""
        if not self.keep_working(user_id) or self._count("user_id = ? AND idle = 1", (user_id,)) >= IDLE_PER_DAY:
            return False
        return any(item["can_run"] for item in self.provider_options(
            {"user_id": user_id, "automatic": True}, user_id))

    def _ordinary_running(self, user_id):
        """Active ordinary builds; Duet has its own single reservation and lease capacity."""
        return self._conn().execute(
            "SELECT count(*) FROM dieter_chat_builds WHERE user_id=? AND status IN ('starting','working') "
            "AND builder_lane != ? AND updated_at > ?",
            (int(user_id), lanes.CLAUDE_DUET, time.time() - STALE_SECONDS)).fetchone()[0]

    def _codex_busy(self, user_id):
        """Queued and active Codex work already fills every free live slot (Studio #175). Another lane's reservation
        doesn't consume one. With no live slot recorded, any queued or active Codex build counts as busy."""
        taken = self._conn().execute(
            "SELECT count(*) FROM dieter_chat_builds WHERE user_id = ? "
            "AND builder_lane IN (?, '', 'any') AND "
            "(status = 'queued' OR (status IN ('starting', 'working') AND updated_at > ?))",
            (user_id, lanes.CODEX, time.time() - STALE_SECONDS)).fetchone()[0]
        capacity = sum(self.machine_capacity(user_id, m)["capacity"] for m in self._live_machines())
        return taken >= max(1, capacity)

    # --- Slots: how many Codex builds one PC may run at once (Studio #175, docs/pc_codex_slots_plan.md) ---

    @staticmethod
    def _reported_slots(reported):
        try:
            return max(1, min(CODEX_SLOTS_MAX, int(reported.get("slots") or 1)))
        except (TypeError, ValueError):
            return 1

    def _live_machines(self):
        """{machine: [(worker_id, slot, slots reported)]} for slots that checked in lately."""
        machines = {}
        for row in self._conn().execute(
                "SELECT worker_id, machine_id, slot, slots FROM dieter_codex_workers WHERE seen_at > ? "
                "ORDER BY worker_id", (time.time() - CODEX_ALIVE,)).fetchall():
            machine = row["machine_id"] or slot_identity(row["worker_id"])[0]
            machines.setdefault(machine, []).append((row["worker_id"], int(row["slot"] or 1), int(row["slots"] or 1)))
        return machines

    def codex_slots_setting(self, user_id):
        """His ceiling on slots per PC (Studio #175). Unset means 1, today's one build per PC; he raises it to 2."""
        try:
            value = int(self.setting(user_id, "codex_slots_per_machine", "1") or 1)
        except ValueError:
            value = 1
        return max(1, min(CODEX_SLOTS_MAX, value))

    def codex_slots_wanted(self):
        """How many slots the PC worker should run (Studio #200): his slots setting. The worker has no session, so this
        is the highest setting among the people Dieter builds for; Dieter still decides when a second slot works."""
        users = {r["user_id"] for r in self._conn().execute("SELECT DISTINCT user_id FROM dieter_chat_builds")}
        users |= {r["user_id"] for r in self._conn().execute(
            "SELECT user_id FROM dieter_chat_settings WHERE key = 'codex_slots_per_machine'")}
        users.add(get_current_user_id())
        users.discard(None)
        return max([self.codex_slots_setting(u) for u in users] or [1])

    def set_codex_slots(self, user_id, value):
        """Set his ceiling on Codex builds per PC (Studio #191): 1 or 2. Lowering it only stops new claims; a build
        already running in the second slot finishes, since only reservation checks the limit."""
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"Codex slots per PC is 1 to {CODEX_SLOTS_MAX}.")
        if not 1 <= value <= CODEX_SLOTS_MAX:
            raise ValueError(f"Codex slots per PC is 1 to {CODEX_SLOTS_MAX}.")
        self.set_setting(user_id, "codex_slots_per_machine", str(value))
        return value

    def codex_slots_summary(self, user_id):
        """What Now shows beside the switch: the setting and each live PC's capacity and idle reasons."""
        return {"setting": self.codex_slots_setting(user_id), "max": CODEX_SLOTS_MAX,
                "machines": self.codex_slots(user_id), "allowance": self.codex_allowance_summary(user_id),
                "mode": self.codex_slot_mode(user_id), "reserve": self.codex_minimum_reserve(user_id)}

    def codex_slot_mode(self, user_id):
        value = self.setting(user_id, "codex_slot_mode", "strict_pace")
        return value if value in {"strict_pace", "reserve", "always_on"} else "strict_pace"

    def codex_minimum_reserve(self, user_id):
        try:
            return max(0, min(100, int(self.setting(user_id, "codex_minimum_reserve", "15") or 15)))
        except ValueError:
            return 15

    def set_codex_allowance_policy(self, user_id, mode, reserve):
        if mode not in {"strict_pace", "reserve", "always_on"}:
            raise ValueError("Codex slot 2 mode is strict pace, reserve rule, or always on.")
        try:
            reserve = max(0, min(100, int(reserve)))
        except (TypeError, ValueError) as exc:
            raise ValueError("Codex reserve must be 0 to 100%.") from exc
        self.set_setting(user_id, "codex_slot_mode", mode)
        self.set_setting(user_id, "codex_minimum_reserve", reserve)

    def codex_allowance_summary(self, user_id, now=None):
        paused = bool(self.codex_paused_until(user_id))
        return {"current": False, "allowed": not paused, "remaining": None, "effective_reserve": None,
                "reason": "Codex is paused" if paused else "available"}

    def codex_allowance_room(self, user_id):
        """Whether a second Codex slot is allowed (simple pause gate, no fragile usage-monitor forecasts)."""
        return not self.codex_paused_until(user_id)

    def machine_capacity(self, user_id, machine):
        """How many builds this PC may run now, and why not more: {capacity, limit_reason}."""
        slots = self._live_machines().get(machine, [])
        reported = min(max([s[2] for s in slots] + [1]), CODEX_SLOTS_MAX)
        live = len({s[1] for s in slots})
        setting = self.codex_slots_setting(user_id)
        capacity, reason = reported, ("the worker runs one slot" if reported == 1 else "")
        if 0 < live < capacity:
            capacity, reason = live, "only one slot has checked in lately"
        if setting < capacity:
            capacity, reason = setting, f"the slots setting is {setting}"
        if capacity > 1 and self.codex_paused_until(user_id):
            capacity, reason = 1, "Codex is paused for its limit"
        return {"capacity": capacity, "limit_reason": reason, "reported_slots": reported, "setting": setting}

    def _machine_builds(self, user_id, machine):
        """[(worker_id, build id)] for every fresh build of this PC's slots, one entry per build."""
        now = time.time()
        rows = self._conn().execute(
            "SELECT id, claimed_by_worker FROM dieter_chat_builds WHERE user_id = ? AND model = 'codex' "
            "AND status IN ('starting', 'working') AND updated_at > ? "
            "AND (lease_until = 0 OR lease_until > ?) AND claimed_by_worker != '' ORDER BY id",
            (user_id, now - STALE_SECONDS, now)).fetchall()
        return [(r["claimed_by_worker"], r["id"]) for r in rows
                if slot_identity(r["claimed_by_worker"] or "")[0] == machine]

    def _machine_active(self, user_id, machine):
        """{worker_id: build id} for this PC's slots with a fresh build."""
        return dict(self._machine_builds(user_id, machine))

    def _machine_full(self, user_id, machine, slot=1):
        """This PC already runs its limit, or this slot is beyond it. Counts builds, not slot names, so one slot
        holding two builds can't hide one (Studio #180)."""
        capacity = self.machine_capacity(user_id, machine)["capacity"]
        return slot > capacity or len(self._machine_builds(user_id, machine)) >= capacity

    def codex_free_slots(self, user_id):
        """Read-only: [(machine, worker_id, capabilities)] for each live Codex slot a check-in could fill now, by the
        same rules check-in uses: Codex not paused, the slot holds no build, and it is within its PC's capacity with
        the PC below its limit. A busy slot's capabilities never count for a free one (Studio #216)."""
        if self.codex_paused_until(user_id):
            return []
        capabilities = dict(self._recent_workers())
        free = []
        for machine, slots in sorted(self._live_machines().items()):
            active = self._machine_active(user_id, machine)
            for worker_id, slot, _ in sorted(slots, key=lambda s: s[1]):
                if worker_id in active or self._machine_full(user_id, machine, slot):
                    continue
                free.append((machine, worker_id, capabilities.get(worker_id) or self._clean_capabilities({})))
        return free

    def codex_slots(self, user_id):
        """Each live PC's slots: what each one holds, or why it is idle (Studio #175)."""
        queued = [dict(r) for r in self._conn().execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id = ? AND model = 'codex' AND status = 'queued' "
            "ORDER BY rank, id", (user_id,)).fetchall()]
        capabilities = dict(self._recent_workers())
        going = self.running(user_id)
        out = []
        for machine, slots in sorted(self._live_machines().items()):
            cap = self.machine_capacity(user_id, machine)
            active = self._machine_active(user_id, machine)
            entries = []
            for worker_id, slot, _ in slots:
                build_id = active.get(worker_id)
                if build_id:
                    reason = ""
                elif slot > cap["capacity"]:
                    reason = cap["limit_reason"]
                elif len(active) >= cap["capacity"]:
                    reason = "this PC is already at its limit"
                elif queued:
                    caps = capabilities.get(worker_id) or self._clean_capabilities({})
                    blocked = [(b, self.codex_blocker_reason(b, caps, going)) for b in queued
                               if not self.codex_may_take(b, user_id, caps, going)]
                    details = "; ".join(reason for _, reason in blocked)
                    reason = "nothing queued is eligible" + (f": {details}" if details else "")
                else:
                    reason = "no eligible work is queued"
                entries.append({"worker_id": worker_id, "slot": slot, "build_id": build_id, "idle_reason": reason})
            out.append({"machine": machine, "capacity": cap["capacity"], "reported_slots": cap["reported_slots"],
                        "setting": cap["setting"], "limit_reason": cap["limit_reason"], "slots": entries})
        return out

    def failed_twice(self, report_id=None, project_id=None):
        """The last two real attempts both failed (limits and intentional releases are not failures)."""
        column, value = ("report_id", report_id) if report_id else ("project_id", project_id)
        candidates = self._conn().execute(
            f"SELECT status, plan_limit, progress FROM dieter_chat_builds WHERE {column} = ? "
            "AND plan_limit = 0 AND status != 'superseded' ORDER BY id DESC", (int(value),)).fetchall()
        rows = []
        for row in candidates:
            try:
                progress = json.loads(row["progress"] or "[]")
            except (TypeError, ValueError):
                progress = []
            released = any(isinstance(item, dict)
                           and str(item.get("line") or "").startswith("Released:")
                           for item in progress)
            if not released:
                rows.append(row)
            if len(rows) == 2:
                break
        return len(rows) == 2 and all(r["status"] == "failed" for r in rows)

    def _latest_for(self, column, value):
        row = self._conn().execute(f"SELECT * FROM dieter_chat_builds WHERE {column} = ? ORDER BY id DESC LIMIT 1",
                                   (int(value),)).fetchone()
        return dict(row) if row else None

    def report_state(self, report_id, user_id=None):
        """Fingerprint changes that make an empty report worth trying again."""
        conn = self._conn()
        text = ""
        try:
            row = conn.execute("SELECT title, raw_feedback, status, audit_action_history_json "
                               "FROM app_feedback_reports WHERE id = ?",
                               (int(report_id),)).fetchone()
            text = "|".join(str(value or "") for value in row) if row else ""
            answered = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM studio_questions WHERE report_id = ? "
                                    "AND answered_at IS NOT NULL", (int(report_id),)).fetchone()
        except Exception:
            answered = (0, 0)
        build = {"report_id": int(report_id), "user_id": user_id}
        can = (self.can_run(build, "claude"),
               bool(user_id is not None and self.codex_alive(user_id) and self.can_run(build, "codex", user_id)))
        wanted = sorted((self._requirements_for(build) or (set(), ""))[0])
        return repr((hash_text(text), tuple(answered), wanted, can))

    def remember_report_state(self, build_id):
        """Remember state after this build's own note, so only a later change wakes an empty run."""
        build = self._row(build_id)
        if build and build.get("report_id") and (build.get("outcome") in EMPTY_OUTCOMES
                                                 or build.get("status") == "replied"):
            self._set(build_id, report_state=self.report_state(build["report_id"], build["user_id"]))

    def _recent_empty(self, column, value):
        return self._conn().execute(f"SELECT count(*) AS n FROM dieter_chat_builds WHERE {column} = ? AND outcome != '' "
                                    "AND outcome != 'checked' AND updated_at > ?",
                                    (int(value), time.time() - 3600)).fetchone()["n"]

    def _recent_without_work(self, project_id):
        """Picker runs on this project that finished in the last hour with no branch or pull request (Studio #211).

        The same rule as the restart-loop health check: a project run that only answers or adds a note is fine, but a
        third one inside an hour is a loop, whatever its reply says."""
        return self._conn().execute(
            "SELECT count(*) AS n FROM dieter_chat_builds b LEFT JOIN dieter_build_work w ON w.id = b.work_id "
            "WHERE b.project_id = ? AND b.idle = 1 AND b.status IN ('replied', 'failed', 'stopped') "
            "AND b.created_at > ? AND COALESCE(b.pull_request, w.pull_request) IS NULL "
            "AND COALESCE(w.branch, '') = ''", (int(project_id), time.time() - 3600)).fetchone()["n"]

    def _latest_idle_project_without_work(self, project_id):
        """Latest idle reply with neither a branch nor PR, including replies that did not set nothing_built."""
        row = self._conn().execute(
            "SELECT b.* FROM dieter_chat_builds b LEFT JOIN dieter_build_work w ON w.id = b.work_id "
            "WHERE b.project_id = ? AND b.idle = 1 AND b.status = 'replied' "
            "AND b.created_at > ? AND COALESCE(b.pull_request, w.pull_request) IS NULL "
            "AND COALESCE(w.branch, '') = '' ORDER BY b.id DESC LIMIT 1",
            (int(project_id), time.time() - 86400)).fetchone()
        return dict(row) if row else None

    def _report_non_progress_count(self, report_id):
        empty = ", ".join("?" for _ in EMPTY_OUTCOMES)
        return self._conn().execute(
            f"SELECT count(*) AS n FROM dieter_chat_builds WHERE report_id = ? AND created_at > ? "
            "AND plan_limit = 0 AND outcome != 'checked' "
            "AND (status IN ('failed', 'stopped') OR nothing_built = 1 "
            f"OR outcome IN ({empty}) OR (status = 'replied' AND COALESCE(github_pr_state, '') != 'merged' "
            "AND COALESCE(github_merge_sha, '') = ''))",
            (int(report_id), time.time() - 86400, *EMPTY_OUTCOMES)).fetchone()["n"]

    def report_eligible(self, report_id):
        """The picker may start this report: report_wait_reason has nothing holding it (Studio #219)."""
        return not self.report_wait_reason(report_id)

    def _project_build_naming(self, report_id):
        """Id of a live project build of the report's owner whose step names this Studio report, or None (Studio
        #219). A queued build counts however long it has waited (it can sit behind a file claim for hours; review
        74); a starting or working one only while it still sends heartbeats."""
        try:
            owner = self._conn().execute("SELECT user_id FROM app_feedback_reports WHERE id = ?",
                                         (int(report_id),)).fetchone()
        except Exception:
            owner = None
        if not owner:
            return None
        rows = self._conn().execute(
            "SELECT id, request FROM dieter_chat_builds WHERE project_id IS NOT NULL AND report_id IS NULL "
            "AND user_id = ? AND (status = 'queued' OR (status IN ('starting', 'working') AND updated_at > ?)) "
            "ORDER BY id", (owner["user_id"], time.time() - STALE_SECONDS)).fetchall()
        return next((r["id"] for r in rows if int(report_id) in studio_refs(r["request"])), None)

    def report_wait_reason(self, report_id, live=True):
        """Why the picker won't start this report now, in plain words, or "" when it may (Studio #219).

        report_eligible is this rule's yes or no, so Studio's Now and the picker can't disagree. The picker may start
        it when: not 6 builds on it today, the last two not both failures, nothing of it running, and its last build
        didn't leave a pull request still waiting to be decided (or one GitHub can't say about). A build that replied
        with a question is kept out earlier (idle_reports); one that replied with nothing more to decide, or whose
        pull request has gone in, is picked up again to do the next thing.

        live=False reads a pull request's state from what Dieter last recorded from GitHub instead of asking GitHub,
        so Now can show every report's reason without a GitHub call per report; the picker always asks live."""
        def pr_state(build):
            return self._pr_for_build(build) if live else (build.get("github_pr_state") or None)

        if self.failed_twice(report_id=report_id):
            return "its last two builds failed; it waits until you look at it"
        if self._count("report_id = ? AND outcome != 'checked'", (int(report_id),)) >= REPORT_MAX_PER_DAY:
            return f"built {REPORT_MAX_PER_DAY} times today; it reached the hard safety ceiling until tomorrow"
        if self._report_non_progress_count(report_id) >= REPORT_PER_DAY:
            return f"had {REPORT_PER_DAY} non-progress builds today; it waits until tomorrow"
        last = self._latest_for("report_id", report_id)
        if self._recent_empty("report_id", report_id) >= EMPTY_PER_HOUR:
            return "two runs this hour found nothing to build; it waits an hour"
        if self._running_for_report(report_id):
            return "a build of it is running"  # an older build may still go though a newer one replied (Studio #176)
        project_build = self._project_build_naming(report_id)
        if project_build:
            return f"a project step (build {project_build}) is already doing its work"
        if last is None or last["status"] == "failed":
            return ""
        pr = last.get("pull_request")
        if last["status"] == "stopped":
            if not pr:
                return ""
            if last.get("outcome") == LEASE_LOST and self._pull_request_failed_review(pr):
                # Its worker went quiet while the PR's current head had failed review. Queue the correction rather
                # than leave the PR (and its file claims) waiting with nothing fixing it (Studio #219, coord #175).
                # A build he stopped himself has no outcome and stays stopped.
                return ""
            return "" if pr_state(last) in ("merged", "closed") else \
                f"pull request #{pr} from a stopped build is still open"
        if last["status"] != "replied":
            return "a build of it is queued or starting"
        skip = self.recent_success_skip(report_id, last)
        if skip:
            return skip
        if last.get("outcome") == "blocked_on_report":
            if last.get("report_state") != self.report_state(report_id, last.get("user_id")):
                return ""  # his answer or a changed request can replace the old dependency
            waiting = [n for n in _ids(last.get("blocked_on")) if not self._report_done(n)]
            return ("waiting on " + ", ".join(f"#{n}" for n in waiting) + " to be done") if waiting else ""
        if last.get("outcome") in EMPTY_OUTCOMES:
            user = last.get("user_id")
            if last.get("report_state") == self.report_state(report_id, user):
                # same answer as last time: wait for a new answer, request text or capability
                return WAIT_REASONS.get(last["outcome"], "its last build found nothing to do") + \
                    "; a new note or answer wakes it"
            return ""
        if last.get("nothing_built"):
            return "its last build found nothing to build; a new note or answer wakes it"
        if pr:
            if self._pull_request_failed_review(pr):
                return ""  # the held PR needs a correction build, not a manual close (Studio #224)
            state = pr_state(last)
            if state in ("merged", "closed"):
                return ""
            return f"pull request #{pr} waits for review or merge" if state == "open" else \
                f"waiting to hear from GitHub about pull request #{pr}"
        return ""

    def _pull_request_failed_review(self, pull_request):
        """Whether the latest recorded head of an open PR has a failing independent review.

        Review submission records risk before it can record a verdict, so the newest risk row is the current head
        known to Dieter. Older failed heads must not wake a report after a correction has already been pushed.
        """
        conn = self._conn()
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('dieter_pr_risk','dieter_pr_reviews')"
        ).fetchall()
        if len(tables) != 2:
            return False
        row = conn.execute(
            "SELECT head_sha FROM dieter_pr_risk WHERE pr=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (int(pull_request),)).fetchone()
        if not row:
            return False
        return bool(conn.execute(
            "SELECT 1 FROM dieter_pr_reviews WHERE pr=? AND head_sha=? AND verdict='fail' LIMIT 1",
            (int(pull_request), row["head_sha"])).fetchone())

    def recent_success_skip(self, report_id, last=None):
        """Why the picker must not rebuild this report yet, or "" (Studio #213, repeat guard).

        For REPEAT_QUIET_SECONDS after a successful reply, an unchanged report isn't rebuilt. A newer note or status
        change, an answered question, or an unfinished plan phase is new work and releases it. (Start now and chained
        steps don't ask this.) Compares the fingerprint saved when the build replied, not prose."""
        last = last or self._latest_for("report_id", report_id)
        if not last or last["status"] != "replied" or not last.get("report_state"):
            return ""
        if last.get("outcome") == "blocked_on_report":
            return ""  # it has its own retry rule (blocker done, or an hour)
        if last["updated_at"] <= time.time() - REPEAT_QUIET_SECONDS:
            return ""
        if self.plan_progress(report_id)["next_phase"]:
            return ""
        if last["report_state"] != self.report_state(report_id, last.get("user_id")):
            return ""
        return "recent successful build; no newer report activity"

    def _running_for_report(self, report_id):
        return self._conn().execute(
            "SELECT count(*) AS n FROM dieter_chat_builds WHERE report_id = ? AND status IN ('queued', 'starting', "
            "'working') AND updated_at > ?", (int(report_id), time.time() - STALE_SECONDS)).fetchone()["n"]

    def _report_exists(self, report_id):
        try:
            return bool(self._conn().execute("SELECT 1 FROM app_feedback_reports WHERE id = ?",
                                              (int(report_id),)).fetchone())
        except Exception:
            return False

    def _report_done(self, report_id):
        try:
            row = self._conn().execute("SELECT status FROM app_feedback_reports WHERE id = ?",
                                       (int(report_id),)).fetchone()
        except Exception:
            return False
        # Watching is deliberately unfinished: it is waiting for observation or another piece of work. Treating it
        # as done wakes every report ordered after it and was the cause of Studio #204's repeated builds (#219).
        return bool(row) and row["status"] == "done"

    def _record_blockers(self, build, blockers):
        """Record the reports a build said it's blocked on as this report's prerequisites ("after"), so the picker
        leaves it alone until they're done (Studio #176). Only reports that exist and aren't done yet."""
        report_id = int(build["report_id"])
        conn = self._conn()
        try:
            known = [n for n in blockers if conn.execute("SELECT 1 FROM app_feedback_reports WHERE id = ?",
                                                         (n,)).fetchone() and not self._report_done(n)]
            if not known:
                return []
            row = conn.execute("SELECT priority, after_json FROM studio_report_order WHERE report_id = ?",
                               (report_id,)).fetchone()
        except Exception:
            return []  # no Studio tables here: the outcome alone still holds the report back
        current = sorted(set(_ids(json.loads(row["after_json"] or "[]") if row else [])))
        added = [n for n in known if n not in current]
        if not added:
            return []
        after = sorted(set(current) | set(added))
        conn.execute("INSERT INTO studio_report_order (report_id, priority, after_json, updated_at) "
                     "VALUES (?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE SET "
                     "after_json = excluded.after_json, updated_at = excluded.updated_at",
                     (report_id, row["priority"] if row else "normal", json.dumps(after)))
        self.db._commit()
        try:
            self.db.append_app_feedback_report_action(
                report_id, "order", "After " + ", ".join(f"#{n}" for n in after)
                + f" (build {build['id']} said it's blocked on " + ", ".join(f"#{n}" for n in added) + ").")
        except Exception:
            pass
        return added

    def _project_pr_repo(self, build):
        """A PC checkout has no dispatch repo. Never look up its PR number in Dieter's repository."""
        if build.get("repo") or not build.get("project_id"):
            return build.get("repo") or ""
        requirements = self._requirements_for(build)
        local = requirements and requirements[1]
        return f"{REPO.split('/')[0]}/{local}" if local in LOCAL_REPO_ALLOWLIST else ""

    def _project_dependency_reason(self, last):
        """Check the last reply's prerequisites separately from the build's own pull request."""
        project, owner, pr = last["project_id"], last["user_id"], last.get("pull_request")
        wait = last.get("project_wait")
        if wait and last["project_state"] == self._project_wait_state(last):
            for item in wait.split(","):
                kind, _, number = item.partition(":")
                if kind == "lab" and project_waits.lab_busy(self._conn(), owner):
                    return "waiting for Lab to be free"
                if kind == "report":
                    row = self._conn().execute(
                        "SELECT status FROM app_feedback_reports WHERE id=? AND user_id=?", (int(number), owner)
                    ).fetchone()
                    if not row or row["status"] != "done":
                        return f"waiting for Studio report #{number} to be done"
                if kind == "pr":
                    # A separate prerequisite can be a Dieter PR even when the output was a local project PR.
                    repo = self._project_pr_repo(last) if int(number) == pr else last.get("repo")
                    if self._pr_for_build({"pull_request": int(number), "repo": repo}) != "merged":
                        return f"waiting for pull request #{number} to merge"
                    if int(number) == pr:
                        pr = None
        if pr and self._pr_for_build(dict(last, repo=self._project_pr_repo(last))) not in ("merged", "closed"):
            return f"waiting for pull request #{pr} to close or merge"
        return ""

    def project_eligible(self, project_id):
        return not self.project_wait_reason(project_id)

    def project_wait_reason(self, project_id):
        last = self._latest_for("project_id", project_id)
        if last and last["status"] in ("queued", "starting", "working") and last["updated_at"] > time.time() - STALE_SECONDS:
            return "a build is queued or running"
        if last and last["status"] == "replied":
            reason = self._project_dependency_reason(last)
            if reason:
                return reason
        if self._recent_empty("project_id", project_id) >= EMPTY_PER_HOUR:
            return "two runs this hour found nothing to build"
        if self._recent_without_work(project_id) >= EMPTY_PER_HOUR:
            return "two runs this hour left no branch or pull request"
        # A released dependency is real progress even for a run that didn't open a PR.
        if not (last and last["status"] == "replied" and last.get("project_wait")):
            no_work = self._latest_idle_project_without_work(project_id)
            if no_work and no_work.get("project_state") == self.project_state(project_id, no_work.get("user_id")):
                return "no new activity since a run without code in the last day"
            if (last and last["status"] == "replied" and last.get("nothing_built")
                    and last.get("project_state") == self.project_state(project_id, last.get("user_id"))):
                return "nothing to build until the project changes"
        if self.failed_twice(project_id=project_id):
            return "its last two builds failed"
        if self._count("project_id = ? AND idle = 1", (int(project_id),)) >= IDLE_PER_PROJECT_DAY:
            return "daily project limit reached"
        return ""

    def project_state(self, project_id, user_id=None):
        """Fingerprint notes, actions and waiting state so a real change wakes an empty project run."""
        conn = self._conn()
        uid = user_id if user_id is not None else get_current_user_id()
        note = conn.execute("SELECT COALESCE(MAX(id), 0) FROM notes WHERE project_id = ? "
                            "AND source_build_id IS NULL",
                            (int(project_id),)).fetchone()[0]
        actions = conn.execute("SELECT COALESCE(MAX(id), 0), COUNT(*), COALESCE(SUM(status = 'done'), 0) "
                               "FROM recommended_actions WHERE project_id = ?",
                               (int(project_id),)).fetchone()
        have_board = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'assistant_board'").fetchone()
        waiting = (conn.execute("SELECT waiting_on, COALESCE(updated_at, 0) FROM assistant_board "
                                "WHERE user_id = ? AND project_id = ?",
                                (uid, int(project_id))).fetchone() if (have_board and uid is not None) else None)
        return repr((note, tuple(actions), tuple(waiting) if waiting else ()))

    def _project_wait_state(self, build):
        """Include edits to existing actions without invalidating pre-existing no-code cooldowns."""
        state = self.project_state(build["project_id"], build["user_id"])
        actions = self._conn().execute("SELECT id, action, status, priority, sort_order, owner, not_before "
                                       "FROM recommended_actions WHERE project_id = ? ORDER BY id",
                                       (build["project_id"],))
        return hash_text((state, [tuple(row) for row in actions]))

    def remember_project_state(self, build_id):
        build = self._row(build_id)
        if build and build.get("project_id") and build.get("status") == "replied":
            if build.get("project_wait"):
                self._set(build_id, project_state=self._project_wait_state(build))
                return
            work = self._conn().execute("SELECT branch, pull_request FROM dieter_build_work WHERE id = ?",
                                        (build.get("work_id"),)).fetchone() if build.get("work_id") else None
            if not build.get("pull_request") and not (work and (work["branch"] or work["pull_request"])):
                self._set(build_id, project_state=self.project_state(build["project_id"], build.get("user_id")))

    def stuck(self, user_id):
        """Titles of the Studio reports and projects the picker skips until he looks: their last two builds failed."""
        rows = self._conn().execute(
            "SELECT DISTINCT b.report_id, b.project_id, c.title FROM dieter_chat_builds b LEFT JOIN dieter_chats c "
            "ON c.id = b.chat_id WHERE b.user_id = ? AND b.status = 'failed' AND b.plan_limit = 0 AND b.created_at > ?",
            (user_id, time.time() - 7 * 86400)).fetchall()
        return sorted({r["title"] or "Chat" for r in rows
                       if (r["report_id"] and self.failed_twice(report_id=r["report_id"]))
                       or (r["project_id"] and self.failed_twice(project_id=r["project_id"]))})

    def idle_pick(self, user_id, reports, start_report, projects, start_project):
        """Start the next ready thing while there's room, in docs/claude_runs.md's order: Studio reports (already in
        priority order: [{id, area}]), then projects waiting on Claude, then ready ones ([{id, name, note}]).
        start_report(id) and start_project(id, name, note) start one and return whether they did. (Chained next steps
        come first: chain_sweep.) Never two on one area; never anything with a question for him. Returns how many."""
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(user_id)
        started, tried = 0, set()
        self.why_not = []
        try:
            self.recover_duet(user_id)
            self.drain(user_id)
            if self.share_backlog(user_id):
                started += 1  # Studio #217: queued work waiting behind a full laptop goes before anything new
            while self.idle_room(user_id):
                going = [self._row(b["id"]) for b in self.running(user_id)]
                areas = {area_lock_key(b.get("area")) for b in going if b.get("report_id")} - {""}
                busy_projects = {b["project_id"] for b in going if b.get("project_id")}
                busy_repos = {(b.get("repo") or "").lower() for b in going} - {""}
                began = False
                for r in reports:
                    key = ("report", r["id"])
                    area = area_lock_key(r.get("area"))
                    if key in tried:
                        continue
                    if area and area in areas:
                        self.why_not.append(f"report {r['id']}: area {area} already has a build")
                        continue
                    held = self.claim_blockers(user_id, claims_module.area_claims(r.get("area") or ""))
                    if held:
                        self.why_not.append(f"report {r['id']}: waiting for build {held[0][0]}: {held[0][1]}")
                        continue
                    work = {"report_id": r["id"], "user_id": user_id, "automatic": True}
                    if not self._someone_can_run(work, user_id):
                        self.why_not.append(f"report {r['id']}: needs something no available runner has")
                        continue
                    if not self.report_eligible(r["id"]):
                        self.why_not.append(f"report {r['id']}: " + (self.recent_success_skip(r["id"]) or
                                            "not eligible (limit, failures, open pull request or nothing to build)"))
                        continue
                    choice = self.preferred_provider(work, user_id)
                    tried.add(key)
                    # Studio #217: Curtis's own pick stays as he set it; only Dieter's pick is written (and undone).
                    mine = not self.pinned_lane(r["id"])
                    if mine:
                        self._set_report_lane(r["id"], choice)
                    began = bool(start_report(r["id"]))
                    if not began and mine:
                        self._set_report_lane(r["id"], "")
                    if began:
                        break
                if not began:
                    for p in projects:
                        key = ("project", p["id"])
                        if key in tried:
                            continue
                        if p.get("action_id") and self._conn().execute(
                                "SELECT 1 FROM studio_step_links l JOIN task_steps s ON s.id=l.step_id "
                                "WHERE l.user_id=? AND s.action_id=?", (user_id, p["action_id"])).fetchone():
                            self.why_not.append(f"project {p['id']}: linked step waits for a manual start")
                            continue
                        if p["id"] in busy_projects or (p.get("repo") or "").lower() in busy_repos:
                            self.why_not.append(f"project {p['id']}: it or its repo already has a build")
                            continue
                        if not self._someone_can_run(
                                {"project_id": p["id"], "user_id": user_id, "automatic": True}, user_id):
                            self.why_not.append(f"project {p['id']}: needs something no available runner has")
                            continue
                        reason = self.project_wait_reason(p["id"])
                        if reason:
                            self.why_not.append(f"project {p['id']}: {reason}")
                            continue
                        tried.add(key)
                        began = bool(start_project(p["id"], p["name"], p.get("note") or ""))
                        if began:
                            break
                if not began:
                    break
                started += 1
        finally:
            reset_current_user_id(token)
        return started

    # --- Chaining: a merged step starts the report's next one (docs/answer_restarts_plan.md, step 5) ---

    CHAIN_PER_DAY = 8  # successful multi-phase reports may keep flowing; total report ceiling still applies
    AGENT_NO_PROGRESS_CAP = 3

    def chain_sweep(self, user_id, next_step, paused=None):
        """Start explicit agent-owned report follow-ups, after the current pull request merges when it has one.

        next_step(build) applies the normal report gates and queues the build. Each reply is handled once. The daily
        cap prevents empty agent loops; paused(build) may surface the one deduplicated To do for that report.
        """
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(user_id)
        started = 0
        try:
            rows = self._conn().execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id = ? AND report_id IS NOT NULL AND status = 'replied' "
                "AND chain_done = 0 AND (pull_request IS NOT NULL OR next_owner = 'agent') "
                "AND updated_at > ? ORDER BY id",
                (user_id, time.time() - 3 * 86400)).fetchall()
            for build in (dict(r) for r in rows):
                if build.get("pull_request"):
                    state = self._pr_for_build(build)
                    if state == "open" or state is None:
                        continue  # not decided yet
                    if state != "merged":
                        self._set(build["id"], chain_done=1)
                        continue
                elif build.get("next_owner") != "agent":
                    self._set(build["id"], chain_done=1)
                    continue
                if self.chain_pause_reason(build["report_id"]):
                    if paused:
                        paused(build)
                    self._set(build["id"], chain_done=1)
                    continue
                try:
                    if next_step(build):
                        started += 1
                    # A merged PR can be visible before its deployed regression-disposition file is.
                    # Mark the sweep complete only after the callback succeeds, so that transient
                    # completion failures are retried by the next sweep.
                    self._set(build["id"], chain_done=1)
                except Exception as exc:
                    try:
                        from core import errors

                        errors.record("chain next step", exc)
                    except Exception:
                        pass
        finally:
            reset_current_user_id(token)
        return started

    def _pr_for_build(self, build):
        try:
            return self.pr_state({"pull_request": build["pull_request"], "branch": "", "repo": build.get("repo") or ""})
        except Exception:
            return None

    def chain_paused(self, report_id):
        """Whether an automatic report follow-up reached either safety cap."""
        return bool(self.chain_pause_reason(report_id))

    def chain_pause_reason(self, report_id):
        """Why automatic follow-ups are paused, or an empty string.

        A merged pull request is concrete progress and resets the short no-progress streak. The daily ceiling remains
        a backstop for reports making progress through many small phases.
        """
        row = self._conn().execute("SELECT count(*) AS n FROM dieter_chat_builds WHERE report_id = ? AND chained = 1 "
                                   "AND created_at > ?", (int(report_id), time.time() - 86400)).fetchone()
        if row["n"] >= self.CHAIN_PER_DAY:
            return f"{self.CHAIN_PER_DAY} automatic follow-ups in 24 hours"
        recent = self._conn().execute(
            "SELECT pull_request, next_owner FROM dieter_chat_builds WHERE report_id = ? AND status = 'replied' "
            "ORDER BY id DESC LIMIT ?", (int(report_id), self.AGENT_NO_PROGRESS_CAP)).fetchall()
        if len(recent) == self.AGENT_NO_PROGRESS_CAP and all(
                not r["pull_request"] and r["next_owner"] == "agent" for r in recent):
            return f"{self.AGENT_NO_PROGRESS_CAP} agent follow-ups ended without a pull request"
        return ""

    def active(self, chat_id):
        rows = self._conn().execute(
            "SELECT id, status, pull_request, run_url, created_at FROM dieter_chat_builds WHERE chat_id = ? AND "
            "status IN ('starting', 'working') AND updated_at > ? ORDER BY id", (int(chat_id), time.time() - STALE_SECONDS))
        return [dict(r) for r in rows.fetchall()]

    def stale(self, chat_id):
        """Builds Dieter still has as working but that never called back in STALE_SECONDS. They count as running
        for Stop (so he can clear them) but not for anything that waits on a build."""
        rows = self._conn().execute(
            "SELECT id FROM dieter_chat_builds WHERE chat_id = ? AND status IN ('starting', 'working') "
            "AND updated_at <= ? ORDER BY id", (int(chat_id), time.time() - STALE_SECONDS))
        return [r["id"] for r in rows.fetchall()]

    def stop_unresponsive(self, user_id):
        """Safety net: close builds whose runner has sent no heartbeat for ten minutes. Codex builds are taken back
        (revoke_stale_codex), so their worker can't carry on later."""
        stopped = self.revoke_stale_codex(user_id)
        if stopped:
            try:
                self.drain(user_id)  # their slots are free again
            except Exception:
                pass
        rows = self._conn().execute(
            "SELECT id FROM dieter_chat_builds WHERE user_id = ? AND status IN ('starting', 'working') "
            "AND updated_at <= ? ORDER BY id", (int(user_id), time.time() - STALE_SECONDS)).fetchall()
        for row in rows:
            build, _ = self.stop(row["id"], source="Heartbeat timeout", actor="Dieter")
            if build:
                stopped.append(build["id"])
        return stopped

    def running(self, user_id):
        """Every build of his still going, newest first, with its conversation's title (the Now screen)."""
        self.chats._conn()  # the conversations table (the join below) exists even before the first chat
        rows = self._conn().execute(
            "SELECT b.id, b.chat_id, b.status, b.model, b.builder_lane, b.pull_request, b.run_url, b.created_at, "
            "b.request, b.progress, "
            "b.project_id, b.report_id, c.title "
            "FROM dieter_chat_builds b LEFT JOIN dieter_chats c ON c.id = b.chat_id "
            "WHERE b.user_id = ? AND b.status IN ('starting', 'working') AND b.updated_at > ? ORDER BY b.id DESC",
            (user_id, time.time() - STALE_SECONDS))
        found = [dict(r) for r in rows.fetchall()]
        for b in found:
            try:
                held = self.claims.claims(b["id"])
                b["claims"] = claims_module.summary(held) if held else ""
            except Exception:
                b["claims"] = ""
            phase = self.plan_progress(b.get("report_id"))
            if phase["total"]:
                b["phase_progress"] = phase
                b["phase_summary"] = f"{phase['completed']} of {phase['total']} phases completed in this build"
        return found

    def done_today(self, user_id):
        """Builds finished since midnight in Dieter's home time zone, newest first."""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        start = datetime.now(ZoneInfo(PICKER_ZONE)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        rows = self._conn().execute(
            "SELECT b.chat_id, b.model, b.pull_request, c.title FROM dieter_chat_builds b "
            "LEFT JOIN dieter_chats c ON c.id = b.chat_id "
            "WHERE b.user_id = ? AND b.status = 'replied' AND b.created_at >= ? ORDER BY b.id DESC LIMIT 8",
            (user_id, start))
        return [dict(r) for r in rows.fetchall()]

    def timeline(self, user_id, since=None, now=None):
        """Build bars for Studio's Now timeline, including useful outcomes for older runs."""
        now = float(now or time.time())
        since = float(since or now - 7 * 86400)
        self.chats._conn()
        rows = self._conn().execute(
            "SELECT b.id, b.chat_id, b.model, b.builder_lane, b.claimed_by_worker, b.runner_model, "
            "b.status, b.created_at, b.updated_at, b.progress_at, b.lease_until, b.pull_request, "
            "(SELECT started_at FROM dieter_build_executions e WHERE e.build_id=b.id ORDER BY e.id DESC LIMIT 1) execution_started_at, "
            "(SELECT ended_at FROM dieter_build_executions e WHERE e.build_id=b.id ORDER BY e.id DESC LIMIT 1) execution_ended_at, "
            "(SELECT worker_id FROM dieter_build_executions e WHERE e.build_id=b.id ORDER BY e.id DESC LIMIT 1) execution_worker_id, "
            "b.github_pr, b.github_pr_state, b.github_merge_sha, "
            "b.failure_reason, b.failure_phase, b.failure_exception_type, b.failure_evidence_excerpt, "
            "b.recovery_disposition, b.recovery_note, "
            "b.started_at, b.finished_at, b.stop_source, b.stopped_by, b.stopped_at, "
            "b.report_id, b.project_id, b.progress, b.question, b.nothing_built, b.outcome, b.report_state, "
            "b.report_done_after_merge, c.title FROM dieter_chat_builds b "
            "LEFT JOIN dieter_chats c ON c.id = b.chat_id WHERE b.user_id = ? AND b.created_at >= ? "
            "ORDER BY b.created_at", (int(user_id), since)).fetchall()

        token_fields = ("input_tokens", "cached_input_tokens", "cache_write_tokens",
                        "output_tokens", "reasoning_tokens")
        empty_tokens = {name: None for name in token_fields}

        def released(row):
            # A builder that claimed the build and gave it back unchanged (duet_release) leaves a "Released:" line.
            try:
                lines = json.loads(row.get("progress") or "[]")
            except ValueError:
                return False
            return any(str((line or {}).get("line") or "").startswith("Released:")
                       for line in lines if isinstance(line, dict))

        def achieved(row):
            outcome = (row.get("outcome") or "").lower().replace("-", "_")
            if row["status"] == "superseded":
                return "released"
            if row["recovery_note"] and row["github_pr_state"] == "merged":
                return "shipped"
            if row["status"] == "failed":
                return "released" if released(row) else "failed"
            if outcome in {"shipped", "merged", "finished"}:
                return "shipped"
            if outcome in {"checked", "checked_closed", "closed", "verified"}:
                return "checked"
            if outcome in {"asked", "needs_curtis"} or row.get("question"):
                return "asked"
            if outcome in EMPTY_OUTCOMES or row.get("nothing_built"):
                return "empty"
            if row.get("pull_request") or re.search(r"\b(?:merged|pull request|PR)\s*#?\d+", row.get("progress") or "", re.I):
                return "shipped"
            if row.get("report_state") == "done" or row.get("report_done_after_merge"):
                return "checked"
            return "checked" if row["status"] == "replied" else "running"

        # One build can be reclaimed by another slot. Each durable lease becomes its own bar.
        expanded_rows = []
        attempts_by_build = {}
        build_ids = [int(raw["id"]) for raw in rows]
        for start in range(0, len(build_ids), 500):  # one query per 500 builds, well under SQLite's variable limit
            chunk = build_ids[start:start + 500]
            for attempt_row in self._conn().execute(
                    "SELECT id,build_id,worker_id,provider,started_at,ended_at,requested_model,observed_model "
                    "FROM dieter_build_executions "
                    f"WHERE build_id IN ({','.join('?' * len(chunk))}) ORDER BY id", chunk).fetchall():
                attempts_by_build.setdefault(int(attempt_row["build_id"]), []).append(attempt_row)
        for raw in rows:
            original = dict(raw)
            attempts = attempts_by_build.get(int(original["id"]), [])
            if not attempts:
                expanded_rows.append(original)
                continue
            for attempt_row in attempts:
                item = dict(original)
                if attempt_row["id"] != attempts[-1]["id"]:
                    item.update(stop_source="", stopped_by="", stopped_at=None)
                    if attempts[-1]["provider"] == lanes.ANTIGRAVITY:
                        item["runner_model"] = ""  # Never attribute its model to an earlier lane.
                item.update(execution_id=attempt_row["id"], execution_worker_id=attempt_row["worker_id"],
                            execution_provider=attempt_row["provider"] or "",
                            execution_started_at=attempt_row["started_at"], execution_ended_at=attempt_row["ended_at"],
                            execution_count=len(attempts))
                if attempt_row["provider"] == lanes.ANTIGRAVITY:
                    requested = attempt_row["requested_model"]
                    item["requested_model"] = requested or ""
                    item["runner_model"] = attempt_row["observed_model"] or (
                        f"{requested} (configured)" if requested and not attempt_row["ended_at"] else "not reported")
                expanded_rows.append(item)

        builds = []
        for raw in expanded_rows:
            row = dict(raw)
            last_confirmed = row.get("progress_at") or row.get("updated_at") or row["created_at"]
            # New runs use the durable lease interval. Old rows have no provable start, so they remain an explicit
            # one-second historical marker instead of filling queued, paused or review time as execution.
            start = row.get("execution_started_at") or last_confirmed
            end = row.get("execution_ended_at")
            if end is None:
                end = min(now, last_confirmed) if row.get("execution_started_at") else start
            if (row.get("outcome") == LEASE_LOST and row.get("lease_until")
                    and row["lease_until"] < end):
                end = row["lease_until"]
            claimed = bool(row.get("claimed_by_worker")) or row["status"] in ("working", "replied", "failed")
            exec_provider = row.get("execution_provider") or ""
            if (exec_provider or row.get("builder_lane")) == lanes.DEEPSEEK:
                builder = lanes.DEEPSEEK
            elif exec_provider == lanes.ANTIGRAVITY or (not exec_provider and row.get("builder_lane") == lanes.ANTIGRAVITY):
                builder = lanes.ANTIGRAVITY
            elif exec_provider == lanes.CODEX or (not exec_provider and claimed and row["model"] == "codex"):
                builder = "codex"
            elif exec_provider == lanes.CLAUDE_DUET:
                builder = "claude_duet"
            else:
                builder = "claude_duet" if row.get("builder_lane") == "claude_duet" else (
                    "codex" if row["model"] == "codex" else "claude_code")
            lane_key, lane_name = builder, {
                "claude_duet": "Claude Duet", "claude_code": "Claude Code",
                "codex": "Codex (slot unknown)", lanes.ANTIGRAVITY: "Antigravity", lanes.DEEPSEEK: "DeepSeek",
            }[builder]
            worker_match = SLOT_ID.match(str(row.get("execution_worker_id") or row.get("claimed_by_worker") or "")) if builder == "codex" else None
            if worker_match and int(worker_match.group(2)) >= 1:
                machine, slot = worker_match.group(1), int(worker_match.group(2))
                lane_key = f"codex:{machine}:slot-{slot}"
                lane_name = f"Codex · {machine} · slot {slot}"
            builds.append({"id": (f"{row['id']}:{row['execution_id']}" if row.get("execution_count", 0) > 1
                                  else row["id"]),
                           "build_id": row["id"], "chat_id": row["chat_id"], "builder": builder,
                           "lane_key": lane_key, "lane_name": lane_name,
                           "runner": builder if builder in ("codex", lanes.ANTIGRAVITY, lanes.DEEPSEEK) else "claude",
                           "runner_model": row.get("runner_model") or "not reported",
                           "requested_model": row.get("requested_model") or "",
                           "start": start, "end": max(end, start + 1),
                           "running": bool(row.get("execution_started_at") and not row.get("execution_ended_at")
                                           and row["status"] in ("starting", "working")), "outcome": achieved(row),
                           "report_id": row["report_id"], "project_id": row["project_id"],
                           "pull_request": row["github_pr"] or row["pull_request"],
                           "pull_request_state": row["github_pr_state"] or "not checked",
                           "stop_source": row["stop_source"], "stopped_by": row["stopped_by"],
                           "stopped_at": row["stopped_at"],
                           "recovery_note": row["recovery_note"],
                           "failure_reason": "" if row["recovery_note"] else (
                               row.get("failure_reason") or ("unknown" if row["status"] == "failed" else "")),
                           "failure_phase": row.get("failure_phase") or "",
                           **failure_details(row),
                           "recovery_disposition": row.get("recovery_disposition") or "none",
                           "duration_seconds": max(0, (row.get("finished_at") or end) -
                                                   (row.get("started_at") or start)),
                           "merge_commit": row["github_merge_sha"] or "", "title": row["title"] or "Chat",
                           "url": f"/chat/{row['chat_id']}", "token_usage": dict(empty_tokens),
                           "usage_sessions": []})
        markers = [{"kind": "merge", "time": r["updated_at"], "pull_request": r["pull_request"],
                    "build_id": r["build_id"]}
                   for r in (dict(x) for x in self._conn().execute(
                       "SELECT w.pull_request, w.updated_at, "
                       "(SELECT MAX(b.id) FROM dieter_chat_builds b WHERE b.work_id = w.id) AS build_id "
                       "FROM dieter_build_work w WHERE w.user_id = ? AND w.state = 'merged' "
                       "AND w.updated_at >= ? AND w.pull_request IS NOT NULL ORDER BY w.updated_at",
                       (int(user_id), since)))]
        known_prs = {int(b["pull_request"]) for b in builds if b.get("pull_request")}
        external_rows = self._conn().execute(
            "SELECT pull_request, builder_lane, title, state, merge_sha, url, started_at, ended_at, updated_at "
            "FROM dieter_external_prs WHERE user_id = ? AND COALESCE(NULLIF(ended_at, 0), started_at, updated_at) >= ? "
            "ORDER BY started_at, pull_request",
            (int(user_id), since)).fetchall()
        for ext in external_rows:
            pr_num = int(ext["pull_request"])
            if pr_num in known_prs:
                continue
            lane = ext["builder_lane"]
            builder = "claude_code" if lane == lanes.CLAUDE else lane
            lane_name = {
                "claude_duet": "Claude Duet",
                "claude_code": "Claude Code",
                "codex": "Codex (chat PR)",
                lanes.ANTIGRAVITY: "Antigravity", lanes.DEEPSEEK: "DeepSeek",
            }.get(builder, lanes.label(lane))
            start = float(ext["started_at"] or ext["ended_at"] or ext["updated_at"] or now)
            state = ext["state"] or "open"
            raw_end = float(ext["ended_at"] or (now if state == "open" else start))
            end = max(raw_end, start + 1)
            bar_id = f"pr-{pr_num}"
            outcome = "shipped" if state == "merged" else ("running" if state == "open" else "checked")
            builds.append({
                "id": bar_id, "build_id": bar_id, "chat_id": None, "builder": builder,
                "lane_key": builder, "lane_name": lane_name,
                "runner": builder if builder in ("codex", lanes.ANTIGRAVITY, lanes.DEEPSEEK) else "claude",
                "runner_model": "external PR",
                "start": start, "end": end, "running": state == "open", "outcome": outcome,
                "report_id": None, "project_id": None,
                "pull_request": pr_num, "pull_request_state": state,
                "failure_reason": "", "failure_phase": "", "failure_exception_type": "", "failure_evidence_excerpt": "",
                "recovery_disposition": "none",
                "duration_seconds": max(0, end - start),
                "merge_commit": ext["merge_sha"] or "",
                "title": ext["title"] or f"PR #{pr_num}",
                "url": ext["url"] or f"https://github.com/{REPO}/pull/{pr_num}",
                "token_usage": dict(empty_tokens), "usage_sessions": [],
            })
            if state == "merged":
                markers.append({"kind": "merge", "time": min(end, max(start, raw_end)),
                                "pull_request": pr_num, "build_id": bar_id})
        reports = {}
        for build in builds:
            if not build["report_id"]:
                continue
            summary = reports.setdefault(str(build["report_id"]), {name: None for name in token_fields})
            for name, value in build["token_usage"].items():
                if value is not None:
                    summary[name] = (summary[name] or 0) + value
        active_lanes = []
        for machine in self.codex_slots(user_id):
            for slot in machine["slots"]:
                if slot["slot"] <= machine["capacity"]:
                    active_lanes.append({"key": f"codex:{machine['machine']}:slot-{slot['slot']}",
                                         "name": f"Codex · {machine['machine']} · slot {slot['slot']}"})
        return {"now": now, "since": since, "builds": builds, "markers": markers,
                "active_lanes": active_lanes,
                "report_token_usage": reports}

    def latest(self, chat_id):
        """This conversation's newest build, with its status in words (a run that never called back: didn't finish)."""
        row = self._conn().execute(
            "SELECT id, status, model, builder_lane, lease_until, pull_request, run_url, created_at, updated_at, recovery_note "
            "FROM dieter_chat_builds WHERE chat_id = ? "
            "ORDER BY id DESC LIMIT 1", (int(chat_id),)).fetchone()
        if not row:
            return None
        build = dict(row)
        if build["status"] in ("starting", "working") and build["updated_at"] <= time.time() - STALE_SECONDS:
            build["status"] = "failed"
        build["running"] = build["status"] in ("starting", "working")
        build["lease_active"] = bool(build.get("builder_lane") == "claude_duet"
                                     and float(build.get("lease_until") or 0) > time.time())
        build["label"] = build_label(build)
        return build

    def _antigravity_reviews(self, build, pulls):
        """Negative review constraints only. Never grant or cache approval for a PR head."""
        if not pulls:
            return []
        rows = self._conn().execute(
            "SELECT COALESCE(NULLIF(b.github_pr,0),b.pull_request,w.pull_request) AS pr, "
            "COALESCE(NULLIF(e.provider,''),b.builder_lane) AS lane,e.observed_model "
            "FROM dieter_chat_builds b LEFT JOIN dieter_build_executions e ON e.build_id=b.id "
            "LEFT JOIN dieter_build_work w ON w.id=b.work_id AND w.user_id=b.user_id "
            "WHERE b.user_id=? AND COALESCE(NULLIF(b.repo,''),?)=? AND b.id!=? "
            f"AND COALESCE(NULLIF(b.github_pr,0),b.pull_request,w.pull_request) IN ({','.join('?' * len(pulls))})",
            (build["user_id"], REPO, build.get("repo") or REPO, build["id"], *pulls))
        attempts = {}
        for row in rows:
            attempts.setdefault(row["pr"], []).append((row["lane"], row["observed_model"]))
        return [lanes.antigravity_review_limits(pr, entries) for pr, entries in sorted(attempts.items())
                if any(lane == lanes.ANTIGRAVITY for lane, _ in entries)]

    def for_run(self, build_id):
        """What the workflow reads (it has checked DIETER_BUILD_TOKEN): the request and the conversation so far,
        without anything sent while restricted memories were unlocked."""
        build = self._row(build_id)
        if not build:
            return None
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(build["user_id"])
        try:
            if build.get("private_step_id") or build.get("step_key"):
                from . import project_steps

                checked = project_steps.verified(self, build)
                if not checked or not build["claimed_by_worker"] or build["status"] not in ("starting", "working"):
                    return None
                item = checked[0]
                return {"instructions": FOLLOW_UP_NOTE, "build_id": build["id"], "request": build["request"],
                        "chat_title": item["name"], "conversation": [], "earlier_builds": [],
                        "project": {"id": item["project_id"], "name": item["name"],
                                    "open_actions": [item["action"]], "latest_notes": [],
                                    "selected_step": {"action_id": item["id"], "action": item["action"],
                                                      "step_id": item["step_id"], "step": item["step"]}}}
            chat = self.chats.chat(build["chat_id"])
            messages = [m for m in self.chats.messages(build["chat_id"]) if not m["private"]]
            earlier = self._conn().execute(
                "SELECT id, request, status, COALESCE(NULLIF(github_pr,0),pull_request) AS pull_request "
                "FROM dieter_chat_builds WHERE chat_id = ? AND id < ? "
                "ORDER BY id DESC LIMIT 10", (build["chat_id"], build["id"])).fetchall()
            project = self._project_data(build["project_id"]) if build.get("project_id") else None
        finally:
            reset_current_user_id(token)
        work = self._work(build["work_id"]) if build.get("work_id") else None
        data = {"instructions": FOLLOW_UP_NOTE, "build_id": build["id"], "request": build["request"], "chat_title": chat["title"],
                "conversation": [{"role": m["role"], "text": m["text"]} for m in messages[-CONTEXT_MESSAGES:]],
                "earlier_builds": [dict(r) for r in earlier]}
        if build.get("report_id"):
            progress = self.plan_progress(build["report_id"])
            if progress["total"]:
                data["plan_progress"] = progress
            try:
                deferred = self._conn().execute(
                    "SELECT id, action, note, created_at FROM studio_deferred_notes "
                    "WHERE report_id = ? AND delivered_build_id = ? ORDER BY id",
                    (build["report_id"], build["id"])).fetchall()
                if deferred:
                    data["deferred_notes"] = [dict(row) for row in deferred]
            except Exception:
                pass  # old databases initialize the additive Studio table on first Store use
            prior = self._conn().execute(
                "SELECT 1 FROM dieter_chat_builds WHERE report_id = ? AND id < ? LIMIT 1",
                (build["report_id"], build["id"])).fetchone()
            if not prior:
                active = ("open", "triaged", "sent", "in_progress", "needs_session", "waiting", "watching",
                          "ready_for_review")
                marks = ",".join("?" for _ in active)
                rows = self._conn().execute(
                    f"SELECT id, title, status, area, raw_feedback, reporter_name FROM app_feedback_reports "
                    f"WHERE user_id = ? AND id != ? AND COALESCE(status, 'open') IN ({marks}) "
                    "ORDER BY id",
                    (build["user_id"], build["report_id"], *active)).fetchall()
                data["open_reports"] = [{
                    "id": r["id"], "title": r["title"], "status": r["status"] or "open", "area": r["area"] or "",
                    "summary": " ".join(str(r["raw_feedback"] or "").split())[:300],
                    "filed_by_curtis": str(r["reporter_name"] or "").strip().lower() == "curtis",
                } for r in rows]
        if project:
            data["project"] = project
        if build.get("repo"):
            data["repo"] = build["repo"]  # the repository this run is in (the project's own, not Dieter's)
        if work:  # continue this branch and pull request
            data["work"] = {"branch": work["branch"], "pull_request": work["pull_request"], "notes": work["notes"],
                            "continue": True}
        else:  # new work; the last piece (merged or not) says what "it" refers to
            origin, origin_id = ("project", build["project_id"]) if build.get("project_id") else ("chat", build["chat_id"])
            row = self._conn().execute(
                "SELECT branch, pull_request, state, notes FROM dieter_build_work WHERE origin = ? AND "
                "origin_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (origin, origin_id, build["user_id"])).fetchone()
            if row:
                data["last_work"] = dict(row)
        related = [*data["earlier_builds"], data.get("work", {}), data.get("last_work", {})]
        pulls = {entry["pull_request"] for entry in related if entry.get("pull_request")}
        limits = self._antigravity_reviews(build, pulls)
        if limits:
            data["independent_review_limits"] = limits
            data["instructions"] += (
                " For any required independent review of these pull requests, follow independent_review_limits. "
                "Exclude the listed lanes and model companies. If identity_unknown is true, withhold clearance. "
                "Verify all builders and the exact current commit again after each push. These limits grant no approval.")
        return data

    def _project_data(self, project_id):
        """The project as Claude reads it: what it is, its open actions and latest notes (his user must be current)."""
        row = self.db.get_project_by_id(int(project_id))
        if not row:
            return None
        project = dict(row)
        notes = sorted((dict(n) for n in self.db.get_notes(project["id"])),
                       key=lambda n: (str(n.get("created_at") or ""), n.get("id") or 0), reverse=True)[:8]
        return {"id": project["id"], "name": project.get("name"), "description": str(project.get("description") or "")[:1500],
                "open_actions": [str(dict(a).get("action") or "")[:300]
                                 for a in self.db.get_open_recommended_actions(project["id"])][:15],
                "latest_notes": [str(n.get("content") or "")[:800] for n in notes]}

    def _save_work(self, build, branch, pull_request, notes):
        """After a run: remember its branch, pull request and "where I left off" as the work follow-ups continue."""
        branch = str(branch or "").strip()
        if branch and not BRANCH_OK.match(branch):
            branch = ""
        notes = str(notes or "").strip()[:2000]
        if not (branch or pull_request):
            return
        conn = self._conn()
        now = time.time()
        if build.get("work_id"):
            work_id = build["work_id"]
            conn.execute("UPDATE dieter_build_work SET branch = COALESCE(NULLIF(?, ''), branch), "
                         "pull_request = COALESCE(?, pull_request), notes = CASE WHEN ? != '' THEN ? ELSE notes END, "
                         "updated_at = ? WHERE id = ?", (branch, pull_request, notes, notes, now, work_id))
        else:
            origin, origin_id = ("project", build["project_id"]) if build.get("project_id") else ("chat", build["chat_id"])
            cur = conn.execute("INSERT INTO dieter_build_work (user_id, origin, origin_id, branch, pull_request, notes, "
                               "created_at, updated_at, repo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (build["user_id"], origin, origin_id, branch, pull_request, notes, now, now,
                                self._project_pr_repo(build)))
            work_id = cur.lastrowid
            conn.execute("UPDATE dieter_chat_builds SET work_id = ? WHERE id = ?", (work_id, build["id"]))
        self.db._commit()
        self._refresh(self._work(work_id))

    def add_progress(self, build_id, line):
        """One short line on what Claude is deciding (docs/build_followups_plan.md, part 3). Keeps the last 30, at
        most one every 5 seconds. Returns whether it was kept."""
        line = " ".join(str(line or "").split())[:200]
        build = self._row(build_id)
        if not line or not build:
            return False
        try:
            lines = json.loads(build.get("progress") or "[]")
        except ValueError:
            lines = []
        now = time.time()
        if not line.startswith("Released:"):  # a release reason names other work, never this build's own pull request
            self._note_pull_request(build, pr_in_text(line))  # even when the line itself is too soon to keep
        if lines and now - lines[-1]["at"] < PROGRESS_GAP:
            return False
        lines.append({"at": now, "line": line})
        self._set(build_id, progress=json.dumps(lines[-PROGRESS_KEEP:]), progress_at=now, narration_at=now)
        return True

    def _note_pull_request(self, build, number):
        """A running build opened its pull request: show it on the build from now on, not only once the run
        finishes (Studio #197). Never replaces a number the runner sent itself."""
        if not number or not build or build.get("pull_request") or build.get("status") not in ("starting", "working"):
            return False
        conn = self._conn()
        conn.execute("UPDATE dieter_chat_builds SET pull_request = ? WHERE id = ? AND pull_request IS NULL",
                     (int(number), int(build["id"])))
        if build.get("work_id"):
            conn.execute("UPDATE dieter_build_work SET pull_request = ? WHERE id = ? AND pull_request IS NULL",
                         (int(number), int(build["work_id"])))
        self.db._commit()
        build["pull_request"] = int(number)
        return True

    def match_open_pulls(self, user_id, pulls):
        """Running builds that haven't named their pull request yet get the open one on their own branch
        (chat-<build id>-...), so every lane shows it while its checks run (Studio #197)."""
        heads = {}
        for pull in pulls or []:
            found = re.match(r"chat-(\d+)-", str(pull.get("branch") or ""))
            if found and pull.get("number"):
                heads.setdefault(int(found.group(1)), int(pull["number"]))
        if not heads:
            return 0
        rows = self._conn().execute(
            "SELECT * FROM dieter_chat_builds WHERE user_id = ? AND status IN ('starting', 'working') "
            "AND pull_request IS NULL", (int(user_id),)).fetchall()
        return sum(1 for row in rows if self._note_pull_request(dict(row), heads.get(int(row["id"]))))

    @staticmethod
    def _recover_merged(conn, user_id, build_id=None):
        """Correct the result without rewriting attempt diagnostics, timestamps or starting old follow-ups."""
        return conn.execute(
            "UPDATE dieter_chat_builds SET status='replied', recovery_disposition='completed_elsewhere', "
            "recovery_note='Pull request #' || github_pr || ' merged.', "
            "chain_done=1 WHERE user_id=? AND status IN ('failed','stopped','superseded') "
            "AND github_pr_state='merged' AND github_pr > 0 AND COALESCE(repo,'')='' "
            "AND (pull_request IS NULL OR pull_request=github_pr) AND (? IS NULL OR id=?)",
            (user_id, build_id, build_id)).rowcount

    @staticmethod
    def _recover_restarts(conn, user_id, chat_id=None):
        """Link only an actual subsequent execution. A retry alone is not evidence of interruption."""
        candidates = conn.execute(
            "SELECT id,chat_id,report_id,project_id,repo,request,restart_evidence,finished_at,updated_at "
            "FROM dieter_chat_builds WHERE user_id=? AND model='codex' AND plan_limit=0 "
            "AND (status='failed' OR (status='stopped' AND outcome=?)) "
            "AND (restart_evidence!='' OR (failure_reason='unknown' AND failure_phase='agent')) "
            "AND (? IS NULL OR chat_id=?)", (user_id, LEASE_LOST, chat_id, chat_id)).fetchall()
        if not candidates:
            return 0

        # Older workers left no restart marker when two local agent sessions vanished together.
        # Require silent, simultaneous exits on different slots of one machine and an immediate retry.
        silent = conn.execute(
            "SELECT id, claimed_by_worker, failure_observed_at FROM dieter_chat_builds "
            "WHERE user_id=? AND model='codex' AND failure_reason='unknown' AND failure_phase='agent' "
            "AND failure_observed_at>0 AND failure_exit_code IS NULL AND failure_exception_type='' "
            "AND failure_evidence_excerpt='' AND plan_limit=0 ORDER BY failure_observed_at", (user_id,))
        paired, previous = set(), {}
        for row in silent:
            worker = row["claimed_by_worker"]
            if not SLOT_ID.match(worker or ""):
                continue
            machine, slot = slot_identity(worker)
            other = previous.get(machine)
            if other and other[0] != slot and row["failure_observed_at"] - other[1] <= 1:
                paired.update((row["id"], other[2]))
            previous[machine] = (slot, row["failure_observed_at"], row["id"])

        changed = 0
        for old in candidates:
            confirmed = bool(old["restart_evidence"])
            if not confirmed and old["id"] not in paired:
                continue
            retry = conn.execute(
                "SELECT b.id,b.report_id,b.project_id,b.repo,b.request,e.started_at "
                "FROM dieter_chat_builds b JOIN dieter_build_executions e ON e.build_id=b.id "
                "WHERE b.user_id=? AND b.chat_id=? AND b.id>? ORDER BY b.id,e.id LIMIT 1",
                (user_id, old["chat_id"], old["id"])).fetchone()
            if not retry or any(old[k] != retry[k] for k in ("report_id", "project_id", "repo")):
                continue
            if not old["report_id"] and old["request"] != retry["request"]:
                continue
            delay = retry["started_at"] - (old["finished_at"] or old["updated_at"] or 0)
            if not 0 <= delay <= (86400 if confirmed else 60):
                continue
            note = f"Restarted, retried as build {retry['id']}."
            changed += conn.execute(
                "UPDATE dieter_chat_builds SET status='superseded', recovery_disposition='superseded', "
                "recovery_note=? WHERE id=? AND status IN ('failed','stopped')", (note, old["id"])).rowcount
        return changed

    def sync_github_pulls(self, user_id, pulls, since=None):
        """GitHub is the source of truth for a build's pull request (Studio #215): its number, whether it is open,
        merged or closed, and the merge commit. A build's own branch (chat-<id>-...) finds it even when no note
        names it; a number already stored is looked up by number. Text in notes stays a hint. Returns rows changed."""
        by_branch, by_number = {}, {}
        for pull in pulls or []:
            if not pull.get("number"):
                continue
            by_number[int(pull["number"])] = pull
            found = re.match(r"chat-(\d+)-", str(pull.get("branch") or ""))
            if found:
                by_branch.setdefault(int(found.group(1)), pull)
        conn = self._conn()
        now = time.time()
        rows = conn.execute("SELECT id, pull_request, work_id, github_pr, github_pr_state, github_merge_sha, "
                            "builder_lane FROM dieter_chat_builds WHERE user_id = ? AND "
                            "COALESCE(repo,'')='' AND created_at >= ?", (int(user_id), since or now - 7 * 86400)).fetchall()
        work_prs = {r["id"]: int(r["pull_request"] or 0) for r in conn.execute(
            "SELECT id, pull_request FROM dieter_build_work WHERE user_id = ?", (int(user_id),)).fetchall()}
        changed = 0
        for row in rows:
            pull = by_branch.get(int(row["id"])) or by_number.get(int(row["pull_request"] or 0))
            if not pull:
                continue
            number = int(pull["number"])
            state = pull.get("state") or ""
            merge_sha = pull.get("merge_sha") or ""
            builder_lane = pull.get("builder") or ""
            if (row["github_pr"] == number and (row["github_pr_state"] or "") == state
                    and (row["github_merge_sha"] or "") == merge_sha and row["pull_request"] == number
                    and (not builder_lane or row["builder_lane"] == builder_lane)
                    and (not row["work_id"] or work_prs.get(row["work_id"]) == number)):
                continue  # GitHub says what we already hold: no write, no commit (Studio #301)
            conn.execute("UPDATE dieter_chat_builds SET github_pr = ?, github_pr_state = ?, github_merge_sha = ?, "
                         "github_checked_at = ?, pull_request = ?, builder_lane = CASE WHEN ? != '' THEN ? "
                         "ELSE builder_lane END WHERE id = ?",
                         (number, state, merge_sha, now, number, builder_lane, builder_lane, row["id"]))
            if row["work_id"]:
                conn.execute("UPDATE dieter_build_work SET pull_request = ? WHERE id = ? AND "
                             "COALESCE(pull_request, 0) != ?", (number, row["work_id"], number))
            changed += 1
        changed += self._recover_merged(conn, user_id)
        changed += self._recover_restarts(conn, user_id)
        changed += self._sync_external_prs(user_id, pulls, since or now - 7 * 86400, now)
        changed += self._close_ended_work(user_id, by_number)
        changed += conn.execute(
            "UPDATE dieter_chat_builds SET failure_reason='unknown',failure_observed_at=COALESCE(updated_at,created_at),"
            "failure_phase='unknown',recovery_disposition=CASE WHEN github_pr_state='merged' "
            "THEN 'completed_elsewhere' ELSE 'intervention_required' END,"
            "started_at=COALESCE(created_at,0),finished_at=COALESCE(updated_at,created_at,0) "
            "WHERE user_id=? AND status IN ('failed','stopped') AND COALESCE(failure_reason,'')=''",
            (int(user_id),)).rowcount
        if changed:
            self.db._commit()
        merged = {n for n, pull in by_number.items() if pull.get("state") == "merged"}
        if merged and on_github_merges:
            on_github_merges(self.db, user_id, merged)
        return changed

    def _sync_external_prs(self, user_id, pulls, since, now):
        """Record standalone agent-attributed GitHub PRs that have no Studio build row so they show on Now's timeline."""
        conn = self._conn()
        owned = set()
        for row in conn.execute(
            "SELECT pull_request, github_pr FROM dieter_chat_builds WHERE user_id = ? "
            "AND (pull_request IS NOT NULL OR github_pr IS NOT NULL)", (int(user_id),)
        ).fetchall():
            if row["pull_request"]:
                owned.add(int(row["pull_request"]))
            if row["github_pr"]:
                owned.add(int(row["github_pr"]))
        existing = {
            int(r["pull_request"]): dict(r)
            for r in conn.execute(
                "SELECT pull_request, builder_lane, title, branch, state, merge_sha, url, started_at, ended_at "
                "FROM dieter_external_prs WHERE user_id = ?", (int(user_id),)
            ).fetchall()
        }
        changed = 0
        for pull in pulls or []:
            number = pull.get("number")
            if not number:
                continue
            number = int(number)
            if number in owned:
                if number in existing:
                    conn.execute("DELETE FROM dieter_external_prs WHERE user_id = ? AND pull_request = ?",
                                 (int(user_id), number))
                    changed += 1
                continue
            builder = str(pull.get("builder") or pull_request_builder(pull.get("branch"), pull.get("body")) or "")
            if builder not in lanes.LANES:
                continue
            state = str(pull.get("state") or "open")
            started_at = float(pull.get("created_at") or 0)
            ended_at = float(pull.get("ended_at") or 0)
            if not started_at:
                started_at = ended_at or now
            if state != "open" and not ended_at:
                ended_at = started_at
            effective = ended_at or started_at
            if effective < since and number not in existing:
                continue
            title = str(pull.get("title") or "")[:140]
            branch = str(pull.get("branch") or "")[:120]
            merge_sha = str(pull.get("merge_sha") or "")[:80]
            url = str(pull.get("url") or f"https://github.com/{REPO}/pull/{number}")[:240]
            prev = existing.get(number)
            if prev and (prev["builder_lane"] == builder and prev["state"] == state
                         and prev["merge_sha"] == merge_sha and prev["title"] == title
                         and prev["branch"] == branch and prev["url"] == url
                         and float(prev["started_at"] or 0) == started_at
                         and float(prev["ended_at"] or 0) == ended_at):
                continue
            conn.execute(
                "INSERT INTO dieter_external_prs "
                "(user_id, pull_request, builder_lane, title, branch, state, merge_sha, url, started_at, ended_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, pull_request) DO UPDATE SET "
                "builder_lane=excluded.builder_lane, title=excluded.title, branch=excluded.branch, "
                "state=excluded.state, merge_sha=excluded.merge_sha, url=excluded.url, "
                "started_at=excluded.started_at, ended_at=excluded.ended_at, updated_at=excluded.updated_at",
                (int(user_id), number, builder, title, branch, state, merge_sha, url, started_at, ended_at, now),
            )
            changed += 1
        return changed

    def _close_ended_work(self, user_id, by_number):
        """Open work whose pull request has ended is marked so, which releases its file claims (`_holders` keeps an
        ended build's claims only while its work is open). Without this, work stayed open until a new build was
        queued from the same origin, and its stale claims blocked unrelated builds.
        GitHub's current answer decides whenever it lists the pull request: merged or closed ends the work, open
        keeps it (a closed pull request can be reopened). Only when GitHub's list leaves the pull request out (or
        GitHub couldn't answer) does a build's recorded state count, and then only "merged", which can't be undone;
        a recorded "closed" may since have been reopened. Leaves updated_at alone, so the Now timeline's merge
        markers keep their times. Returns rows changed."""
        conn = self._conn()
        changed = 0
        for row in conn.execute("SELECT id, pull_request FROM dieter_build_work WHERE user_id = ? AND state = 'open' "
                                "AND pull_request IS NOT NULL", (int(user_id),)).fetchall():
            number = int(row["pull_request"])
            if number in by_number:
                state = str(by_number[number].get("state") or "")
            else:
                merged = conn.execute("SELECT 1 FROM dieter_chat_builds WHERE work_id = ? AND github_pr = ? AND "
                                      "github_pr_state = 'merged' LIMIT 1", (row["id"], number)).fetchone()
                state = "merged" if merged else ""
            if state in ("merged", "closed"):
                changed += conn.execute("UPDATE dieter_build_work SET state = ? WHERE id = ? AND state = 'open'",
                                        (state, row["id"])).rowcount
        return changed

    def backfill_pull_requests(self, user_id):
        """Builds and work that opened a pull request but never stored its number (Studio #197): take it from the
        build's progress lines, and a work row's from its builds or its notes. Leaves updated_at alone, so the
        Now timeline's bars and merge markers keep their times. Returns how many rows it filled."""
        conn = self._conn()
        filled = 0
        for row in conn.execute("SELECT id, progress FROM dieter_chat_builds WHERE user_id = ? AND "
                                "pull_request IS NULL AND COALESCE(progress, '') != ''", (int(user_id),)).fetchall():
            number = None
            for line in reversed(self.progress_lines(dict(row))):
                number = pr_in_text(line["line"], last=True)
                if number:
                    break
            if number:
                filled += conn.execute("UPDATE dieter_chat_builds SET pull_request = ? WHERE id = ? AND "
                                       "pull_request IS NULL", (number, row["id"])).rowcount
        for row in conn.execute("SELECT id, notes FROM dieter_build_work WHERE user_id = ? AND pull_request IS NULL",
                                (int(user_id),)).fetchall():
            build = conn.execute("SELECT pull_request FROM dieter_chat_builds WHERE work_id = ? AND "
                                 "pull_request IS NOT NULL ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
            number = build["pull_request"] if build else pr_in_text(row["notes"])
            if number:
                filled += conn.execute("UPDATE dieter_build_work SET pull_request = ? WHERE id = ? AND "
                                       "pull_request IS NULL", (int(number), row["id"])).rowcount
        if filled:
            self.db._commit()
        return filled

    def progress_lines(self, build):
        """The lines Claude posted, as [{at, line}] (oldest first)."""
        try:
            lines = json.loads((build or {}).get("progress") or "[]")
        except ValueError:
            return []
        return [l for l in lines if isinstance(l, dict) and l.get("line")]

    def ask(self, build_id, question, options=None):
        """Claude asks him something mid-build (docs/build_followups_plan.md, part 4): the question goes in the
        conversation, and his next message there is the answer. Returns whether it was posted."""
        question = " ".join(str(question or "").split())[:600]
        build = self._row(build_id)
        if not question or not build or build["status"] not in ("starting", "working"):
            return False
        options = [" ".join(str(o).split())[:80] for o in (options or []) if str(o).strip()][:4]
        self._set(build_id, question=question, answer="")
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(build["user_id"])
        try:
            self.chats.add(build["chat_id"], "assistant", "Claude asks: " + question,
                           actions=[{"type": "question", "build": int(build_id), "options": options}])
        finally:
            reset_current_user_id(token)
        return True

    # --- Stop and redirect a running build (docs/build_followups_plan.md, part 5) ---

    def _record_stop(self, build_id, source, actor, *, queued_only=False):
        """Only the first successful stop owns the attribution, even across concurrent requests."""
        now = time.time()
        condition = "status='queued'" if queued_only else "status IN ('queued','starting','working')"
        changed = self._conn().execute(
            "UPDATE dieter_chat_builds SET status='stopped', updated_at=?, stopped_at=?, stop_source=?, stopped_by=? "
            "WHERE id=? AND user_id=? AND " + condition,
            (now, now, source, actor, int(build_id), get_current_user_id())).rowcount
        self.db._commit()
        return bool(changed)

    def stop(self, build_id, *, source="Build service", actor=None, reason=""):
        """Stop a running build: cancel its GitHub run, keep whatever it pushed as the work follow-ups continue.
        Returns (build, what to tell him), or (None, reason) when it isn't his or isn't running."""
        build = self._row(build_id)
        if not build or build["user_id"] != get_current_user_id():
            return None, "That build isn't here."
        if build["status"] not in ("starting", "working", "queued"):
            return None, "That build isn't running any more."
        problem = ""
        stale = build["status"] in ("starting", "working") and float(build["updated_at"] or 0) <= time.time() - STALE_SECONDS
        if build["run_url"] and not stale:  # a stale build has no live run to cancel: just mark it stopped
            try:
                self.cancel(build["run_url"], build.get("repo") or None)
            except Exception:
                try:
                    self.cancel(build["run_url"], build.get("repo") or None)  # GitHub didn't confirm: once more
                except Exception:
                    problem = " GitHub didn't confirm the cancel, so the run may finish on its own; I'll ignore what it says."
        if not actor or source == "studio_stop_build":
            actor = actor or f"User #{get_current_user_id()}"
            if stop_context.get():
                actor += f" ({stop_context.get()})"
        if not self._record_stop(build_id, source, actor):
            return None, "That build isn't running any more."
        self._finish_execution(build_id, "stopped")
        self.finalize_failure(build_id, {"reason": "cancelled", "phase": "scheduler",
                                         "recovery_disposition": "none"})
        branch = ""
        try:
            branch = self.find_branch(build_id, build.get("repo") or None) or ""
        except Exception:
            pass
        if branch:
            self._save_work(self._row(build_id), branch, None, "Stopped part way; look at the branch's commits to see what's done.")
        stopped = f"Stopped by {actor}: {reason[:500]}" if reason else "Stopped."
        say = stopped + (f" What's done so far is on {branch}; your next message carries on from there, or say \"start fresh\"."
                            if branch else " Nothing had been pushed yet.") + problem
        self.chats.add(build["chat_id"], "assistant", say, actions=[{"type": "build"}])
        try:
            self.drain(build["user_id"])
        except Exception:
            pass
        return self._row(build_id), say

    def stop_queued(self, build_id, reason, stopped_by):
        """Stop only a queued build, atomically, for an authorized connector agent."""
        build = self._row(build_id)
        if not build or build["user_id"] != get_current_user_id():
            return None, "That build isn't here."
        if build["status"] != "queued":
            return None, "Only a queued build can be stopped without explicit authorization to include running builds."
        who = " ".join(str(stopped_by or "Agent").split())[:40] or "Agent"
        actor = f"{who} ({stop_context.get()})" if stop_context.get() else who
        if not self._record_stop(build_id, "studio_stop_build", actor, queued_only=True):
            return None, "That build is no longer queued."
        why = " ".join(str(reason or "").split())[:500]
        say = f"Stopped by {who}: {why}"
        self.chats.add(build["chat_id"], "assistant", say, actions=[{"type": "build"}])
        try:
            self.drain(build["user_id"])
        except Exception:
            pass
        return self._row(build_id), say

    def add_message(self, build_id, text):
        """His message for a running build (a redirect, or an answer): the run fetches it between steps."""
        text = str(text or "").strip()[:2000]
        if not text:
            return False
        self._conn().execute("INSERT INTO dieter_build_messages (build_id, text, created_at) VALUES (?, ?, ?)",
                             (int(build_id), text, time.time()))
        self.db._commit()
        return True

    def take_messages(self, build_id):
        """What the run hasn't seen yet, oldest first; marks it delivered."""
        conn = self._conn()
        rows = conn.execute("SELECT id, text FROM dieter_build_messages WHERE build_id = ? AND delivered_at IS NULL "
                            "ORDER BY id", (int(build_id),)).fetchall()
        if rows:
            conn.execute("UPDATE dieter_build_messages SET delivered_at = ? WHERE build_id = ? AND delivered_at IS NULL",
                         (time.time(), int(build_id)))
            self.db._commit()
        return [r["text"] for r in rows]

    def message_state(self, build_id):
        """(waiting for the run, picked up by it) message counts."""
        rows = self._conn().execute("SELECT delivered_at FROM dieter_build_messages WHERE build_id = ?",
                                    (int(build_id),)).fetchall()
        got = sum(1 for r in rows if r["delivered_at"])
        return len(rows) - got, got

    def restart_overdue(self, chat_id):
        """A message the running build hasn't picked up in 3 minutes: stop it and start again from its branch with
        the message(s). Returns the new build or None."""
        for b in self.active(chat_id):
            rows = self._conn().execute(
                "SELECT text, created_at FROM dieter_build_messages WHERE build_id = ? AND delivered_at IS NULL "
                "ORDER BY id", (b["id"],)).fetchall()
            if not rows or time.time() - rows[0]["created_at"] < REDIRECT_SECONDS:
                continue
            build, _ = self.stop(b["id"], source="Overdue message restart", actor="Dieter")
            if not build:
                continue
            text = "\n".join(r["text"] for r in rows)
            self._conn().execute("UPDATE dieter_build_messages SET delivered_at = ? WHERE build_id = ?",
                                 (time.time(), b["id"]))
            self.db._commit()
            self.chats.add(chat_id, "assistant", "Claude hadn't picked that up in 3 minutes, so I stopped it and "
                                                 "started it again with your message.", actions=[{"type": "build"}])
            return self.start(chat_id, text)
        return None

    def waiting(self, chat_id):
        """A running build of this conversation that's waiting for his answer, or None."""
        for b in self.active(chat_id):
            row = self._row(b["id"])
            if row and row.get("question") and not row.get("answer"):
                return row
        return None

    def answer(self, build_id, text):
        """His answer to the question a running build asked."""
        text = str(text or "").strip()[:2000]
        if not text:
            return False
        self._set(build_id, answer=text)
        return True

    def answer_for(self, build_id):
        """What the run is waiting for: his answer, or None while there's none."""
        row = self._row(build_id)
        return (row.get("answer") or None) if row else None

    def update(self, build_id, status="", reply="", pull_request=None, run_url="", title="", what="",
               post_ready=None, branch="", notes="", progress="", plan_limit=False, limit_reset=None,
               merged_pull_request=None, completed=False, worker_id="", attempt="", failure=None,
               next_owner="", project=None):
        """The workflow calling back: progress, or its reply (added to the conversation as Dieter's). A pull request
        whose tests passed goes in his For you list (post_ready(user_id, number, title, what))."""
        build = self._row(build_id)
        if not build:
            return None
        worker_id = str(worker_id or "")[:100]
        owner = str(build.get("claimed_by_worker") or "")
        if self.fence(build_id, worker_id, attempt):
            return None  # another slot's build, or an attempt that lost it (Studio #180): nothing it says counts
        if build["status"] == "stopped":  # he stopped it: a late call from the run saves its branch, nothing more
            if reply and status != "failed":
                self._save_work(build, branch, pull_request or build.get("pull_request"), notes)
            return self._row(build_id)
        if self._is_pull_owned(build) and build["status"] in ("starting", "working") and owner:
            if not self._touch_owned(build, worker_id, attempt, working=(status == "working")):
                return None
        if status == "working" and not self._conn().execute(
                "SELECT 1 FROM dieter_build_executions WHERE build_id=? AND ended_at IS NULL", (int(build_id),)
        ).fetchone():
            self._start_execution(build_id, build.get("builder_lane") or build.get("model") or "claude",
                                  owner or worker_id, attempt)
        if progress and build["status"] in ("starting", "working"):
            self.add_progress(build_id, progress)
            build = self._row(build_id) or build  # the line may have named its pull request (Studio #197)
        fields = {}
        if reply and str(next_owner or "").strip().lower() in {"agent", "curtis", "external"}:
            fields["next_owner"] = str(next_owner).strip().lower()
        if run_url:
            fields["run_url"] = str(run_url)[:300]
        if pull_request:
            fields["pull_request"] = int(pull_request)
        elif merged_pull_request and reply and status != "failed":
            # merged by the run itself: kept so chaining starts the next step (no "ready to merge" for it)
            if pr_number(merged_pull_request):
                fields["pull_request"] = pr_number(merged_pull_request)
        if reply or status == "replied":
            fields["status"] = "failed" if status == "failed" else "replied"
        elif completed:
            fields["status"] = "failed" if status == "failed" else "replied"
        elif status in ("working", "failed"):
            fields["status"] = status
        if build.get("project_id") and fields.get("status") == "replied":
            wait = project_waits.dependencies(reply, project)
            if wait:
                # The route refreshes this snapshot after applying the build's own actions and board update.
                fields.update(project_wait=wait, project_state=self._project_wait_state(build))
        if (reply and status != "failed" and not pull_request and not build["pull_request"]
                and nothing_to_build(reply) and not next_phase_ready(reply)):
            fields["nothing_built"] = 1  # the picker leaves this report alone until he starts it himself
        if reply and status != "failed" and not pull_request and not build["pull_request"]:
            outcome = empty_outcome(reply)
            blockers = [n for n in blocked_on_reports(reply, build.get("report_id")) if self._report_exists(n)] \
                if build.get("report_id") else []
            if blockers:  # "blocked on #174": wait for that report, not a fresh run a minute later (Studio #176)
                outcome = "blocked_on_report"
                fields["blocked_on"] = ",".join(str(n) for n in blockers)
                self._record_blockers(build, blockers)
            if outcome:  # why it couldn't go on: not tried again until something relevant changes
                fields["outcome"] = outcome
                fields["nothing_built"] = 1
                if build.get("report_id"):
                    fields["report_state"] = self.report_state(build["report_id"], build["user_id"])
        is_deepseek = build.get("builder_lane") == lanes.DEEPSEEK
        is_antigravity = build.get("builder_lane") == lanes.ANTIGRAVITY
        if (not plan_limit and fields.get("status") == "failed" and not self._is_pull_owned(build)
                and GENERIC_FAIL in str(reply or "") and self._looks_like_limit(build)):
            plan_limit = True  # three quick failures in a row: Claude's limit, whatever the run's output said
            self.forgive_quick_failures(build["user_id"], within=LIMIT_STREAK_WINDOW)
        if plan_limit and fields.get("status") == "failed":
            with self._reservation_lock:
                if self.fence(build_id, worker_id, attempt):
                    return None
                lane = build.get("builder_lane") or build["model"]
                pause = {lanes.CODEX: self.pause_codex, lanes.ANTIGRAVITY: self.pause_antigravity,
                         lanes.DEEPSEEK: self.pause_deepseek}.get(lane, self.pause_for_limit)
                pause(build["user_id"], limit_reset)
                self._save_work(build, branch, pull_request or build.get("pull_request"), notes)
                self._finish_execution(build_id, "plan_limit")
                # Queued rows hold no files. Keep declarations for collision checks on restart.
                fields.update(status="queued", plan_limit=1, limit_lane=lane, run_url="",
                              claimed_by_worker="", lease_token="", lease_until=0)
                if (is_antigravity or is_deepseek) and self._transfer_allowed(build, lanes.CODEX):
                    fields.update(model=lanes.CODEX, builder_lane="")
                self._set(build_id, **fields)
        elif fields and self._is_pull_owned(build) and owner:
            with self._reservation_lock:  # rechecked with the write, so a pause or take-back in between wins (#180)
                if self.fence(build_id, worker_id, attempt):
                    return None
                self._set(build_id, **fields)
        elif fields:
            self._set(build_id, **fields)
        if fields.get("status") in ("replied", "failed", "stopped"):
            self._finish_execution(build_id, fields["status"])
        if fields.get("status") == "failed":
            self.finalize_failure(build_id, failure or {"reason": "unknown", "phase": "unknown"})
        if reply and status != "failed":
            # The work row keeps the pull request the build ended with, also one the run merged itself or named
            # in a progress line, so the Now timeline gets its merge marker (Studio #197).
            self._save_work(build, branch, pull_request or fields.get("pull_request") or build.get("pull_request"),
                            notes)
        if reply and fields.get("status") != "queued":
            from database import reset_current_user_id, set_current_user_id

            token = set_current_user_id(build["user_id"])
            try:
                said = self._row(build_id).get("recovery_note") or str(reply)[:8000]
                if is_deepseek and status != "failed":
                    said += "\n\n(Built by DeepSeek.)"
                elif is_antigravity and status != "failed":
                    said += "\n\n(Built by Antigravity.)"
                elif build.get("model") == "codex" and status != "failed":
                    said += "\n\n(Built by Codex.)"
                did = [l["line"][:200] for l in self.progress_lines(self._row(build_id))][-12:]  # folded under the reply
                self.chats.add(build["chat_id"], "assistant", said,
                               actions=[{"type": "build", "build_id": build_id, "pull_request": fields.get("pull_request"),
                                         "run_url": fields.get("run_url", build["run_url"]), "lines": did}])
                if pull_request and title and post_ready:
                    project = ""
                    if build.get("project_id"):
                        row = self._conn().execute("SELECT name FROM projects WHERE id = ?",
                                                   (build["project_id"],)).fetchone()
                        project = row[0] if row else ""
                    if build.get("repo"):
                        post_ready(build["user_id"], int(pull_request), str(title)[:120], str(what or "")[:300],
                                   repo=build["repo"], project=project)
                    else:
                        post_ready(build["user_id"], int(pull_request), str(title)[:120], str(what or "")[:300])
            finally:
                reset_current_user_id(token)
        if fields.get("status") in ("replied", "failed") or status == "failed":
            try:
                self.drain(build["user_id"])  # room for a queued project build
                if fields.get("status") == "queued" and build.get("model") == lanes.CODEX:
                    self.share_backlog(build["user_id"])
            except Exception:
                pass
        return self._row(build_id)


EMPTY_OUTCOMES = ("nothing_to_build", "waiting_for_observation", "needs_live_data", "needs_pc_repo", "needs_curtis",
                  "wrong_repo", "merged_duplicate", "blocked_on_report")
# What Now says a report waits for when its last build ended this way and nothing has changed since (Studio #219).
_STUDIO_REF = re.compile(r"\b(?:studio(?:\s+report)?|report)\s*#\s*(\d{1,6})\b", re.I)


def studio_refs(text):
    """Studio report numbers a project's step names ("Studio #219", "report #219"): that step is the report's work,
    so the two are never both queued (Studio #219)."""
    return {int(n) for n in _STUDIO_REF.findall(str(text or ""))}


WAIT_REASONS = {"nothing_to_build": "its last build found nothing to build",
                "waiting_for_observation": "waiting to see the change run live",
                "needs_live_data": "waiting for live data",
                "needs_pc_repo": "waiting for a build on your PC",
                "needs_curtis": "waiting on you",
                "wrong_repo": "its last build was in the wrong repository",
                "merged_duplicate": "its work was merged under another report"}
BLOCKING = re.compile(r"\bblock(?:ed|s|ing)?\b|\bwait(?:s|ing)?\s+(?:on|for|until)\b|\bdepends?\s+on\b|"
                      r"\bprerequisite\b|\bonce\b.{0,40}\b(?:is|are)\s+(?:live|done|merged|deployed)\b", re.I)
REPORT_REF = re.compile(r"(?:\bstudio\s+(?:report\s+)?#?|\breport\s+#?|(?<![\w-])(?<!PR )(?<!pr )(?<!request )#)(\d{1,5})\b", re.I)


def _ids(value):
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value or "").replace(" ", "").split(",")
    out = []
    for item in items:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            pass
    return out


def blocked_on_reports(reply, own_report_id=None):
    """The Studio reports a reply says it's blocked on ("Phase 3 is still blocked on Studio #174"), in order, without
    its own report. Empty when it doesn't say it's blocked, or says the next phase is ready (Studio #176)."""
    text = str(reply or "")
    if next_phase_ready(text):
        return []
    found = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not BLOCKING.search(sentence):
            continue
        for match in REPORT_REF.finditer(sentence):
            number = int(match.group(1))
            if number != int(own_report_id or 0) and number not in found:
                found.append(number)
    return found
REPEAT_QUIET_SECONDS = 2 * 3600  # a replied report isn't rebuilt this soon unless something new happened
EMPTY_PER_HOUR = 2  # empty runs on one item per hour, whatever changed

NEEDS_LIVE_DATA = re.compile(r"no access to (the )?(dieter|live|connector|studio)|connector (is )?(not|isn't) available|"
                             r"(need|needs|requires?) (the )?(dieter )?connector|live (trainer )?data", re.I)
NEEDS_PC_REPO = re.compile(r"(local|laptop|pc) (repo|repository|checkout)|no access to (the )?(local|laptop|pc)", re.I)


WRONG_REPO = re.compile(r"(belongs?|goes|lives?|is|are) (in|for|to) (the )?(\w+[-/])?dieter-research|"
                        r"(different|another|other|separate|wrong) (repo|repository)|"
                        r"not (in|for) (this|the dieter) (repo|repository)", re.I)


def empty_outcome(reply):
    """Why a run with no pull request couldn't go on, or "" when it did something (or we can't tell)."""
    text = str(reply or "")
    if NEEDS_PC_REPO.search(text):
        return "needs_pc_repo"
    if NEEDS_LIVE_DATA.search(text):
        return "needs_live_data"
    if WRONG_REPO.search(text):
        return "wrong_repo"
    if waiting_for_observation(text):
        return "waiting_for_observation"
    if nothing_to_build(text) and not next_phase_ready(text):
        return "nothing_to_build"
    return ""


NOTHING_TO_BUILD = re.compile(
    r"nothing (new |left |more )?to (build|change|do|merge)|no (new )?(code )?(change|work)s? (is |are )?(needed|left|to)|"
    r"(?:i |we )?(?:made|make) no (new )?(code )?(change|work)s?|(?:changed|built|touched) nothing|"
    r"(only|just) (a |the )?(live )?(check|verification)\b.{0,40}\b(left|remains)|needs? (only )?a live check|"
    r"\balready (been )?(completed|done|finished)\b.{0,80}\b(did not|didn't|without) repeat", re.I)


def hash_text(text):
    import hashlib

    return hashlib.sha1(str(text).encode()).hexdigest()[:12]


def nothing_to_build(reply):
    """A reply that says there's nothing left for a build to do (so starting another would only spend plan usage)."""
    return bool(NOTHING_TO_BUILD.search(str(reply or "")))


NEXT_PHASE_READY = re.compile(r"\b(next|following) (phase|step)\b.{0,50}\b(ready|can (start|begin)|is next)\b", re.I)
WAITING_FOR_OBSERVATION = re.compile(
    r"\b(waiting|watching|observe|observation)\b.{0,60}\b(hours?|day|overnight|later|running)\b", re.I)


def next_phase_ready(reply):
    return bool(NEXT_PHASE_READY.search(str(reply or "")))


def waiting_for_observation(reply):
    return bool(WAITING_FOR_OBSERVATION.search(str(reply or "")))


def parse_reply(text):
    """The run's reply file: JSON with reply, pull_request, title, what; or plain text."""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    return {"reply": str(text or "")}


_PR_CACHE = {"at": 0.0, "items": [], "lock": threading.Lock()}
_ALL_PR_CACHE = {"at": 0.0, "items": [], "lock": threading.Lock()}
_PR_FIRST_FETCH_TIMEOUT = 5


def _cached_github_list(cache, ttl, now, fetch):
    """Stale-while-revalidate for the GitHub pull request lists (Studio #301). Fresh: the cached list. Expired but
    something is cached: return it at once and refresh on one background thread (a lock per list keeps polls from stacking
    up GitHub calls; a failed refresh keeps the old list). Nothing cached yet: fetch here, so the first answer is real."""
    if now - cache["at"] < ttl:
        return list(cache["items"])
    if not cache["items"]:
        items = fetch()
        cache.update(at=now, items=items or [])
        return list(cache["items"])
    stale = list(cache["items"])

    def refresh():
        if not cache["lock"].acquire(blocking=False):
            return
        try:
            items = fetch()
            cache.update(at=time.time(), items=cache["items"] if items is None else items)
        except Exception as exc:
            print(f"Warning: couldn't refresh pull requests: {exc!r}")
        finally:
            cache["lock"].release()

    if not cache["lock"].locked():
        threading.Thread(target=refresh, daemon=True, name="github-pr-refresh").start()
    return stale


def _fetch_github_pulls(params, shape, what):
    """One GitHub pulls call: the shaped list, or None when GitHub can't say (no token, an error, a non-200)."""
    if not (os.getenv("DIETER_GITHUB_TOKEN") or "").strip():
        return None
    import httpx

    try:
        r = httpx.get(f"https://api.github.com/repos/{REPO}/pulls", params=params, headers=_github_headers(),
                      timeout=_PR_FIRST_FETCH_TIMEOUT)
        if r.status_code == 200:
            return [shape(p) for p in r.json()]
    except Exception as exc:
        print(f"Warning: couldn't list {what}: {exc!r}")
    return None


def all_pull_requests(now=None, ttl=120):
    """Recent pull requests in any state, from GitHub (cached): [{number, state, branch, merge_sha}], where state is
    open, merged or closed. [] when GitHub can't say (Studio #215). Expired lists come back at once and refresh in
    the background (Studio #301)."""
    return _cached_github_list(
        _ALL_PR_CACHE, ttl, now or time.time(),
        lambda: _fetch_github_pulls(
            {"state": "all", "sort": "updated", "direction": "desc", "per_page": 100},
            lambda p: {"number": p["number"], "branch": str((p.get("head") or {}).get("ref") or ""),
                       "title": str(p.get("title") or "")[:140],
                       "url": str(p.get("html_url") or ""),
                       "state": "merged" if p.get("merged_at") else ("open" if p.get("state") == "open" else "closed"),
                       "merge_sha": str(p.get("merge_commit_sha") or "") if p.get("merged_at") else "",
                       "created_at": _parse_github_time(p.get("created_at")),
                       "ended_at": _parse_github_time(p.get("merged_at") or p.get("closed_at") or p.get("updated_at")),
                       "builder": pull_request_builder((p.get("head") or {}).get("ref"), p.get("body"))},
            "pull requests"))


def open_pull_requests(now=None, ttl=60):
    """Every open pull request in the repository, from GitHub (cached about a minute): [{number, title, url, draft}].
    [] when GitHub can't say (no token, or the token can't read pull requests): the Now screen just leaves it out.
    Expired lists come back at once and refresh in the background (Studio #301)."""
    return _cached_github_list(
        _PR_CACHE, ttl, now or time.time(),
        lambda: _fetch_github_pulls(
            {"state": "open", "per_page": 30},
            lambda p: {"number": p["number"], "title": str(p.get("title") or "")[:140], "url": p.get("html_url") or "",
                       "draft": bool(p.get("draft")), "branch": str((p.get("head") or {}).get("ref") or "")},
            "open pull requests"))
