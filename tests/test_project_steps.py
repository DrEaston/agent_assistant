"""Studio #454. All queues, projects and worker check-ins here are synthetic."""

from unittest import mock

from apps.assistant.repos import Repos
from apps.issues import routes
from apps.issues.store import StudioStore
from core.chat import project_steps as steps
from tests.test_project_builds import _Base


class PrivateStepTests(_Base):
    def setUp(self):
        super().setUp()
        self.pid = self.projects[0]
        self.home = Repos(self.db)
        self.home.set_lives_in(self.pid, "local:dieter-research")
        self.board.set_waiting(self.pid, "nobody")
        first = self.db.add_recommended_action(self.pid, "Unrelated campaign")
        self.db.add_task_step(first, "First task")
        self.action = self.db.add_recommended_action(self.pid, "Prepare protocol")
        self.step = self.db.add_task_step(self.action, "Second task")
        self.rid = self.db.add_app_feedback_report("Example", "Studio", "", "", "", "", "Example")
        self.store = StudioStore(self.db)
        self.store.report(self.rid)
        self.key = next(i["key"] for i in steps.choices(self.builds, self.rid, 1) if i["id"] == self.action)
        self.assertEqual(steps.change(self.builds, self.rid, "", self.key), "")

    def start_step(self):
        return steps.start(self.builds, self.rid, self.key)

    def claim(self, repo="dieter-research"):
        return self.builds.codex_work({"worker_id": "fixture", "local_repos": [repo], "attempts": True})

    def test_only_selected_step_once(self):
        self.assertIsNone(self.builds.project_open_build(self.pid))
        with mock.patch.object(routes, "store", return_value=self.store):
            self.assertFalse(routes.start_report(self.rid)["started"])
            self.assertEqual(routes.ready_reports(), [])
        self.assertEqual(self.start_step(), "")
        self.assertEqual(self.start_step(), "")
        self.assertIsNone(self.claim("calcium-explorer")["build"])
        got = self.claim()
        self.assertEqual(got["local_repo"], "dieter-research")
        data = self.builds.for_run(got["build"])
        self.assertEqual(data["project"]["selected_step"]["step_id"], self.step)
        self.assertNotIn("Unrelated campaign", str(data))
        self.assertEqual(self.dispatched, [])
        self.builds._set(got["build"], status="replied")
        self.assertEqual(self.start_step(), "")
        self.assertIsNone(self.builds.project_open_build(self.pid))

    def test_missing_stale_and_wrong_owner(self):
        self.assertFalse(steps.choices(self.builds, self.rid, 2))
        self.assertTrue(steps.start(self.builds, self.rid, ""))
        self.assertTrue(steps.change(self.builds, self.rid, "other", ""))
        self.db.update_task_step_text(self.step, "Replacement")
        self.assertTrue(self.start_step())
        self.assertIsNone(self.builds.project_open_build(self.pid))

    def test_home_change_never_falls_back_to_public_checkout(self):
        self.assertEqual(self.start_step(), "")
        self.home.set_lives_in(self.pid, "dieter")
        self.assertIsNone(self.claim()["build"])
        self.assertEqual(self.dispatched, [])

    def test_manual_and_approval_gates(self):
        self.board.set_waiting(self.pid, "you")
        self.assertTrue(self.start_step())
        self.board.set_waiting(self.pid, "nobody")
        self.assertEqual(self.start_step(), "")
        self.db.conn.execute("INSERT INTO studio_approval_requirements(report_id,approval_class) VALUES (?, 'review')",
                             (self.rid,))
        self.db._commit()
        self.assertIsNone(self.claim()["build"])

    def test_revalidate_after_claim(self):
        self.assertEqual(self.start_step(), "")
        got = self.claim()
        self.db.mark_task_step_complete(self.step)
        self.assertIsNone(self.builds.for_run(got["build"]))

    def test_report_controls_and_repeat_post(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(routes.router)
        client = TestClient(app)
        path = f"/apps/issues/{self.rid}"
        with mock.patch.dict(routes._state, store=self.store, db=self.db, require_admin=lambda request: None):
            url = path + "/project-step"
            page = client.post(url, data={"operation": "unlink", "previous": self.key})
            self.assertIn("Link project step", page.text)
            page = client.post(url, data={"operation": "link", "selection": ["other", self.key]})
            self.assertIsNone(steps.link(self.builds, self.rid))
            page = client.post(url, data={"operation": "link", "selection": self.key})
            self.assertIn("Start this step", page.text)
            self.assertIsNone(self.builds.project_open_build(self.pid))
            form = {"operation": "start", "previous": self.key}
            for _ in range(2):
                page = client.post(path + "/project-step", data=form)
                self.assertIn("Build #", page.text)
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM dieter_chat_builds").fetchone()[0], 1)

    def test_project_machine_requirement_survives_linking(self):
        self.assertIsNone(self.claim()["build"])
        self.board.set_execution_requirements(self.pid, ["machine:fixture"])
        self.assertEqual(self.start_step(), "")
        self.assertIsNone(self.builds.codex_work({"worker_id": "other", "local_repos": ["dieter-research"]})["build"])
        self.assertTrue(self.claim()["build"])

    def test_ambiguous_selection_and_report_requirements(self):
        items = steps.choices(self.builds, self.rid, 1)
        with mock.patch.object(steps, "choices", return_value=items + items):
            self.assertTrue(self.start_step())
        self.store.set_execution_requirements(self.rid, ["dieter_connector"])
        self.assertEqual(self.start_step(), "")
        self.assertIsNone(self.claim()["build"])
        self.board.set_execution_requirements(self.pid, ["needs_gpu"])
        self.assertIsNone(self.builds.codex_work({"worker_id": "fixture", "local_repos": ["dieter-research"],
                                                 "gpu": True, "dieter_connector": True})["build"])
