"""Studio #410: only a verifiably settled source can clear a reminder."""
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from apps.assistant import board, repos
from apps.issues import merges, routes
from core.chat import builds
from core.connector.tools import ToolError, connector_app
from core.notify import connector
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class SettledTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "test.db"))
        self.db.init()
        self.addCleanup(self.db.close)
        self.addCleanup(reset_current_user_id, set_current_user_id(1))
        self.notify = NotifyStore(self.db)
        self.conn = self.notify._conn()

    def test_github_merge_closes_only_merge_question_and_retries_safely(self):
        self.conn.execute("INSERT INTO users(id,email,password_hash,role) VALUES(1,'test@example.org','','admin')")
        self.db._commit()
        report = self.db.add_app_feedback_report("Fix", "Build system", "", "", "", "", "Fix")
        with (patch.dict(routes._state), patch.object(builds, "on_github_merges", None),
              patch.object(routes, "_notify", return_value=self.notify),
              patch.object(routes, "_start_after_last_answer") as restart):
            routes.configure(self.db, None)
            studio = routes.store()
            q = studio.ask(report, "Do you want to merge the change?", review_links=[
                {"label": "Review", "url": f"https://github.com/{merges.REPO}/pull/42"}])
            self.notify.post(1, "studio", routes.question_key(q["id"]), "Merge?", kind="question")
            self.notify.post(1, "studio", "merge:42", "Merge", kind="merge")
            service = builds.Builds(self.db, None)
            service._conn().execute("INSERT INTO dieter_chat_builds(chat_id,user_id,report_id,pull_request,created_at,status) "
                                    "VALUES(1,1,?,42,?,'replied')", (report, time.time()))
            for state in ("open", "closed"):
                service.sync_github_pulls(1, [{"number": 42, "state": state}])
                self.assertTrue(studio.question(q["id"])["open"])
            self.assertEqual({42}, routes._merge_targets({"question": "Merge this?", "report_id": report}, 1))
            for _ in range(2):
                service.sync_github_pulls(1, [{"number": 42, "state": "merged"}])
            self.assertEqual("Merged #42", studio.question(q["id"])["answer"])
            self.assertEqual("in_progress", studio.report(report)["status"])
            self.assertEqual([], self.notify.posted(1))
            restart.assert_called_once()

    def test_wrong_repo_and_unrelated_question_do_not_match(self):
        link = {"url": "https://github.com/example/other/pull/42"}
        self.assertFalse(routes._merge_targets({"question": "Merge #42?", "review_links": [link]}, 1))
        self.assertFalse(routes._merge_targets({"question": "Spend money on #42?"}, 1))
        self.assertFalse(routes._merge_targets({"question": "Buy hosting after we merge #42?"}, 1))

    def test_expired_day_reset_and_replaced_plan(self):
        self.conn.execute("INSERT INTO scheduler_items(id,title,user_id,scheduled_for) VALUES(1,'task',1,'2020-01-01')")
        self.notify.post(1, "assistant", "todo:1:2020-01-01", "task", kind="todo")
        for reset in (1600000000.123, 4102444800):
            self.notify.post(1, "assistant", f"usage:plan:reset:{reset}:10", "warning", kind="usage_warning")
        for week in ("2020-01-01", "2020-01-08"):
            self.notify.post(1, "kitchen", "meal-plan:" + week, "plan", kind="meal-plan")
        self.assertEqual(3, self.notify.reconcile_open())
        self.assertEqual(0, self.notify.reconcile_open())
        self.assertEqual("open", self.conn.execute("SELECT status FROM scheduler_items WHERE id=1").fetchone()[0])
        self.assertEqual({"meal-plan:2020-01-08", "usage:plan:reset:4102444800:10"},
                         {r["key"] for r in self.notify.posted(1)})

    def test_project_sources(self):
        self.conn.executescript(board.SCHEMA + repos.SCHEMA)
        self.conn.execute("INSERT INTO assistant_board(user_id,project_id,waiting_on,waiting_note) "
                          "VALUES(1,1,'you','Review and merge PR #2 if satisfied.')")
        self.conn.execute("INSERT INTO assistant_project_home VALUES(1,1,'github:example/project')")
        self.conn.execute("INSERT INTO recommended_actions(project_id,action,status) VALUES(1,'Finish task','done')")
        for text in ("Finish task", "Review and merge PR #2 if satisfied.", "Pending"):
            digest = hashlib.sha1(text.encode()).hexdigest()[:10]
            self.notify.post(1, "assistant", "project-action:1:" + digest, text, kind="project-action")
        self.notify.post(1, "assistant", "ask:1:1234567890", "question", kind="question")
        self.assertEqual(1, self.notify.reconcile_open())
        github = Mock(return_value=True)
        self.assertEqual(1, self.notify.reconcile_open(github=github))
        github.assert_called_once_with("review-finished", "github:example/project", 2)
        self.conn.execute("UPDATE assistant_board SET waiting_on='claude', updated_at=?", (time.time(),))
        self.assertEqual(1, self.notify.reconcile_open())
        self.assertEqual(["Pending"], [r["title"] for r in self.notify.posted(1)])

    def test_review_survives_board_changes_and_only_verified_closure_clears_it(self):
        self.conn.executescript(board.SCHEMA + repos.SCHEMA)
        self.conn.execute("INSERT INTO assistant_project_home VALUES(1,1,'github:example/project')")
        self.conn.execute("INSERT INTO assistant_board(user_id,project_id,waiting_on,updated_at) "
                          "VALUES(1,1,'claude',?)", (time.time() + 10,))
        for note in ("Review PR #3 and merge if satisfied.", "Choose the paper"):
            key = "project-action:1:" + hashlib.sha1(note.encode()).hexdigest()[:10]
            self.notify.post(1, "assistant", key, "Art: " + note, kind="project-action", push=True)
        self.assertEqual(["https://github.com/example/project/pull/3"], [i["url"] for i in self.notify.to_push()])
        merges.post(self.notify, 1, 3, "Art", repo="example/project")
        self.assertEqual(["merge:example/project:3"], [i["key"] for i in self.notify.to_push()])
        request = Mock()

        def response(method, path, **kwargs):
            if path == "/pulls":
                return Mock(status_code=200, json=lambda: [])
            return Mock(status_code=200 if state else 503, json=lambda: {"state": state})
        request.side_effect = response
        for state in ("open", None, "closed"):
            merges.sync(self.notify, 1, request)
            self.assertEqual(0 if state == "closed" else 1, len([
                i for i in self.notify.for_you(1) if i.get("kind") == "merge"]))
            if state != "closed":
                self.assertEqual(2, len(self.notify.posted(1)))

    def test_local_project_uses_project_repo_and_requires_merged(self):
        request = Mock()
        request.return_value.status_code = 200
        request.return_value.json.return_value = {"state": "closed", "merged": False}
        self.assertFalse(merges.github_evidence("merge", "local:sample", 7, request))
        request.assert_called_once_with("GET", "/pulls/7", repo=merges.REPO.split("/")[0] + "/sample")
        request.return_value.json.return_value["merged"] = True
        self.assertTrue(merges.github_evidence("merge", "local:sample", 7, request))

    def test_main_failure_needs_later_success(self):
        self.notify.post(1, "studio", "main-test-failure:abc", "failure", kind="build-failure")
        run = dict(head_branch="main", conclusion="success", created_at="2020-01-01T00:00:00Z")
        response = Mock(status_code=200)
        response.json.return_value = {"workflow_runs": [run]}

        def evidence(*args):
            return merges.github_evidence(*args, request=Mock(return_value=response))

        self.assertEqual(0, self.notify.reconcile_open(github=evidence))
        run["created_at"] = "2099-01-01T00:00:00Z"
        self.assertEqual(1, self.notify.reconcile_open(github=evidence))

    def test_connector_checks_scope_records_identity_and_refuses_pending(self):
        self.addCleanup(connector_app.reset, connector_app.set("test-agent"))
        with patch.object(connector.notify_routes, "store", return_value=self.notify):
            for user, kind, key in [(1, "merge", "merge:42"), (1, "question", "studio-q:1"),
                                    (1, "approval", "expense:2"), (2, "usage_warning", "usage:reset:1:10")]:
                item = self.notify.post(user, "studio", key, "Pending", kind=kind)
                with self.assertRaises(ToolError):
                    connector.notify_dismiss({"item_id": item, "reason": "claimed done"})
            item = self.notify.post(1, "assistant", "usage:reset:1:10", "Expired", kind="usage_warning")
            self.assertTrue(connector.notify_dismiss({"item_id": item, "reason": "Reset"})["dismissed"])
            row = self.notify.recent(1)[0]
            self.assertEqual(("test-agent", "Reset"), (row["dismissed_by"], row["dismiss_reason"]))
