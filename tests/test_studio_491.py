"""Build outcomes follow verified merges and interrupted attempts retain their evidence."""

import hashlib
import time
from unittest import mock

from core.chat import routes
from core.chat.builds import LEASE_LOST
from tests.test_studio_180 import _Setup


class BuildRecoveryTests(_Setup):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.chat = self.chats.create("Example")["id"]
        self.issue = self.report()

    def attempt(self, slot=1, chat=None, project=None, status="working"):
        return self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds "
            "(user_id,chat_id,report_id,project_id,model,builder_lane,claimed_by_worker,status,created_at,updated_at) "
            "VALUES (1,?,?,?,'codex','codex',?,?,?,?)",
            (chat or self.chat, None if project else self.issue, project, f"pc/slot-{slot}", status,
             self.now - 120, self.now)).lastrowid

    def fail_attempt(self, number, reason="unknown", offset=0):
        self.builds._set(number, status="failed")
        self.builds.finalize_failure(number, {"reason": reason, "phase": "agent"}, now=self.now + offset)

    def merge(self, number):
        self.builds.sync_github_pulls(1, [{"number": 73, "branch": f"chat-{number}-fix", "state": "merged"}])

    def test_failure_then_merge_corrects_history_without_rewriting_the_audit_log(self):
        number = self.attempt()
        original = "Codex didn't finish this one. Nothing was merged."
        build = self.builds.update(number, status="failed", reply=original, worker_id="pc/slot-1")
        with mock.patch.dict(routes._setup, db=self.db):
            routes._apply_report_reply(build, original)
        self.chats.add(self.chat, "user", original)
        self.merge(number)
        expected = self.builds._row(number)["recovery_note"]
        self.assertIn("#73 merged", expected)
        self.assertEqual("replied", self.builds.latest(self.chat)["status"])
        self.assertEqual([expected, original], [m["text"] for m in self.chats.messages(self.chat)])
        report = self.studio.report(self.issue)
        self.assertEqual(expected, report["history"][-1]["summary"])
        self.assertIn(original, report["audit_action_history_json"])
        self.assertEqual([], self.builds.pipeline_status(1)["recent_failures"])
        bar = self.builds.timeline(1)["builds"][0]
        self.assertEqual(("shipped", ""), (bar["outcome"], bar["failure_reason"]))
        self.assertEqual(1, self.builds._row(number)["chain_done"])

    def test_schema_upgrade_repairs_old_messages_and_keeps_real_failures(self):
        number = self.attempt()
        self.fail_attempt(number)
        self.builds._set(number, github_pr=82, pull_request=82, github_pr_state="merged",
                         recovery_disposition="completed_elsewhere", created_at=1)
        stamp = self.builds._row(number)["updated_at"]
        message = self.chats.add(self.chat, "assistant", "Nothing was merged.", actions=[{"type": "build"}])
        other = self.attempt(status="failed")
        self.builds._conn().execute("UPDATE dieter_chat_messages SET at=? WHERE id=?", (self.now + .2, message))
        self.db._commit()
        self.db._schema_ready.discard("dieter_chat_builds")
        row = self.builds._row(number)
        self.assertEqual(("replied", stamp), (row["status"], row["updated_at"]))
        self.assertEqual("Pull request #82 merged.", self.chats.messages(self.chat)[0]["text"])
        self.assertEqual("failed", self.builds._row(other)["status"])

    def test_merge_before_missing_reply_and_existing_stopped_row_outside_sync_window(self):
        number = self.attempt()
        self.merge(number)
        self.assertEqual("working", self.builds._row(number)["status"])
        done = self.builds.update(number, status="failed", reply="Nothing was merged.", worker_id="pc/slot-1")
        self.assertEqual("replied", done["status"])
        self.assertIn("#73 merged", self.chats.messages(self.chat)[0]["text"])
        old = self.attempt(status="stopped")
        self.builds._set(old, github_pr=74, github_pr_state="merged", recovery_disposition="completed_elsewhere",
                         created_at=1, stop_source="lease expired")
        self.builds.sync_github_pulls(1, [])
        row = self.builds._row(old)
        self.assertEqual(("replied", "lease expired"), (row["status"], row["stop_source"]))
        self.assertEqual(0, self.builds.sync_github_pulls(1, []))

    def test_silent_pair_only_superseded_as_matching_retries_start(self):
        project_chat = self.chats.create("Project")["id"]
        first, second = self.attempt(), self.attempt(2, project_chat, 9)
        self.fail_attempt(first)
        self.fail_attempt(second, offset=0.01)
        retry = self.attempt(status="queued")
        self.assertEqual(2, len(self.builds.pipeline_status(1)["recent_failures"]))
        self.builds._set(retry, status="starting")
        self.builds._start_execution(retry, "codex", "pc/slot-1", now=self.now + 4)
        old = self.builds._row(first)
        self.assertEqual("superseded", old["status"])
        self.assertIn(f"retried as build {retry}", old["recovery_note"])
        self.assertTrue(self.builds.fence(first, "pc/slot-1"))
        self.assertEqual([second], [b["build_id"] for b in self.builds.pipeline_status(1)["recent_failures"]])
        other_retry = self.attempt(2, project_chat, 9)
        self.builds._start_execution(other_retry, "codex", "pc/slot-2", now=self.now + 5)
        self.assertEqual("superseded", self.builds._row(second)["status"])
        self.fail_attempt(retry, "tests_or_ci", 30)
        self.assertFalse(self.builds.failed_twice(report_id=self.issue))
        self.assertEqual(1, self.builds._report_non_progress_count(self.issue))
        self.assertEqual([retry], [b["build_id"] for b in self.builds.pipeline_status(1)["recent_failures"]])

    def test_verified_restart_and_lease_loss_need_a_real_retry(self):
        number = self.attempt()
        self.builds._set(number, lease_token="attempt", lease_until=self.now - 1)
        self.builds._note_worker_restart("pc/slot-1", {
            "build": number, "attempt_hash": hashlib.sha256(b"attempt").hexdigest()})
        self.builds.revoke_stale_codex(1, self.now)
        self.assertEqual("stopped", self.builds._row(number)["status"])
        retry = self.attempt()
        self.builds._start_execution(retry, "codex", "pc/slot-1", now=self.now + 90)
        old = self.builds._row(number)
        self.assertEqual(("superseded", LEASE_LOST), (old["status"], old["outcome"]))
        self.assertIn(f"retried as build {retry}", old["recovery_note"])

    def test_unrelated_or_diagnosed_failures_are_not_forgiven_by_another_attempt(self):
        first, second = self.attempt(), self.attempt(2)
        self.fail_attempt(first)
        self.fail_attempt(second, "tests_or_ci")
        self.assertTrue(self.builds.failed_twice(report_id=self.issue))
        self.builds._start_execution(self.attempt(), "codex", "pc/slot-1", now=self.now + 4)
        self.assertEqual(["failed", "failed"], [self.builds._row(n)["status"] for n in (first, second)])
