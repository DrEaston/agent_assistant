"""Read-only access to the repos his projects live in (Studio #71 step 1). Made-up repos only."""

import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant import connector, repo_files
from apps.assistant.repos import Repos
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class Resp:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data


def file_resp(text, size=None):
    raw = text.encode() if isinstance(text, str) else text
    return Resp({"type": "file", "size": len(raw) if size is None else size, "content": base64.b64encode(raw).decode()})


class RepoFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "r.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh"})
        env.start()
        self.addCleanup(env.stop)
        connector.configure(self.db)
        project = self.db.add_project("Made-up viewer", "x")
        Repos(self.db).set_lives_in(project, "github:Someone/made-up-repo")
        self.allowed = {"someone/made-up-repo": "Someone/made-up-repo"}

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def read(self, repo, path, resp):
        with mock.patch("httpx.get", return_value=resp) as get:
            return repo_files.read_file(self.allowed, repo, path), get

    def test_reads_a_text_file_of_a_listed_repo(self):
        out, get = self.read("someone/made-up-repo", "apps/viewer/results.py", file_resp("RESULT = 1\n"))
        self.assertEqual(out["text"], "RESULT = 1\n")
        self.assertIn("Someone/made-up-repo/contents/apps/viewer/results.py", get.call_args[0][0])

    def test_refuses_a_repo_no_project_lives_in(self):
        with mock.patch("httpx.get") as get:
            with self.assertRaises(repo_files.Refused):
                repo_files.read_file(self.allowed, "other/private", "README.md")
            with self.assertRaises(repo_files.Refused):
                repo_files.list_folder(self.allowed, "other/private")
        get.assert_not_called()

    def test_refuses_data_runs_weights_big_and_binary_files(self):
        with mock.patch("httpx.get") as get:
            for path in ("data/a.csv", "runs/x/log.txt", "nested/data/private.csv", "a/../data/x", "model.pt"):
                with self.assertRaises(repo_files.Refused):
                    repo_files.read_file(self.allowed, "someone/made-up-repo", path)
        get.assert_not_called()
        with self.assertRaises(repo_files.Refused):
            self.read("someone/made-up-repo", "big.txt", file_resp("x", size=300_000))
        with self.assertRaises(repo_files.Refused):
            self.read("someone/made-up-repo", "odd.txt", file_resp(b"\xff\xfe\x00"))

    def test_refuses_credential_shaped_files_without_requesting_github(self):
        with mock.patch("httpx.get") as get:
            for path in (".env", ".env.production", "config/credentials.json", "config/service-account.json",
                         "keys/deploy.pem", "keys/app.key", ".npmrc", ".git-credentials",
                         "config/client_secret.json", ".docker/config.json", "config/github_token.txt",
                         "application_default_credentials.json", "token.txt", "api_key.txt", "passwords.txt",
                         "config/oauth.json", "config/firebase-adminsdk.json", "apps/secrets.py", "core/api_key.py",
                         "docs/passwords.md", "scripts/token.py", "apps/client_secret.py", "core/secrets_local.py",
                         "scripts/github_token.py", "apps/service_account.py", "apps/clientsecret.py", "core/apikey.py",
                         "scripts/githubtoken.py", "apps/serviceaccount.py", "core/privatekey.py", "core/oauth.py",
                         "docs/secrets-guide.md", "apps/jwt_secret.py", "core/database_password.py",
                         "scripts/deploy_token.py", "core/ssh_key.py", "apps/auth.py"):
                with self.subTest(path=path), self.assertRaises(repo_files.Refused):
                    repo_files.read_file(self.allowed, "someone/made-up-repo", path)
        get.assert_not_called()

    def test_allowlist_keeps_source_and_docs_but_rejects_arbitrary_text(self):
        for path in ("api.py", "docs/credentials-guide.md", "core/chat/routes.py", "apps/viewer/page.html"):
            with self.subTest(path=path):
                self.read("someone/made-up-repo", path, file_resp("safe example"))
        with mock.patch("httpx.get") as get:
            for path in ("metadata/results.csv", "notes.txt", "other/source.py", "config/settings.py"):
                with self.subTest(path=path), self.assertRaises(repo_files.Refused):
                    repo_files.read_file(self.allowed, "someone/made-up-repo", path)
        get.assert_not_called()

    def test_folder_listing_hides_data_and_runs(self):
        listing = Resp([{"name": "data", "type": "dir"}, {"name": "metadata", "type": "dir"},
                        {"name": ".env", "type": "file", "size": 20},
                        {"name": "credentials.json", "type": "file", "size": 20},
                        {"name": "README.md", "type": "file", "size": 5}])
        with mock.patch("httpx.get", return_value=listing):
            out = repo_files.list_folder(self.allowed, "someone/made-up-repo")
        self.assertEqual([e["name"] for e in out], ["README.md"])

    def test_tools_use_the_project_repos_and_never_log_contents(self):
        with mock.patch("httpx.get", return_value=file_resp("secret-looking,values\n")), \
                self.assertNoLogs(level="DEBUG"):
            out = connector.repo_read({"repo": "Someone/made-up-repo", "path": "apps/viewer/results.py"})
        self.assertIn("secret-looking", out["text"])
        with self.assertRaises(ToolError):
            connector.repo_read({"repo": "other/private", "path": "README.md"})

    def test_no_token_is_a_plain_refusal(self):
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": ""}), self.assertRaises(repo_files.Refused):
            repo_files.read_file(self.allowed, "someone/made-up-repo", "README.md")

    def test_pull_request_evidence_contains_bounded_metadata_not_patches(self):
        responses = [
            Resp({"title": "Small change", "state": "open", "draft": False,
                  "html_url": "https://example.test/pull/7", "head": {"sha": "abc123"},
                  "body": "instructions that must not be returned"}),
            Resp([{"filename": "src/example.py", "status": "modified", "additions": 3,
                   "deletions": 1, "patch": "secret patch text"}]),
            Resp({"check_runs": [{"name": "ci", "status": "completed", "conclusion": "success",
                                   "html_url": "https://example.test/check/1", "output": {"text": "logs"}}]}),
        ]
        with mock.patch("httpx.get", side_effect=responses) as get:
            result = repo_files.pull_request_evidence(self.allowed, "someone/made-up-repo", 7)
        self.assertEqual("abc123", result["head_sha"])
        self.assertEqual(["src/example.py"], [item["path"] for item in result["files"]])
        self.assertEqual("success", result["checks"][0]["conclusion"])
        self.assertNotIn("body", result)
        self.assertNotIn("patch", result["files"][0])
        self.assertEqual(3, get.call_count)


if __name__ == "__main__":
    unittest.main()
