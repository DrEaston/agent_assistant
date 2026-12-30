"""Offline acceptance for Studio #453. No external services, keys or installed CLI."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core.chat import routes
from core.chat.builds import Builds, pull_request_builder
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id
from scripts import deepseek_build_worker as worker


class Offline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")))
        system = {k: os.environ[k] for k in ("SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP") if k in os.environ}
        self.enterContext(patch.dict(os.environ, {**system, "OPENROUTER_API_KEY": "canary", "DIETER_BUILD_TOKEN": "private",
                                                 "CLOUDSDK_CONFIG": "canary", "OTHER_SECRET": "canary",
                                                 "OPENCODE_CONFIG_CONTENT": "canary"}, clear=True))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_guard_and_budget(self):
        self.assertEqual(worker.allowed_repo(worker.REPO, "local"), "local-repo-disallowed")
        for name in ("../repo", "some/private", worker.REPO + "/", "file:///x"):
            self.assertTrue(worker.allowed_repo(name))
        with patch.object(worker, "request") as send:
            send.return_value = io.BytesIO(b'{"private":true}')
            self.assertTrue(worker.allowed_repo(worker.REPO))
            for remaining in (None, -1, float("nan"), float("inf"), 12, True, "9", .5):
                data = {"limit": 10, "limit_remaining": remaining, "limit_reset": None}
                response = io.BytesIO(json.dumps({"data": data}).encode())
                response.headers = {}
                send.return_value = response
                if remaining == .5:
                    self.assertEqual(worker.budget(10), .5)
                else:
                    with self.assertRaises(ValueError):
                        worker.budget(10)
            self.assertEqual(send.call_args.args[0], worker.KEY_URL)

    def test_preflight_before_claim(self):
        job = dict(report_id=17, public_brief="Fix test", files=["tests/test_a.py"], test_image="sha256:"+"a"*64,
                   policy=worker.routing(worker.MODEL), model=worker.MODEL, cap_usd=1, prepaid_no_refill=True,
                   approved_until=time.time()+60, us_zdr_verified=True)
        with (patch.object(worker, "HOME", self.root), patch.object(worker, "api", return_value={}) as api,
              patch.object(worker, "allowed_repo", return_value=""), patch.object(worker, "run"),
              patch.object(worker.shutil, "which", return_value=str(self.root / "opencode.exe")),
              patch.object(worker, "budget", side_effect=[.49, .5]), patch.object(worker, "request") as send):
            worker.loop_once()
            api.assert_not_called()
            ticket = self.root / "deepseek-trial.json"
            ticket.write_text(json.dumps(job))
            worker.loop_once()  # US-only approval cannot authorize global inference.
            send.assert_not_called()
            job["zdr_verified"] = job.pop("us_zdr_verified")
            ticket.write_text(json.dumps(job))
            with patch.object(worker.shutil, "which", side_effect=lambda name: None if name == "docker.exe"
                              else str(self.root / name)):
                worker.loop_once()
                api.assert_not_called()
                send.assert_not_called()
            send.side_effect = lambda *_: io.BytesIO(json.dumps({"data": [{"id": worker.MODEL.split('/', 1)[1]}]}).encode())
            worker.loop_once()
            api.assert_not_called()
            worker.loop_once()
            self.assertEqual(api.call_args.args[1]["report_id"], 17)
            self.assertEqual(send.call_args.args[0], worker.GLOBAL + "/models")
            os.environ["DIETER_DEEPSEEK_ENDPOINT"] = worker.US
            self.assertIsNone(worker.preflight(job))
            job["us_zdr_verified"] = job.pop("zdr_verified")
            with patch.object(worker, "budget", return_value=.5):
                self.assertIsNotNone(worker.preflight(job))
            self.assertEqual(send.call_args.args[0], worker.US + "/models")

    def test_launcher_resolution_and_isolated_node_path(self):
        cmd = str(self.root / "npm folder" / "opencode.cmd")
        exe = str(self.root / "opencode.exe")
        node = self.root / "node" / "node.exe"
        paths = {"opencode.exe": exe, "opencode.cmd": cmd, "node.exe": str(node), cmd: cmd}
        with patch.object(worker.shutil, "which", side_effect=paths.get):
            self.assertEqual(worker.opencode_path(), exe)
            os.environ["DIETER_OPENCODE"] = cmd
            self.assertEqual(worker.opencode_path(), cmd)
            os.environ["DIETER_OPENCODE"] = "missing"
            self.assertIsNone(worker.opencode_path())
            del os.environ["DIETER_OPENCODE"], paths["opencode.exe"]
            self.assertEqual(worker.opencode_path(), cmd)
            os.environ["PATH"] = "canary"
            env = worker.agent_env(self.root, worker.MODEL, "loopback", cmd)
            self.assertEqual(env["PATH"], str(node.parent))
            self.assertNotIn("canary", str(env))
            paths["opencode.cmd"] = "relative.cmd"
            self.assertIsNone(worker.opencode_path())

    @unittest.skipUnless(os.name == "nt", "Windows npm launcher")
    def test_cmd_with_spaces_runs_without_credentials(self):
        shim = self.root / "npm folder" / "opencode.cmd"
        shim.parent.mkdir()
        shim.write_text("@echo off\nif defined OPENROUTER_API_KEY exit /b 1\n"
                        "if defined DIETER_BUILD_TOKEN exit /b 1\necho %1\n")
        os.environ.update(DIETER_OPENCODE=str(shim), PATHEXT=".EXE;.CMD")
        exe = worker.opencode_path()
        self.assertEqual(exe, str(shim))
        env = worker.agent_env(self.root, worker.MODEL, "loopback", exe)
        output = worker.run([exe, "run"], self.root, time.monotonic()+10, threading.Event(), env)
        self.assertEqual(output.strip(), "run")

    def test_endpoint_and_provider_guards(self):
        with patch.object(worker, "request") as send:
            body = {"model": worker.MODEL.split("/", 1)[1], "messages": []}
            for bad in ("http://openrouter.ai/api/v1", worker.US + "@example.org", "https://example.org"):
                os.environ["DIETER_DEEPSEEK_ENDPOINT"] = bad
                with self.assertRaises(ValueError):
                    worker.inference(body, worker.MODEL)
            send.assert_not_called()
            os.environ["DIETER_DEEPSEEK_ENDPOINT"] = worker.US + "/"
            os.environ["DIETER_DEEPSEEK_PROVIDER_IGNORE"] = "Extra, other"
            worker.inference(body, worker.MODEL)
            self.assertEqual(send.call_args.args[0], worker.US + "/chat/completions")
            self.assertEqual(send.call_args.args[2]["provider"]["ignore"], ["Extra", "other", "DeepSeek"])
            for key, bad in (("ONLY", "deepseek/foo"), ("IGNORE", "bad slug"), ("ONLY", "one,")):
                with patch.dict(os.environ, {"DIETER_DEEPSEEK_PROVIDER_" + key: bad}):
                    with self.assertRaises(ValueError):
                        worker.routing(worker.MODEL)

    def test_installer_uses_saved_key_before_prompt_and_warns_about_docker(self):
        script = Path("scripts/install_deepseek_worker.ps1").read_text()
        self.assertLess(script.index('Read("DieterOpenRouterKey")'), script.index("Read-Host"))
        for token in ("CredReadW", "CredFree(ptr)", "opencode.exe", "opencode.cmd", "DIETER_OPENCODE",
                      "deepseek-opencode.txt", "docker.exe -ErrorAction SilentlyContinue", "Write-Warning"):
            self.assertIn(token, script)

    def test_installer_bootstraps_only_a_missing_build_token_reader(self):
        script = Path("scripts/install_deepseek_worker.ps1").read_text()
        self.assertLess(script.index("New-Item -ItemType Directory -Force $WorkerHome"), script.index("Copy-Item"))
        before, bootstrap = script.split(r'if (-not (Test-Path -LiteralPath "$WorkerHome\read_token.ps1")) {')
        bootstrap, after = bootstrap.split("\n}", 1)
        self.assertLess(before.index("class DieterCredential"), before.index('Read("DieterOpenRouterKey")'))
        self.assertLess(bootstrap.index('[DieterCredential]::Read("DieterBuildToken")'),
                        bootstrap.index('Read-Host "Dieter build token" -AsSecureString'))
        self.assertIn('if (-not $token.Length) { throw', bootstrap)
        self.assertIn(r'$token | ConvertFrom-SecureString | Set-Content -LiteralPath "$WorkerHome\build_token.dpapi"',
                      bootstrap)
        self.assertIn(r'Get-Content -LiteralPath "$PSScriptRoot\build_token.dpapi" | ConvertTo-SecureString', bootstrap)
        self.assertIn(r'Set-Content -LiteralPath "$WorkerHome\read_token.ps1"', bootstrap)
        self.assertEqual(bootstrap.count("$token.Dispose()"), 2)
        for item in ("DieterBuildToken", "build_token.dpapi", r"$WorkerHome\read_token.ps1"):
            self.assertNotIn(item, before + after)
        self.assertIn(r'$env:DIETER_BUILD_TOKEN = (& "$PSScriptRoot\read_token.ps1")', after)

    def test_effective_inference(self):
        os.environ["DIETER_DEEPSEEK_PROVIDER_ONLY"] = "us-one,us-two"
        with patch.object(worker, "request") as send:
            body = {"model": worker.MODEL.split('/', 1)[1], "messages": [{"role": "user", "content": "public"}],
                    "provider": {"zdr": False}, "plugins": ["web"], "models": ["fallback"]}
            worker.inference(body, worker.MODEL)
            url, headers, payload = send.call_args.args
            self.assertEqual(url, "https://openrouter.ai/api/v1/chat/completions")
            self.assertEqual(payload["model"], body["model"])
            self.assertEqual(payload["provider"], {"zdr": True, "allow_fallbacks": False,
                                                   "data_collection": "deny", "ignore": ["DeepSeek"],
                                                   "only": ["us-one", "us-two"]})
            self.assertFalse({"plugins", "models"} & payload.keys())
            with self.assertRaises(ValueError):
                worker.inference(dict(body, model="auto"), worker.MODEL)
            with self.assertRaises(ValueError):
                worker.routing("openrouter/openrouter/auto")

    def test_no_credentials_or_tool_access(self):
        env = worker.agent_env(self.root, worker.MODEL, "http://127.0.0.1:1234")
        config = Path(env["OPENCODE_CONFIG"]).read_text()
        for secret in ("canary", "private"):
            self.assertNotIn(secret, str(env) + config)
        rules = json.loads(config)["permission"]
        self.assertEqual(rules["*"], "deny")
        for path in worker.PROTECTED + ["tests/../x.py", "apps/kitchen/thanksgiving/test.py"]:
            with self.assertRaises(ValueError):
                worker.safe_path(self.root, path)
        for path in worker.PROTECTED:
            self.assertEqual(rules["edit"][path], "deny")
        installer = Path("scripts/install_deepseek_worker.ps1").read_text()
        for item in ("ConvertFrom-SecureString", "read_openrouter_key.ps1", "-Disable", "-AllowStartIfOnBatteries",
                     "-DontStopIfGoingOnBatteries", "Dieter DeepSeek worker"):
            self.assertIn(item, installer)
        for item in ("DIETER_DEVICE_TOKEN", "DIETER_LOCAL_REPOS"):
            self.assertNotIn(item, installer)

    def test_usage(self):
        raw = json.dumps(dict(type="step_finish", part=dict(id="a", cost=.23, tokens=dict(input=10, output=4,
                                                                                         cache={"read": 8}))))
        result = worker.usage("bad\n" + raw + "\n" + raw, 1, .5)
        self.assertEqual((result["input_tokens"], result["cache_read"], result["usd"]), (10, 8, .23))
        self.assertIsNone(result["cache_write"])
        self.assertEqual(worker.usage("", 1, .5)["source"], "estimate")
        self.assertIsNone(worker.usage("{}", None, None)["usd"])

    def test_trusted_wrapper_publishes_only_tested_files_and_accounts_before_reply(self):
        paths = ["core/example.py", "tests/test_example.py"]
        job = dict(report_id=21, files=paths, public_brief="Example", cap_usd=5,
                   test_image="local", approved_until=time.time()+120)
        tree = self.root / "deepseek-build-5"
        (self.root / "check_public_files.py").write_text("trusted")
        calls = []

        def fake(cmd, cwd, *args, **kw):
            calls.append(cmd)
            if cmd[:3] == ["git", "remote", "get-url"]:
                return f"https://github.com/{worker.REPO}.git"
            if cmd[:3] == ["git", "worktree", "add"]:
                for folder in ("scripts", "tests", "core"):
                    (tree / folder).mkdir(parents=True)
                (tree / "scripts/check_public_files.py").write_text("trusted")
            if cmd[0] == "agent":
                self.assertNotIn("private", str(kw))
                return json.dumps({"type": "text", "part": {"text": json.dumps(dict.fromkeys(paths, "pass"))}})
            if "--name-only" in cmd:
                return "\0".join(paths) + "\0"
            if cmd[0] == "gh":
                return "https://github.com/example/public/pull/12"
            return ""

        def post(path, body, attempt):
            self.assertEqual(attempt, "lease")
            if body is None:
                return {"build_id": 5, "report_id": 21, "repo": worker.REPO}
            if path.endswith("/token-usage"):
                self.assertEqual(body["outcome"], "submitted")
                return {"saved": True}
            return {"ok": True, "status": "working"}

        with (patch.object(worker, "run", side_effect=fake), patch.object(worker, "api", side_effect=post) as api,
              patch.object(worker, "HOME", self.root), patch.object(worker, "budget", return_value=1),
              patch.object(worker, "allowed_repo", return_value=""), patch.object(worker, "relay") as relay):
            relay.return_value.__enter__.return_value = "http://127.0.0.1:1"
            outcome = worker.build(job, {"build": 5, "attempt": "lease"}, (worker.MODEL, worker.REPO, "agent", 1, 2))
            self.assertEqual(outcome, "submitted")
            self.assertTrue(any("--network=none" in c for c in calls))
            self.assertTrue(api.call_args_list[-2].args[0].endswith("/token-usage"))
            self.assertEqual(api.call_args.args[1]["pull_request"], 12)

    def test_lease_loss_kills_tree(self):
        lost = threading.Event()
        def timeout(*args, **kwargs):
            lost.set()
            raise subprocess.TimeoutExpired([], 1)
        with (patch.object(subprocess, "Popen") as popen, patch.object(subprocess, "run") as kill,
              patch.object(os, "killpg", create=True) as group):
            popen.return_value.communicate.side_effect = timeout
            with self.assertRaises(TimeoutError):
                worker.run(["cli"], self.root, time.monotonic()+10, lost)
            self.assertTrue(kill.called or group.called)
            popen.return_value.wait.assert_called_once()


class Lane(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")))
        folder = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        db = Database(str(Path(folder) / "test.db"))
        db.init()
        self.addCleanup(db.conn.close)
        self.addCleanup(reset_current_user_id, set_current_user_id(1))
        self.b = Builds(db, ChatStore(db), dispatch=lambda *_: None)
        self.enterContext(patch.object(routes, "builds", return_value=self.b))
        self.enterContext(patch.object(routes.chat_builds, "token_ok", return_value=True))

    def queue(self, repo=""):
        now = time.time()
        row = self.b._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,model,builder_lane,repo) "
            "VALUES (1,1,'private','queued',?,?,'deepseek','deepseek',?)", (now, now, repo))
        self.b.db._commit()
        return row.lastrowid

    def test_claim_fencing_usage_retry_and_timeline(self):
        wrong, good = self.queue("other/private"), self.queue()
        self.b.pause_deepseek(1)
        self.assertIsNone(self.b.runner_claim("deepseek", "one"))
        self.b.change_runner_pause(1, "deepseek", "clear", "all", "test", "resume", "test")
        row = self.b.runner_claim("deepseek", "one", worker.MODEL)
        self.assertEqual(row["id"], good)
        self.assertEqual(self.b._row(wrong)["status"], "queued")
        self.queue()
        self.assertIsNone(self.b.runner_claim("deepseek", "two"))
        token = row["lease_token"]
        self.assertNotIn("request", routes.build_read(good, "key", "one", token))
        data = dict(provider="deepseek", model=worker.MODEL, usd=.3, elapsed=20, outcome="failed", source="reported")
        self.assertTrue(routes.build_token_usage(good, data, "key", "one", token)["saved"])
        self.assertFalse(routes.build_token_usage(good, data, "key", "one", token)["saved"])
        self.b._set(good, lease_until=time.time()-10)
        self.assertTrue(self.b.fence(good, "one", token))
        second = self.b.runner_claim("deepseek", "two", worker.MODEL)
        self.assertEqual(second["id"], good)
        self.assertFalse(self.b.save_deepseek_usage(good, "one", token, data))
        self.assertTrue(self.b.save_deepseek_usage(good, "two", second["lease_token"], data))
        self.b._set(good, pull_request=23)
        for group in ("trial", "report", "pr", "build"):
            self.assertEqual(self.b.deepseek_usage(1, group)[0]["usd"], .6)
        self.assertEqual(pull_request_builder("deepseek/fix", ""), "deepseek")
        self.assertEqual(pull_request_builder("fix", "Built by: DeepSeek"), "deepseek")

    def test_simultaneous_checkins_share_one_slot(self):
        first = self.queue()
        second = self.queue()
        self.b._set(second, chat_id=2)
        barrier = threading.Barrier(2)

        def take(name):
            token = set_current_user_id(1)
            try:
                barrier.wait(timeout=10)
                return self.b.runner_work("deepseek", {"worker_id": name, "model": worker.MODEL})["build"]
            finally:
                reset_current_user_id(token)

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(take, ("one", "two"))), [first, None])
        self.assertTrue(self.b.deepseek_alive(1))
        self.assertEqual(self.b._row(second)["status"], "queued")

    def test_forged_capabilities(self):
        self.queue()
        for current in (({"pc_repo"}, ""), ({"dieter_connector"}, ""), (set(), "local"), None):
            with patch.object(self.b, "_requirements_for", return_value=current):
                self.assertIsNone(self.b.runner_claim("deepseek", "one", capabilities={
                    "on_pc": True, "dieter_connector": True, "local_repos": ["local"]}))
