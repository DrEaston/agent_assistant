"""Projects whose work lives outside Dieter: lives-in, device tokens, the activity endpoint, batching, the picker skip
(Studio #70)."""

import os
import secrets
import unittest
import uuid
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest import mock

from fastapi.testclient import TestClient

from apps.assistant import connector, project_builds, repos
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class WorkerAuditTests(unittest.TestCase):
    def test_concurrent_calls_each_commit_one_metadata_record(self):
        db = Database(":memory:")
        conn = db.connect()
        self.addCleanup(conn.close)
        workers = 8
        start = Barrier(workers)

        def write_calls(worker):
            user = {"id": worker + 10, "device_token_id": worker + 1}
            start.wait(timeout=10)
            for i in range(50):
                repos.Repos(db).audit_tool_call(user, f"tool_{i}", ok=i % 2 == 0)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(write_calls, range(workers)))

        self.assertFalse(conn.in_transaction)
        rows = conn.execute("SELECT * FROM assistant_device_tool_calls").fetchall()
        self.assertCountEqual(
            [(r["token_id"], r["user_id"], r["tool_name"], r["ok"]) for r in rows],
            [(w + 1, w + 10, f"tool_{i}", int(i % 2 == 0)) for w in range(workers) for i in range(50)])
        self.assertCountEqual(rows[0].keys(), ["id", "token_id", "user_id", "tool_name", "called_at", "ok"])


class RepoTrackingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.user_id = cls.db.create_user(f"repos-{uuid.uuid4().hex[:8]}@example.com", "Repo User", "x", "member")
        conn = cls.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (cls.user_id,))
        conn.commit()

    def setUp(self):
        self.token = set_current_user_id(self.user_id)
        self.client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.user_id, self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        self.session = session
        connector.configure(self.db)  # other tests point the tools at their own database
        self.store = repos.Repos(self.db)
        self.repo = f"calc-{uuid.uuid4().hex[:6]}"
        self.project_id = self.db.add_project(f"Viewer {uuid.uuid4().hex[:6]}", "A viewer.")

    def tearDown(self):
        reset_current_user_id(self.token)

    def signed_in(self):
        self.client.cookies.set(self.api.SESSION_COOKIE_NAME, self.session)

    def post(self, body, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.client.cookies.clear()  # a hook sends no cookie
        return self.client.post("/api/projects/activity", json=body, headers=headers)

    def test_the_codex_worker_reaches_its_check_in_without_a_session(self):
        self.client.cookies.clear()
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "worker-secret"}):
            wrong = self.client.post("/chat/api/codex/checkin", json={}, headers={"X-Dieter-Build": "nope"},
                                     follow_redirects=False)
            right = self.client.post("/chat/api/codex/checkin", json={}, headers={"X-Dieter-Build": "worker-secret"},
                                     follow_redirects=False)
        self.assertEqual(wrong.status_code, 401)  # its own token check, not the sign-in page
        self.assertEqual(right.status_code, 200)
        self.assertIn("build", right.json())

    def test_studio_070_lives_in_is_checked_and_defaults_to_dieter(self):
        self.assertEqual(self.store.lives_in(self.project_id), "dieter")
        self.assertEqual(connector.update_project({"project_id": self.project_id, "lives_in": self.repo})["lives_in"],
                         f"local:{self.repo}")
        self.assertEqual(connector.get_project({"project_id": self.project_id})["lives_in"], f"local:{self.repo}")
        with self.assertRaises(ToolError):
            connector.update_project({"project_id": self.project_id, "lives_in": "local:bad name/../x"})
        self.assertEqual(self.store.set_lives_in(self.project_id, "github:Someone/some-repo"), "github:Someone/some-repo")
        self.assertEqual(self.store.set_lives_in(self.project_id, "dieter"), "dieter")
        self.assertNotIn(self.project_id, self.store.homes())

    def test_the_project_page_can_set_it(self):
        self.signed_in()
        r = self.client.post(f"/projects/{self.project_id}/lives-in", data={"lives_in": f"local:{self.repo}"},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        page = self.client.get(f"/projects/{self.project_id}").text
        self.assertIn("Work happens on your PC", page)

    def test_endpoint_needs_a_device_token(self):
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        body = {"repo": self.repo, "commits": [{"subject": "x"}]}
        self.assertEqual(self.post(body).status_code, 401)
        self.assertEqual(self.post(body, "dtr_nope").status_code, 401)
        self.assertEqual(self.post(body, "not-a-device-token").status_code, 401)

    def test_token_is_stored_hashed_and_can_be_revoked(self):
        token = self.store.create_token("My PC")
        stored = self.db.connect().execute("SELECT token_hash FROM assistant_device_tokens WHERE user_id = ?",
                                           (self.user_id,)).fetchall()
        self.assertNotIn(token, [r["token_hash"] for r in stored])
        self.assertEqual(self.store.user_for_token(token), self.user_id)
        self.store.revoke_token([t for t in self.store.tokens() if t["label"] == "My PC"][-1]["id"])
        self.assertIsNone(self.store.user_for_token(token))

    def test_new_token_is_shown_once(self):
        self.signed_in()
        page = self.client.post("/apps/assistant/repos/token", data={"label": "Laptop"}).text
        self.assertIn("dtr_", page)
        self.assertNotIn("dtr_", self.client.get("/apps/assistant/repos").text)

    def test_device_token_can_use_mcp_and_every_tool_call_is_audited(self):
        token = self.store.create_token("Codex worker")
        self.client.cookies.clear()
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "dieter_find_tools", "arguments": {"query": "shopping"}}}
        answer = self.client.post("/mcp", headers={"Authorization": f"Bearer {token}"}, json=body)
        self.assertEqual(answer.status_code, 200)
        self.assertFalse(answer.json()["result"]["isError"])
        calls = self.db.connect().execute(
            "SELECT tool_name, ok FROM assistant_device_tool_calls WHERE user_id = ? ORDER BY id DESC",
            (self.user_id,)).fetchall()
        self.assertEqual((calls[0]["tool_name"], calls[0]["ok"]), ("dieter_find_tools", 1))
        self.store.revoke_token([t for t in self.store.tokens() if t["label"] == "Codex worker"][-1]["id"])
        self.assertEqual(self.client.post("/mcp", headers={"Authorization": f"Bearer {token}"}, json=body).status_code,
                         401)

    def test_device_token_never_overrides_a_valid_oauth_token(self):
        self.assertIsNone(self.store.connector_user("not-a-device-token"))

    def test_a_commit_becomes_a_note_and_a_lately_line(self):
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        token = self.store.create_token("t")
        r = self.post({"repo": self.repo, "branch": "main", "commits": [
            {"subject": "Add the trace panel", "sha": "a1", "files_changed": 3, "timestamp": 1}]}, token)
        self.assertEqual(r.json(), {"mapped": True, "project_id": self.project_id, "commits": 1})
        notes = [dict(n)["content"] for n in self.db.get_notes(self.project_id)]
        self.assertEqual(notes, [f"{self.repo}: 1 commit: Add the trace panel"])
        last = self.store.last_activity(self.project_id)
        self.assertEqual((last["repo"], last["subjects"]), (self.repo, ["Add the trace panel"]))
        # the Board's latest note reflects it, and the project page says so
        panel = [p for p in self.api.assistant_routes.board_store().panels() if p["id"] == self.project_id][0]
        self.assertIn("Add the trace panel", panel["latest"])
        self.assertTrue(panel["away"])
        self.signed_in()
        self.assertIn(f"Lately in {self.repo}", self.client.get(f"/projects/{self.project_id}").text)

    def test_a_github_repo_maps_by_its_name_and_other_repos_are_ignored(self):
        self.store.set_lives_in(self.project_id, f"github:Someone/{self.repo}")
        token = self.store.create_token("t")
        self.assertTrue(self.post({"repo": self.repo.upper(), "subject": "one", "sha": "b1"}, token).json()["mapped"])
        self.assertFalse(self.post({"repo": "unrelated-repo", "subject": "two"}, token).json()["mapped"])
        self.assertEqual(len(list(self.db.get_notes(self.project_id))), 1)

    def test_commits_within_ten_minutes_share_one_note_and_the_same_commit_counts_once(self):
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        t0 = 1_000_000.0
        for i, offset in enumerate((0, 120, 400)):
            self.store.record({"repo": self.repo, "subject": f"change {i}", "sha": f"s{i}"}, now=t0 + offset)
        self.store.record({"repo": self.repo, "subject": "change 2", "sha": "s2"}, now=t0 + 410)  # posted twice
        notes = [dict(n)["content"] for n in self.db.get_notes(self.project_id)]
        self.assertEqual(notes, [f"{self.repo}: 3 commits: change 0; change 1; change 2"])
        self.store.record({"repo": self.repo, "subject": "much later", "sha": "s9"}, now=t0 + 400 + 3600)
        notes = sorted(dict(n)["content"] for n in self.db.get_notes(self.project_id))
        self.assertEqual(len(notes), 2)
        self.assertIn(f"{self.repo}: 1 commit: much later", notes)

    def test_only_small_fields_are_read(self):
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        self.store.record({"repo": self.repo, "subject": "x" * 500, "diff": "SECRET DATA", "patch": "SECRET",
                           "commits": [{"subject": "y" * 500, "diff": "SECRET DATA", "files": ["a.csv"]}]})
        text = " ".join(dict(n)["content"] for n in self.db.get_notes(self.project_id))
        self.assertNotIn("SECRET", text)
        self.assertLess(len(text), 300)
        with self.assertRaises(repos.Invalid):
            self.store.record({"repo": "../etc", "subject": "x"})

    def test_a_claude_session_end_is_noted(self):
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        self.store.record({"repo": self.repo, "kind": "session", "commits": [{"subject": "Claude session ended", "sha": "z"}]})
        self.assertEqual([dict(n)["content"] for n in self.db.get_notes(self.project_id)],
                         [f"{self.repo}: a Claude session ended"])

    def test_always_on_skips_projects_that_live_elsewhere(self):
        self.db.add_recommended_action(self.project_id, "Do a thing")
        board = self.api.assistant_routes.board_store()
        self.assertIn(self.project_id, [p["id"] for p in project_builds.idle_projects(board)])
        self.store.set_lives_in(self.project_id, f"local:{self.repo}")
        self.assertNotIn(self.project_id, [p["id"] for p in project_builds.idle_projects(board)])
        from core import now as core_now

        # Studio's Now page lists these as "Work happens on your PC" (core.now.source: what Assistant registered).
        self.assertEqual([a["id"] for a in core_now.source("away")()], [self.project_id])
        self.store.set_lives_in(self.project_id, "dieter")
        self.assertIn(self.project_id, [p["id"] for p in project_builds.idle_projects(board)])


if __name__ == "__main__":
    unittest.main()
