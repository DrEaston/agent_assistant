"""Studio #276: terminated attempts keep safe structured evidence beside independent PR truth."""

import json
import tempfile
import unittest
from pathlib import Path

from core.chat.builds import Builds, FAILURE_REASONS, sanitize_failure_evidence
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio276FailureEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "studio-276.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(self.token))
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        chat = self.builds.chats.create("Synthetic failure")
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,status,model,builder_lane,created_at,updated_at,progress) "
            "VALUES (?,1,'working','codex','codex',100,120,?)",
            (chat["id"], json.dumps([{"at": 110, "line": "Running tests"}]),))
        self.db._commit()
        self.build_id = cur.lastrowid
        self.builds._start_execution(self.build_id, "codex", "laptop/slot-2", "attempt", 105)

    def test_studio_276_every_reason_and_unknown_fallback_are_normalized(self):
        for reason in FAILURE_REASONS:
            self.assertEqual(reason, sanitize_failure_evidence({"reason": reason})["reason"])
        self.assertEqual("unknown", sanitize_failure_evidence({"reason": "probably timed out"})["reason"])

    def test_studio_276_sanitizes_bounded_diagnostics(self):
        safe = sanitize_failure_evidence({
            "reason": "nonzero_exit", "phase": "tests", "exit_code": 1,
            "exception_type": "subprocess.CalledProcessError",
            "stderr_excerpt": "Authorization: Bearer made-up-secret token=also-secret " + "x" * 700,
        })
        self.assertEqual(("nonzero_exit", "tests", 1), (safe["reason"], safe["phase"], safe["exit_code"]))
        self.assertNotIn("made-up-secret", safe["stderr_excerpt"])
        self.assertNotIn("also-secret", safe["stderr_excerpt"])
        self.assertLessEqual(len(safe["stderr_excerpt"]), 500)

    def test_studio_276_first_finalizer_wins_and_readback_has_slot_progress_duration(self):
        self.assertTrue(self.builds.finalize_failure(self.build_id, {
            "reason": "worker_timeout", "phase": "agent", "exception_type": "TimeoutExpired",
            "recovery_disposition": "retry_scheduled"}, now=165))
        self.assertFalse(self.builds.finalize_failure(self.build_id, {"reason": "nonzero_exit"}, now=170))
        self.builds._set(self.build_id, status="failed")
        row = self.builds._row(self.build_id)
        self.assertEqual(("worker_timeout", 105, 165),
                         (row["failure_reason"], row["started_at"], row["finished_at"]))
        timeline = self.builds.timeline(1, since=1, now=200)["builds"][0]
        self.assertEqual(("codex:laptop:slot-2", "worker_timeout", 60),
                         (timeline["lane_key"], timeline["failure_reason"], timeline["duration_seconds"]))
        self.assertEqual("Running tests", self.builds.progress_lines(row)[-1]["line"])

    def test_studio_276_failed_attempt_keeps_evidence_when_linked_pr_merged(self):
        self.builds._set(self.build_id, status="failed", pull_request=626)
        self.builds.finalize_failure(self.build_id, {"reason": "unknown"}, now=150)
        self.builds.sync_github_pulls(1, [{"number": 626, "branch": "chat-x", "state": "merged",
                                           "merge_sha": "abc"}], since=1)
        row = self.builds._row(self.build_id)
        self.assertEqual(("replied", "unknown", "merged", "completed_elsewhere"),
                         (row["status"], row["failure_reason"], row["github_pr_state"],
                          row["recovery_disposition"]))

    def test_studio_276_historical_failures_are_unknown_not_inferred_timeout(self):
        self.builds._set(self.build_id, status="failed", pull_request=837)
        self.builds.sync_github_pulls(1, [{"number": 837, "branch": "chat-y", "state": "open",
                                           "merge_sha": ""}], since=1)
        row = self.builds._row(self.build_id)
        self.assertEqual(("unknown", "intervention_required"),
                         (row["failure_reason"], row["recovery_disposition"]))


if __name__ == "__main__":
    unittest.main()
