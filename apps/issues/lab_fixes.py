"""Studio #447. Link a terminal Lab attempt to a fix, never launch work from Studio."""

import re
from datetime import datetime

from core.chat.lab_notebooks import _diagnose_failure
from database import reset_current_user_id, set_current_user_id

from . import intake, merges
from .store import StudioStore


# Only these specific failures are covered by the existing multi-recipe repair.
KIWI_FIX = {("ask_gpu_bakeoff", "crashed"), ("ask_hybrid_sweep", "missing"), ("ask_qlora_sweep", "missing")}


def _matches(report, recipe, cause, key):
    """Require a specific recipe and cause, even for an existing hand-filed repair."""
    title = report["title"].lower()
    if report["id"] == 446 and "kiwi" in title and (recipe, cause) in KIWI_FIX:
        return True
    if key in report["raw_feedback"]:
        return True
    terms = set(re.findall(r"\w+", title))
    return recipe in terms and (terms & {"crashed", "missing"}) == {cause}


class LabFixes:
    def __init__(self, db):
        self.db = db
        self.studio = StudioStore(db)

    def record(self, run):
        """Called under the Lab write lock, including on redelivery after a lost acknowledgement."""
        owner, recipe, cause = run["user_id"], run["recipe"], run["failure_reason"]
        conn = self.db.connect()
        if not conn.execute("SELECT 1 FROM users WHERE id=? AND role='admin' AND status='active'", (owner,)).fetchone():
            return None
        key = f"Lab failure ({recipe}, {cause})"
        evidence = f"{key} in campaign {run['campaign_id']}, step {run['step_number']}, run {run['id']}."
        diagnosis = run.get("pending_crash") or _diagnose_failure(recipe, cause)
        previous = None
        if run["retry_of"]:
            previous = conn.execute(
                "SELECT fix_report_id FROM lab_runs WHERE id=? AND user_id=? AND recipe=? AND failure_reason=?",
                (run["retry_of"], owner, recipe, cause)).fetchone()
            evidence += " The one automatic retry failed. The campaign stopped."
        if previous:
            report = self.studio.report(previous[0])
            if not report or report["user_id"] != owner:
                return None
        else:
            # Fuzzy title matches alone would combine different recipes or causes.
            report = next((r for r in self.studio.reports("active") if r["user_id"] == owner
                           and r["status"] != "watching" and _matches(r, recipe, cause, key)), None)
        if report:
            if evidence not in report["raw_feedback"] and not any(
                    evidence in entry.get("summary", "") for entry in report["history"]):
                self.studio.add_note(report["id"], f"{evidence} {diagnosis}")
            return report["id"]

        title = f"[Lab] {key}"
        detail = (f"{evidence} {diagnosis}\nFix this recipe and verify with a fixture. "
                  "Keep local inputs private. Ask before downloading or spending. "
                  "Leave campaign control to Lab.")
        token = set_current_user_id(owner)
        try:
            result = intake.file_request(
                self.studio, title=title, detail=detail, area="Build system", source="lab",
                new_anyway="No active report matches the same owner, Lab recipe and failure cause.",
                create=lambda: self.db.add_app_feedback_report(title, "Build system", "/lab", "Lab", "Lab", "", detail))
            return result["report_id"]
        finally:
            reset_current_user_id(token)

    def _eligible(self, owner, run_id):
        """Only the linked, finished repair can release the reservation. Recheck at dispatch."""
        conn = self.db.connect()
        return conn.execute("""
            SELECT r.fix_live_sha, r.finished_at, b.github_merge_sha, b.github_pr, b.created_at
            FROM lab_runs r JOIN app_feedback_reports f ON f.id=r.fix_report_id AND f.user_id=r.user_id
            JOIN dieter_chat_builds b ON b.report_id=f.id AND b.user_id=f.user_id
            JOIN users u ON u.id=r.user_id AND u.role='admin' AND u.status='active'
            WHERE r.id=? AND r.user_id=? AND r.state='failed' AND r.retry_of IS NULL
              AND f.status='done' AND b.github_pr_state='merged' AND b.github_merge_sha!=''
              AND COALESCE(b.repo,'')=''
              AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id=f.id)
              AND NOT EXISTS (SELECT 1 FROM studio_approval_requirements WHERE report_id=f.id)
              AND NOT EXISTS (SELECT 1 FROM studio_questions WHERE report_id=f.id
                              AND (answered_at IS NULL OR COALESCE(answered_by,'')!='github'))
            ORDER BY b.id DESC LIMIT 1""", (run_id, owner)).fetchone()

    def ready(self, owner, run_id):
        conn = self.db.connect()
        if not conn.execute("SELECT 1 FROM lab_runs WHERE id=? AND user_id=? AND fix_live_sha IS NOT NULL",
                            (run_id, owner)).fetchone():
            return False
        row = self._eligible(owner, run_id)
        return bool(row and row["fix_live_sha"] == row["github_merge_sha"])

    def waiting_runs(self):
        """One active campaign per owner. Skip databases where Lab hasn't run yet."""
        conn = self.db.connect()
        if "fix_live_sha" not in {r[1] for r in conn.execute("PRAGMA table_info(lab_runs)")}:
            return {}
        return dict(conn.execute("""
            SELECT c.user_id, r.id FROM lab_campaigns c
            JOIN lab_runs r ON r.id=c.active_run_id AND r.campaign_id=c.id AND r.user_id=c.user_id
            JOIN users u ON u.id=c.user_id AND u.role='admin' AND u.status='active'
            WHERE c.state IN ('running','paused') AND r.state='failed'
              AND r.retry_of IS NULL AND r.fix_report_id IS NOT NULL"""))

    def refresh(self, owner):
        """Recheck the reservation after GitHub sync. No network calls during companion check-in."""
        run_id = self.waiting_runs().get(owner)
        if not run_id:
            return
        row = self._eligible(owner, run_id)
        if not row or row["fix_live_sha"] == row["github_merge_sha"]:
            return
        sha = row["github_merge_sha"]
        # An already open repair can predate the failure, but its merge must not.
        if row["created_at"] < row["finished_at"]:
            pull = merges.pull(row["github_pr"]) if row["github_pr"] else None
            if not pull or pull.get("merge_commit_sha") != sha or not pull.get("merged_at"):
                return
            if datetime.fromisoformat(pull["merged_at"].replace("Z", "+00:00")).timestamp() <= row["finished_at"]:
                return
        if merges.github_evidence("deploy", row["finished_at"], merge_sha=sha):
            with self.db._write_lock:
                conn = self.db.connect()
                conn.execute("UPDATE lab_runs SET fix_live_sha=? WHERE id=? AND user_id=?",
                             (sha, run_id, owner))
                self.db._commit()
