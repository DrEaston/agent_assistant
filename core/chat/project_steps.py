"""Explicit Studio links to private checklist steps. Never infer a target from prose."""

import hashlib
import json
import time

from database import get_current_user_id
from core.memory import store as memory

STALE = "This link is missing or has changed. Check the project and link the step again."
BUSY = "A build is already active for this project or report."
ACTIVE = "('queued','starting','working')"


def link(builds, report_id):
    return builds._conn().execute("SELECT * FROM studio_step_links WHERE report_id=?", (report_id,)).fetchone()


def choices(builds, report_id, user_id):
    from apps.assistant.project_builds import actionable_action, non_code
    from .builds import LOCAL_REPO_ALLOWLIST

    conn = builds._conn()
    if memory.UNLOCKED.get() or not user_id or not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='assistant_project_home'").fetchone():
        return []
    rows = conn.execute("""
        SELECT p.id project_id,p.name,p.description,h.lives_in,a.id,a.action,a.owner,a.not_before,
               s.id step_id,s.step
        FROM app_feedback_reports r JOIN projects p ON p.user_id=r.user_id
        JOIN assistant_project_home h ON h.user_id=p.user_id AND h.project_id=p.id
        JOIN recommended_actions a ON a.project_id=p.id JOIN task_steps s ON s.action_id=a.id
        WHERE r.id=? AND r.user_id=? AND p.status='active' AND a.status='open' AND s.status='open'
        AND h.lives_in LIKE 'local:%' ORDER BY p.name,a.id,s.sort_order,s.id
    """, (report_id, user_id))
    out = []
    for row in rows:
        item = dict(row)
        repo = item["lives_in"].partition(":")[2].lower()
        if (repo not in LOCAL_REPO_ALLOWLIST or not item["lives_in"].startswith("local:")
                or non_code(item["description"]) or not actionable_action([item])
                or not item["step"].strip()):
            continue
        revision = json.dumps([report_id, user_id, item], sort_keys=True).encode()
        item["key"] = hashlib.sha256(revision).hexdigest()
        item["repo"] = repo
        out.append(item)
    return out


def resolve(builds, report_id, user_id, key):
    matches = [c for c in choices(builds, report_id, user_id) if c["key"] == key]
    return matches[0] if len(matches) == 1 else None


def change(builds, report_id, previous, key):
    """Compare with the displayed link so stale forms cannot replace a newer selection."""
    uid = get_current_user_id()
    with builds._reservation_lock:
        conn = builds._conn()
        target = resolve(builds, report_id, uid, key) if key else None
        if memory.UNLOCKED.get() or (key and not target) or (not key and not previous):
            return STALE
        if conn.execute(f"SELECT 1 FROM dieter_chat_builds WHERE (report_id=? OR step_key=?) "
                        f"AND status IN {ACTIVE}", (report_id, previous or None)).fetchone():
            return BUSY
        if not previous:
            cur = conn.execute("INSERT OR IGNORE INTO studio_step_links VALUES (?,?,?,?)",
                               (report_id, uid, target["step_id"], key))
        elif not key:
            cur = conn.execute("DELETE FROM studio_step_links WHERE report_id=? AND user_id=? AND step_key=? "
                               "AND EXISTS (SELECT 1 FROM app_feedback_reports WHERE id=? AND user_id=?)",
                               (report_id, uid, previous, report_id, uid))
        else:
            return STALE
        builds.db._commit()
        return "" if cur.rowcount else "This step or report is already linked, or the selection changed."


def verified(builds, build):
    """Check current ownership, revision, manual-start gates and both sets of requirements."""
    uid, pid = build["user_id"], build["project_id"]
    conn = builds._conn()
    saved = conn.execute("SELECT * FROM studio_step_links WHERE step_key=? AND user_id=? AND step_id=?",
                         (build["step_key"], uid, build["private_step_id"])).fetchone()
    if not saved or build.get("repo") or memory.UNLOCKED.get():
        return None
    rid = saved["report_id"]
    if not conn.execute("""
            SELECT 1 FROM app_feedback_reports WHERE id=? AND user_id=? AND status IN ('open','triaged','in_progress')
            AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id=?)
            AND NOT EXISTS (SELECT 1 FROM studio_questions WHERE report_id=? AND answered_at IS NULL)
            """, (rid, uid, rid, rid)).fetchone() or not builds._report_may_start({"report_id": rid}, "codex"):
        return None
    item = resolve(builds, rid, uid, saved["step_key"])
    if not item or item["project_id"] != pid or item["step_id"] != saved["step_id"]:
        return None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='assistant_board'").fetchone():
        board = conn.execute("SELECT waiting_on FROM assistant_board WHERE user_id=? AND project_id=?",
                             (uid, pid)).fetchone()
        if board and board[0] not in ("nobody", "claude"):
            return None
    project = builds._requirements_for({"user_id": uid, "project_id": pid})
    report = builds._requirements_for({"report_id": rid})
    if not project or not report or project[1] != item["repo"]:
        return None
    required = project[0] | report[0] | {"pc_repo"}
    machines = {r for r in required if r.startswith("machine:")}
    if len(machines) > 1 or required - machines - {"pc_repo", "dieter_connector"}:
        return None
    return item, (required, item["repo"])


def start(builds, report_id, key):
    from .builds import ready

    uid = get_current_user_id()
    with builds._reservation_lock:
        saved = link(builds, report_id)
        if not saved or saved["user_id"] != uid or key != saved["step_key"]:
            return STALE
        target = resolve(builds, report_id, uid, key)
        if not target:
            return STALE
        pid = target["project_id"]
        build = dict(user_id=uid, project_id=pid, step_key=key, private_step_id=saved["step_id"])
        if ready() or not verified(builds, build):
            return "Cannot start. Check project readiness, report approvals, dependencies and worker requirements."
        if builds._conn().execute("SELECT 1 FROM dieter_chat_builds WHERE step_key=? AND user_id=?",
                                  (key, uid)).fetchone():
            return ""  # repeated tap redirects to the same build
        if builds.project_open_build(pid):
            return BUSY
        chat = builds._project_chat(pid, target["name"])
        request = (f"Studio #{report_id}. Work only on project #{pid}, action #{target['id']}, "
                   f"step #{target['step_id']} in project.selected_step. CPU-only code or protocol preparation. "
                   "Do not run research jobs, train, use a GPU, access datasets or spend money. "
                   "If this requires approval or other work, stop and ask.")
        now = time.time()
        cur = builds._conn().execute(f"""
            INSERT OR IGNORE INTO dieter_chat_builds
            (chat_id,user_id,request,status,created_at,updated_at,project_id,private_step_id,step_key,model,builder_lane)
            SELECT ?,?,?,'queued',?,?,?,?,?,'codex','codex'
            WHERE EXISTS (SELECT 1 FROM studio_step_links WHERE report_id=? AND step_key=?)
            AND NOT EXISTS (SELECT 1 FROM dieter_chat_builds WHERE (project_id=? OR report_id=?) AND status IN {ACTIVE})
            """, (chat, uid, request, now, now, pid, saved["step_id"], key, report_id, key, pid, report_id))
        builds.db._commit()
        if cur.rowcount:
            builds.chats.add(chat, "user", request)
            return ""
        return "This step already has a build or the project is busy."
