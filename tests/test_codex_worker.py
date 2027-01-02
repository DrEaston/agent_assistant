"""The Codex build worker's command lines and clean-up, with Codex and Dieter faked (Studio #72, step 3)."""

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.worker_fakes import isolate_worker

SPEC = importlib.util.spec_from_file_location("codex_build_worker", Path(__file__).parent.parent / "scripts" / "codex_build_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class Done:
    def __init__(self, code=0, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


class AcademyWorkerTests(unittest.TestCase):
    def test_only_direct_quest_tools_preapproved_in_both_launch_modes(self):
        env = {"GITHUB_REPOSITORY": worker.REPO, "DIETER_DEVICE_TOKEN": "fake-secret"}
        names = ["academy_campaign_read", "academy_quest_review_queue",
                 "academy_quest_review", "academy_quest_propose"]
        expected = {"url": "https://askdieter.ai/mcp", "bearer_token_env_var": "DIETER_DEVICE_TOKEN",
                    "enabled_tools": names, **{f"tools.{name}.approval_mode": "approve" for name in names}}
        with mock.patch.object(worker, "codex_exe", return_value="codex"), \
                mock.patch.object(worker.subprocess, "Popen", side_effect=OSError("stop")) as launch:
            batch = worker.codex_command(".", env)
            with self.assertRaisesRegex(OSError, "stop"):
                worker.run_interactive(1, "token", ".", env, "prompt", 30)
        for command in (batch, launch.call_args.args[0]):
            self.assertNotIn("fake-secret", str(command))
            settings = {}
            for i, arg in enumerate(command):
                if arg == "-c" and command[i + 1] != "sandbox_workspace_write.network_access=true":
                    key, value = command[i + 1].split("=", 1)
                    self.assertTrue(key.startswith("mcp_servers.dieter_academy."))
                    settings[key.removeprefix("mcp_servers.dieter_academy.")] = json.loads(value)
            self.assertEqual(settings, expected)

    def test_no_academy_overrides_without_device_or_in_other_checkouts(self):
        self.assertEqual(worker.academy_options({"GITHUB_REPOSITORY": worker.REPO}), [])
        for repo in ({"GITHUB_REPOSITORY": "example/other"},
                     {"GITHUB_REPOSITORY": worker.REPO, "DIETER_LOCAL_REPO": "local"}):
            self.assertEqual(worker.academy_options(dict(repo, DIETER_DEVICE_TOKEN="fake")), [])


class GpuTests(unittest.TestCase):
    def setUp(self):
        worker._probe_nvidia.cache_clear()
        self.addCleanup(worker._probe_nvidia.cache_clear)

    @mock.patch.object(worker.subprocess, "run")
    def test_gpu_overrides_skip_probe(self, run):
        for value in ("1", " TRUE ", "yes", "0", "false", "No", "unknown"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"DIETER_WORKER_GPU": value}):
                self.assertEqual(worker.capabilities()["gpu"], value in ("1", " TRUE ", "yes"))
        run.assert_not_called()

    @mock.patch.object(worker.shutil, "which", return_value="C:/tools/nvidia-smi.exe")
    @mock.patch.object(worker.subprocess, "run", return_value=Done(out="GPU 0: NVIDIA\n"))
    def test_gpu_probe_cached_across_slots(self, run, _which):
        with mock.patch.dict(os.environ, {"DIETER_WORKER_GPU": ""}):
            self.assertTrue(worker.capabilities(1)["gpu"])
            del os.environ["DIETER_WORKER_GPU"]
            self.assertTrue(worker.capabilities(2)["gpu"])
            os.environ["DIETER_WORKER_GPU"] = "0"
            self.assertFalse(worker.capabilities()["gpu"])
        run.assert_called_once_with(["C:/tools/nvidia-smi.exe", "-L"], capture_output=True, text=True,
                                    errors="replace", timeout=8,
                                    creationflags=getattr(worker.subprocess, "CREATE_NO_WINDOW", 0))

    @mock.patch.object(worker.shutil, "which", return_value=None)
    def test_gpu_detection_failures_retry_after_ttl(self, _which):
        for result in (FileNotFoundError(), worker.subprocess.TimeoutExpired("nvidia-smi", 8),
                       Done(1, "GPU 0: NVIDIA"), Done(out="No devices found"), Done(out="GPU   "), Done()):
            worker._probe_nvidia.cache_clear()
            with self.subTest(result=result), mock.patch.dict(os.environ, {"DIETER_WORKER_GPU": ""}), \
                    mock.patch.object(worker.time, "monotonic", side_effect=[100, 150, 500]), \
                    mock.patch.object(worker.subprocess, "run",
                                      side_effect=[result, Done(out="GPU 0: NVIDIA")]) as run:
                self.assertFalse(worker.capabilities()["gpu"])
                self.assertFalse(worker.capabilities()["gpu"])  # inside the TTL: no new probe
                run.assert_called_once()
                self.assertTrue(worker.capabilities()["gpu"])  # TTL passed: retried and found
                self.assertTrue(worker.capabilities()["gpu"])  # positive result stays cached
                self.assertEqual(run.call_count, 2)

    def test_windows_fallback_paths_used_when_not_on_path(self):
        env = {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files"}
        wanted = [str(Path(env["SystemRoot"]) / "System32" / "nvidia-smi.exe"),
                  str(Path(env["ProgramFiles"]) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")]
        with mock.patch.dict(os.environ, env), mock.patch.object(worker.shutil, "which", return_value=None), \
                mock.patch.object(worker.Path, "is_file", autospec=True,
                                  side_effect=lambda p: str(p) in wanted):
            self.assertEqual(worker._nvidia_smi_candidates(), wanted)
        worker._probe_nvidia.cache_clear()
        calls = []

        def fake_run(cmd, **_kw):
            calls.append(cmd[0])
            if cmd[0] == wanted[0]:
                raise OSError("blocked")
            return Done(out="GPU 0: NVIDIA")

        with mock.patch.dict(os.environ, dict(env, DIETER_WORKER_GPU="")), \
                mock.patch.object(worker.shutil, "which", return_value=None), \
                mock.patch.object(worker.Path, "is_file", autospec=True, side_effect=lambda p: str(p) in wanted), \
                mock.patch.object(worker.subprocess, "run", side_effect=fake_run):
            self.assertTrue(worker.capabilities()["gpu"])
        self.assertEqual(calls, wanted)

    def test_installer_gpu_switches_and_shared_probe(self):
        text = (Path(worker.__file__).parent / "install_codex_worker.ps1").read_text()
        for snippet in ('[switch]$Gpu', '[switch]$NoGpu', 'if ($Gpu) { $gpuSetting = "1" }',
                        'elseif ($NoGpu) { $gpuSetting = "0" }', 'Get-Command nvidia-smi',
                        '"codex_build_worker.py") --detect-gpu', '`$env:DIETER_WORKER_GPU =',
                        '$gpuLine\n& "$python" "$worker"'):
            self.assertIn(snippet, text)


class WorkerTests(unittest.TestCase):
    _interactive = staticmethod(worker.run_interactive)

    def test_app_server_turn_steers_same_build(self):
        sent = []
        events = iter([
            {"id": 1, "result": {}},
            {"id": 2, "result": {"account": {"type": "chatgpt"}}},
            {"id": 3, "result": {"thread": {"id": "thread-42"}}},
            {"id": 4, "result": {"turn": {"id": "turn-42"}}},
            {"id": 5, "result": {}},
            {"method": "thread/tokenUsage/updated", "params": {"threadId": "thread-42", "model": "gpt-codex",
                "tokenUsage": {"total": {"inputTokens": 100, "cachedInputTokens": 80,
                                           "outputTokens": 12, "reasoningOutputTokens": 7}}}},
            {"method": "turn/completed", "params": {"threadId": "thread-42",
                                                    "turn": {"id": "turn-42", "status": "completed"}}},
        ])
        notes = []
        telemetry = []
        outcome = worker.interactive_turn(sent.append, lambda _: next(events),
                                          lambda: {"messages": ["Use the existing tests"]},
                                          notes.append, worker.HOME, "Initial build", worker.time.monotonic() + 30,
                                          telemetry.append)
        self.assertEqual(outcome, "completed")
        self.assertEqual(notes, ["Started Codex session thread-42"])
        steer = sent[-1]
        self.assertEqual(steer["method"], "turn/steer")
        self.assertEqual(steer["params"]["expectedTurnId"], "turn-42")
        self.assertEqual(steer["params"]["input"][0]["text"], "Use the existing tests")
        self.assertEqual((100, 80, 12, 7), tuple(telemetry[0][name] for name in
                         ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")))
        self.assertEqual(("thread-42", "gpt-codex", "completed"),
                         (telemetry[0]["session_id"], telemetry[0]["model"], telemetry[0]["outcome"]))

    def test_missing_app_server_counters_are_reported_unavailable(self):
        sent = []
        events = iter([
            {"id": 1, "result": {}}, {"id": 2, "result": {"account": {"type": "chatgpt"}}},
            {"id": 3, "result": {"thread": {"id": "thread-no-counts"}}},
            {"id": 4, "result": {"turn": {"id": "turn-1"}}},
            {"method": "turn/completed", "params": {"threadId": "thread-no-counts",
                                                       "turn": {"id": "turn-1", "status": "failed",
                                                                "error": {"message": "unsupported model"}}}},
        ])
        telemetry = []
        observed = {}
        outcome = worker.interactive_turn(sent.append, lambda _: next(events), lambda: {}, lambda line: None,
                                          worker.HOME, "Build", worker.time.monotonic() + 30, telemetry.append,
                                          observed)
        self.assertEqual("failed", outcome)
        self.assertEqual("unsupported model", observed["error"])
        self.assertEqual("unavailable", telemetry[0]["availability"])
        self.assertNotIn("input_tokens", telemetry[0])

    def setUp(self):
        isolate_worker(self, worker)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        for name, value in (("HOME", root), ("CLONE", root / "clone"), ("LOG", root / "w.log")):
            p = mock.patch.object(worker, name, value)
            p.start()
            self.addCleanup(p.stop)
        (root / "clone" / ".git").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"DIETER_CODEX": "codex", "DIETER_WORKER_GPU": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_studio_121_codex_is_found_on_path_or_in_the_desktop_app(self):
        with mock.patch.dict(os.environ, {"DIETER_CODEX": ""}), mock.patch.object(worker.shutil, "which",
                                                                                 return_value="/bin/codex"):
            self.assertEqual(worker.codex_exe(), "/bin/codex")
        folder = Done(out=str(Path(self.tmp.name)) + "\n")
        with mock.patch.dict(os.environ, {"DIETER_CODEX": ""}), \
                mock.patch.object(worker.shutil, "which", return_value=None), \
                mock.patch.object(worker.sys, "platform", "win32"), \
                mock.patch.object(worker.subprocess, "run", return_value=folder):
            exe = Path(self.tmp.name) / "app" / "resources" / "codex.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")
            self.assertEqual(worker.codex_exe(), str(exe))

    def test_the_installer_runs_past_the_script_policy_and_reads_the_token_right(self):
        text = (Path(__file__).parent.parent / "scripts" / "install_codex_worker.ps1").read_text()
        self.assertIn("-ExecutionPolicy Bypass", text)
        self.assertIn("ReadInt32($p,32)", text)
        self.assertIn("ReadIntPtr($p,40)", text)
        self.assertIn('"dieter-research", "calcium-explorer", "residency-study"', text)
        self.assertIn("DieterDeviceToken", text)
        self.assertIn("Get-AppxPackage OpenAI.Codex", text)
        self.assertIn("--bearer-token-env-var DIETER_DEVICE_TOKEN", text)
        self.assertIn("The worker will still be installed", text)
        self.assertIn("A Codex build is running", text)

    def test_a_second_worker_cannot_acquire_the_instance_guard(self):
        probe = worker.socket.socket(worker.socket.AF_INET, worker.socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with mock.patch.object(worker, "INSTANCE_PORT", port):
            first = worker.single_instance_socket()
            self.assertIsNotNone(first)
            try:
                self.assertIsNone(worker.single_instance_socket())
            finally:
                first.close()

    def test_build_marker_exists_only_while_a_build_is_running(self):
        seen = []
        ordinary = self.runner()

        def run(cmd, cwd, env=None, **kw):
            seen.append(worker.build_marker().exists())
            return ordinary(cmd, cwd, env, **kw)

        self.assertEqual(worker.build(17, run, "t"), "replied")
        self.assertTrue(any(seen))
        self.assertFalse(worker.build_marker().exists())

    def test_checkin_advertises_only_configured_approved_slugs_and_no_paths(self):
        sent = []
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return b'{"build": 9, "local_repo": "dieter-research"}'
        def open_request(request, timeout):
            sent.append(json.loads(request.data))
            return Response()
        value = json.dumps({"dieter-research": str(Path(self.tmp.name) / "private"),
                            "not-approved": "C:/secret"})
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t", "DIETER_LOCAL_REPOS": value,
                                          "DIETER_DEVICE_TOKEN": "device", "DIETER_WORKER_GPU": "0"}), \
                mock.patch.object(worker.socket, "gethostname", return_value="curtis_laptop"), \
                mock.patch.object(worker.urllib.request, "urlopen", open_request):
            self.assertEqual(worker.checkin(), (9, "", "dieter-research", ""))
        self.assertEqual(sent[0], {"worker_id": "curtis_laptop", "dieter_repo": True,
                                   "local_repos": ["dieter-research"],
                                   "dieter_connector": True, "gpu": False, "attempts": True})
        self.assertNotIn("private", json.dumps(sent))

    def test_studio_149_build_callbacks_identify_the_worker(self):
        sent = []
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return b'{}'
        def open_request(request, timeout):
            sent.append(json.loads(request.data))
            return Response()
        with mock.patch.object(worker.socket, "gethostname", return_value="machine-a"), \
                mock.patch.object(worker.urllib.request, "urlopen", open_request):
            worker.build_api(12, "token", body={"status": "working"})
        self.assertEqual(sent, [{"status": "working", "worker_id": "machine-a"}])

    def runner(self, reply=True, codex_out=""):
        def run(cmd, cwd, env=None, **kw):
            self.calls.append((cmd, env, kw))
            if cmd[:3] == ["git", "worktree", "add"]:
                wt = Path(cmd[-2])
                (wt / "docs").mkdir(parents=True)
                (wt / "docs" / "build_prompt.md").write_text("intro\n\n---\n\nDo the build.\n")
            if cmd[0] == "codex" and reply:
                (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text("{}")
            return Done(out=codex_out)
        return run

    def test_a_build_runs_codex_in_its_own_worktree_and_cleans_up(self):
        ordinary = self.runner()
        def run(cmd, cwd, env=None, **kw):
            if cmd[:3] == ["gh", "auth", "token"]:
                self.calls.append((cmd, env, kw))
                return Done(out="gho_dieter\n")
            return ordinary(cmd, cwd, env, **kw)
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t"}):
            self.assertEqual(worker.build(7, run, "t"), "replied")
        cmds = [c[0] for c in self.calls]
        codex = next(c for c in self.calls if c[0][0] == "codex")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", codex[0])
        self.assertEqual(codex[2]["input"], "Do the build.")
        self.assertEqual(codex[1]["BUILD_ID"], "7")
        self.assertEqual(codex[1]["GH_TOKEN"], "gho_dieter")
        self.assertTrue(any(c[-1] == "fetch" for c in cmds))
        self.assertTrue(any(c[-1] == "reply" for c in cmds))
        self.assertTrue(any(c[:3] == ["git", "worktree", "remove"] for c in cmds))
        self.assertFalse((worker.HOME / "codex-build-7").exists())
        self.assertTrue(all(str(worker.CLONE) not in c[0][-1] or c[0][0] == "git" for c in self.calls if c[0][0] == "codex"))

    def test_studio_076_other_repo_build_uses_its_clone_and_dieter_prompt(self):
        def run(cmd, cwd, env=None, **kw):
            self.calls.append((cmd, env, kw))
            if cmd[:3] == ["git", "symbolic-ref", "--short"]:
                return Done(out="origin/master\n")
            if cmd[:2] == ["git", "show"]:
                return Done(out="x\n---\nOther repo prompt.\n" if cmd[2].endswith(".md") else "print('script')")
            if cmd[:3] == ["gh", "auth", "token"]:
                return Done(out="gho_x\n")
            if cmd[:3] == ["git", "worktree", "add"]:
                Path(cmd[-2]).mkdir(parents=True)
            if cmd[0] == "codex":
                (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text("{}")
            return Done()
        self.assertEqual(worker.build(11, run, "t", repo="Owner/some-repo"), "replied")
        add = next(c for c in self.calls if c[0][:3] == ["git", "worktree", "add"])
        self.assertEqual(add[0][-1], "origin/master")
        clones = [c[0][-1] for c in self.calls if c[0][:2] == ["git", "clone"]]
        self.assertTrue(any("Owner__some-repo" in c for c in clones))
        codex = next(c for c in self.calls if c[0][0] == "codex")
        self.assertEqual(codex[2]["input"], "Other repo prompt.")
        self.assertEqual(codex[1]["GITHUB_REPOSITORY"], "Owner/some-repo")
        self.assertEqual(codex[1]["GH_TOKEN"], "gho_x")
        fetch = next(c for c in self.calls if c[0][-1] == "fetch")
        self.assertIn("dieter_chat-11.py", fetch[0][1])  # Dieter's script, since that repo may not have one
        self.assertFalse((worker.HOME / "dieter_chat-11.py").exists())
        self.assertFalse((worker.HOME / "codex-build-11").exists())

    def test_local_build_uses_configured_checkout_and_feature_branch(self):
        checkout = Path(self.tmp.name) / "repos" / "dieter-research"
        (checkout / ".git").mkdir(parents=True)
        def run(cmd, cwd, env=None, **kw):
            self.calls.append((cmd, env, kw))
            if cmd[:3] == ["git", "symbolic-ref", "--short"]:
                return Done(out="origin/main\n")
            if cmd[:2] == ["git", "show"]:
                return Done(out="x\n---\nLocal prompt.\n" if cmd[2].endswith(".md") else "print('script')")
            if cmd[:3] == ["git", "worktree", "add"]:
                Path(cmd[-2]).mkdir(parents=True)
            if cmd[0] == "codex":
                (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text("{}")
            return Done()
        config = json.dumps({"dieter-research": str(checkout)})
        with mock.patch.dict(os.environ, {"DIETER_LOCAL_REPOS": config}):
            self.assertEqual(worker.build(14, run, "t", local_repo="dieter-research"), "replied")
        add = next(c for c in self.calls if c[0][:3] == ["git", "worktree", "add"])
        self.assertEqual(add[0][-1], "origin/main")
        self.assertTrue(any(c[0] == ["git", "switch", "-C", "codex/14-work"] for c in self.calls))
        codex = next(c for c in self.calls if c[0][0] == "codex")
        self.assertEqual(codex[2]["input"], "Local prompt.")
        self.assertNotIn(str(checkout), json.dumps(codex[2]))

    def test_unknown_or_missing_local_checkout_is_refused_before_worktree(self):
        with mock.patch.dict(os.environ, {"DIETER_LOCAL_REPOS": "{}"}):
            self.assertEqual(worker.build(15, self.runner(), "t", local_repo="unknown"), "bad-local-repo")
        self.assertFalse(any(c[0][:3] == ["git", "worktree", "add"] for c in self.calls))

    def test_a_bad_repo_name_is_refused_and_the_log_never_names_a_repo(self):
        self.assertEqual(worker.build(12, self.runner(), "t", repo="../evil"), "bad-repo")
        with mock.patch.object(worker, "checkin", return_value=(13, "Owner/private", "")), \
                mock.patch.object(worker, "build", return_value="replied"):
            worker.loop_once()
        self.assertNotIn("private", worker.LOG.read_text())

    def test_no_reply_file_reports_a_failure_and_a_limit(self):
        sent = []
        with mock.patch.object(worker, "report_failure", lambda n, tail, token, **kw: sent.append((n, tail))):
            out = worker.build(8, self.runner(reply=False, codex_out="You've hit your usage limit"), "t")
        self.assertEqual(out, "failed")
        self.assertIn("usage limit", sent[0][1])
        self.assertFalse((worker.HOME / "codex-build-8").exists())

    def test_report_failure_says_limit_only_when_it_was_one(self):
        bodies = []
        post = lambda req, timeout: bodies.append(json.loads(req.data))
        worker.report_failure(3, "all good then crash", "t", post)
        worker.report_failure(3, "You hit your usage limit", "t", post)
        self.assertEqual([b["plan_limit"] for b in bodies], [False, True])

    def test_denied_windows_tree_stop_falls_back_to_stopping_the_agent(self):
        child = mock.Mock(pid=42)
        child.poll.return_value = None
        denied = worker.subprocess.CalledProcessError(1, "taskkill")
        with mock.patch.object(worker.os, "name", "nt"), \
                mock.patch.object(worker.subprocess, "run", side_effect=denied) as run:
            worker.kill_process_tree(child)
        self.assertTrue(run.call_args.kwargs["check"])
        child.kill.assert_called_once_with()

    def test_studio_452_interactive_build_can_opt_in_with_a_fake_client(self):
        with mock.patch.dict(os.environ, DIETER_CODEX_INTERACTIVE="1"), \
                mock.patch.object(worker, "run_interactive", return_value="stopped") as interactive:
            self.assertEqual(worker.build(9, self.runner(), "t"), "stopped")
            interactive.assert_called_once()
        self.assertEqual(os.environ["DIETER_CODEX_INTERACTIVE"], "0")

    def test_studio_514_interrupted_session_reports_only_recent_safe_diagnostics(self):
        child = mock.MagicMock()
        child.stdin = io.StringIO()
        child.stdout = io.StringIO(
            '{"id":1,"result":{}}' "\n"
            '{"id":2,"result":{"account":{"type":"chatgpt"}}}' "\n"
            '{"id":3,"result":{"thread":{"id":"private-session"},"model":"gpt-test"}}' "\n"
            '{"id":4,"result":{"turn":{"id":"turn"}}}' "\n"
            '{"method":"item/agentMessage/delta","params":{"delta":"private answer usage limit"}}\n')
        child.stderr = io.StringIO(
            "permission denied\nWARN connection reset by peer token=private\n"
            "ERROR stream disconnected at /home/private: " + "X" * 800 + "\n"
            "ERROR broken pipe Authorization: Bearer private\nDo the build.\n")
        with mock.patch.dict(os.environ, DIETER_CODEX_INTERACTIVE="1"), \
                mock.patch.object(worker, "run_interactive", self._interactive), \
                mock.patch.object(worker.subprocess, "Popen") as launch, \
                mock.patch.object(worker, "build_api", return_value={}), \
                mock.patch.object(worker.urllib.request, "urlopen") as post:
            launch.return_value.__enter__.return_value = child
            self.assertEqual(worker.build(9, self.runner(), "t", attempt="attempt"), "failed")
        self.assertEqual(launch.call_args.kwargs["stderr"], worker.subprocess.PIPE)
        body = json.loads(post.call_args.args[0].data)
        self.assertEqual((body["attempt"], body["runner_model"], body["plan_limit"]), ("attempt", "gpt-test", False))
        failure = body["failure"]
        self.assertEqual((failure["reason"], failure["exception_type"]), ("worker_exception", "RuntimeError"))
        self.assertEqual(failure["stderr_excerpt"], "RuntimeError: Codex App Server went away | "
                         "connection reset by peer | stream disconnected | broken pipe")

    def test_studio_514_turn_without_reply_reports_status_and_only_safe_evidence(self):
        cases = [
            ("failed", "", "", "turn_failed", "Codex turn failed without a reply"),
            ("interrupted", "HTTP 502 token=private", "broken pipe /private/file",
             "turn_interrupted", "Codex turn interrupted without a reply | HTTP 502 | broken pipe"),
            ("completed", "", "", "no_reply", "Codex turn completed without a reply"),
            ("private", "private text", "", "turn_failed", "Codex turn ended without a reply"),
            ("failed", "usage limit token=private", "", "provider_quota", "Codex turn failed without a reply | usage limit"),
        ]
        for status, error, stderr, reason, excerpt in cases:
            turn = {"id": "turn", "status": status}
            if error:
                turn["error"] = {"message": error}
            events = [
                {"id": 1, "result": {}},
                {"id": 2, "result": {"account": {"type": "chatgpt"}}},
                {"id": 3, "result": {"thread": {"id": "thread"}}},
                {"id": 4, "result": {"turn": {"id": "turn"}}},
                {"method": "turn/completed", "params": {"threadId": "thread", "turn": turn}},
            ]
            child = mock.MagicMock()
            child.stdin = io.StringIO()
            child.stdout = io.StringIO("\n".join(map(json.dumps, events)))
            child.stderr = io.StringIO(stderr)
            with self.subTest(status=status, reason=reason), \
                    mock.patch.dict(os.environ, DIETER_CODEX_INTERACTIVE="1"), \
                    mock.patch.object(worker, "run_interactive", self._interactive), \
                    mock.patch.object(worker.subprocess, "Popen") as launch, \
                    mock.patch.object(worker, "build_api", return_value={}), \
                    mock.patch.object(worker.urllib.request, "urlopen") as post:
                launch.return_value.__enter__.return_value = child
                self.assertEqual(worker.build(9, self.runner(), "t"), "failed")
                body = json.loads(post.call_args.args[0].data)
                self.assertEqual(body["failure"]["reason"], reason)
                self.assertEqual(body["failure"]["stderr_excerpt"], excerpt)
                self.assertIsNone(body["failure"]["exit_code"])
                self.assertEqual(body["plan_limit"], reason == "provider_quota")

    def test_studio_514_launch_error_without_session_evidence_keeps_type_and_message(self):
        ordinary = self.runner()

        def run(cmd, *args, **kwargs):
            if cmd[0] == "codex":
                raise PermissionError(13, "Permission denied token=secret", r"C:\Users\private\file")
            return ordinary(cmd, *args, **kwargs)

        with mock.patch.object(worker.urllib.request, "urlopen") as post:
            self.assertEqual(worker.build(9, run, "t"), "failed")
        failure = json.loads(post.call_args.args[0].data)["failure"]
        self.assertEqual(failure["exception_type"], "PermissionError")
        self.assertEqual(failure["stderr_excerpt"], "PermissionError: Errno 13 Permission denied")

    def test_studio_514_unknown_text_and_long_diagnostics_cannot_displace_the_exception(self):
        self.assertEqual(worker.exception_excerpt(RuntimeError("private input"), {}, ""),
                         "RuntimeError: Codex session interrupted")
        error = OSError("HTTP Error 502: Bad Gateway https://example.test/?token=private")
        tail = {"diagnostics": ["broken pipe " * 7] * 3}
        excerpt = worker.exception_excerpt(error, tail, "stream disconnected " * 500)
        self.assertTrue(excerpt.startswith("OSError: HTTP Error 502 Bad Gateway"))
        self.assertNotIn("private", excerpt)
        self.assertLessEqual(len(excerpt), 500)

    def test_studio_514_exception_preserves_quota_detection_and_lease_fence(self):
        def fail(*args, **kwargs):
            kwargs["observed"]["error"] = "usage limit token=private"
            if lost:
                kwargs["lost"].set()
            raise RuntimeError("Codex App Server rejected turn/start")

        with mock.patch.dict(os.environ, DIETER_CODEX_INTERACTIVE="1"), \
                mock.patch.object(worker, "run_interactive", side_effect=fail), \
                mock.patch.object(worker.urllib.request, "urlopen") as post:
            lost = False
            self.assertEqual(worker.build(9, self.runner(), "t"), "failed")
            lost = True
            self.assertEqual(worker.build(10, self.runner(), "t"), "lease-lost")
        post.assert_called_once()
        body = json.loads(post.call_args.args[0].data)
        self.assertTrue(body["plan_limit"])
        self.assertEqual(body["failure"]["reason"], "provider_quota")
        self.assertEqual(body["failure"]["stderr_excerpt"],
                         "RuntimeError: Codex App Server rejected turn/start | usage limit")

    def test_prompt_removed_before_taking_failure_tail_and_real_exit_code_reported(self):
        prompt = "instructions " * 400 + "rate limit example"
        ordinary = self.runner(reply=False)

        def run(cmd, *args, **kwargs):
            result = ordinary(cmd, *args, **kwargs)
            if cmd[0] == "codex":
                result.stderr = "worker crashed\n" + kwargs["input"]
                result.returncode = 2
            return result

        with mock.patch.object(worker, "prompt_text", return_value=prompt), \
                mock.patch.object(worker, "report_failure") as report:
            self.assertEqual(worker.build(9, run, "t"), "failed")
        self.assertEqual(report.call_args.args[1].strip(), "worker crashed")
        self.assertEqual(report.call_args.kwargs["exit_code"], 2)

    def test_worker_echo_and_unsupported_model_are_not_provider_quota(self):
        from tests.test_antigravity_worker import worker as antigravity

        echo = "question, approval, dependency, collision, failing test, usage limit, or hard run cap."
        error = "ERROR: The 'example' model is not supported when using Codex with a ChatGPT account."
        for runner in (worker, antigravity):
            with self.subTest(runner=runner.__name__):
                bodies = []
                for output in (echo, echo + "\nusage limit\n" + error, echo + "\nYou hit your usage limit"):
                    runner.report_failure(3, output, "t", lambda req, timeout: bodies.append(json.loads(req.data)))
                self.assertEqual([b["plan_limit"] for b in bodies], [False, False, True])
                self.assertNotEqual(bodies[0]["failure"]["reason"], "provider_quota")
                self.assertEqual(bodies[1]["failure"]["reason"], "nonzero_exit")
                self.assertIn("~/.codex/config.toml", bodies[1]["reply"])
                self.assertNotIn("hard run cap", bodies[1]["failure"]["stderr_excerpt"])
                self.assertEqual(bodies[2]["failure"]["reason"], "provider_quota")

    def test_log_holds_outcomes_only(self):
        with mock.patch.object(worker, "checkin", return_value=(9, "", "")), mock.patch.object(worker, "build", return_value="replied"):
            self.assertEqual(worker.loop_once(), 9)
        text = worker.LOG.read_text()
        self.assertIn("build 9: replied", text)

    def test_checkin_failure_is_logged_not_raised(self):
        with mock.patch.object(worker, "checkin", side_effect=OSError("x")):
            self.assertIsNone(worker.loop_once())

    def test_usage_is_collected_after_a_build_and_never_raises(self):
        with mock.patch.object(worker, "checkin", return_value=(10, "", "")), \
                mock.patch.object(worker, "build", return_value="replied"), \
                mock.patch.object(worker, "collect_usage", return_value="ok") as collect:
            worker.loop_once()
        collect.assert_called_once()
        self.assertIn("usage: ok", worker.LOG.read_text())

    def test_collect_usage_runs_the_collector_in_the_clone(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(worker, "CLONE", Path(tmp)):
            self.assertEqual(worker.collect_usage(lambda *a, **k: Done()), "skipped")
            (Path(tmp) / "scripts").mkdir()
            (Path(tmp) / "scripts" / "collect_ai_usage.py").write_text("")
            self.assertEqual(worker.collect_usage(lambda cmd, *a, **k: calls.append(cmd) or Done()), "ok")
            self.assertEqual(worker.collect_usage(lambda *a, **k: Done(1)), "failed")
            def boom(*a, **k):
                raise OSError("x")
            self.assertEqual(worker.collect_usage(boom), "failed")
        self.assertEqual(calls[-1][-1], "--codex")


    def test_studio_218_heartbeat_records_each_slot_receipt_and_error_time(self):
        class Twice:
            def __init__(self):
                self.calls = 0

            def wait(self, _seconds):
                self.calls += 1
                return self.calls > 1

        for post, expected in ((lambda: {"ok": True}, "runner renewal received at"),
                               (lambda: (_ for _ in ()).throw(OSError("offline")),
                                "runner renewal error at")):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                worker.heartbeat(41, "t", Twice(), every=0, post=post,
                                 worker="kitchen-pc/slot-2", lost=worker.threading.Event())
            self.assertIn(expected, output.getvalue())
            self.assertIn("kitchen-pc/slot-2", output.getvalue())

    def test_studio_387_active_heartbeat_defaults_to_fifteen_seconds_and_is_configurable(self):
        waits = []

        class Stop:
            def wait(self, seconds):
                waits.append(seconds)
                return True

        worker.heartbeat(41, "t", Stop(), post=lambda: {})
        self.assertEqual(waits, [15.0])
        with mock.patch.dict(os.environ, {"DIETER_HEARTBEAT_SECONDS": "7.5"}):
            worker.heartbeat(41, "t", Stop(), post=lambda: {})
        self.assertEqual(waits, [15.0, 7.5])

    def test_studio_387_windows_stop_kills_the_entire_process_tree(self):
        child = mock.Mock(pid=4321)
        child.poll.return_value = None
        with mock.patch.object(worker.os, "name", "nt"), mock.patch.object(worker.subprocess, "run") as run:
            worker.kill_process_tree(child)
        run.assert_called_once_with(["taskkill", "/F", "/T", "/PID", "4321"], capture_output=True,
                                    timeout=10, check=True)
        child.kill.assert_not_called()

    def test_studio_387_publish_fence_rejects_a_lost_build(self):
        lost = worker.threading.Event()
        worker.stop_fence(lost)
        lost.set()
        with self.assertRaisesRegex(RuntimeError, "stopped before publishing"):
            worker.stop_fence(lost)


class CodexSlotWorkerTests(unittest.TestCase):
    """Two slots in one worker process (Studio #175, docs/pc_codex_slots_plan.md, step 3)."""

    def setUp(self):
        isolate_worker(self, worker)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        for name, value in (("HOME", root), ("CLONE", root / "codex-clone"), ("LOG", root / "w.log")):
            p = mock.patch.object(worker, name, value)
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch.dict(os.environ, {"DIETER_CODEX": "codex", "DIETER_CODEX_SLOTS": "2"}),
                  mock.patch.object(worker.socket, "gethostname", return_value="Kitchen-PC"),
                  mock.patch.object(worker, "heartbeat", self.beat)):
            p.start()
            self.addCleanup(p.stop)
        self.calls, self.beats = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def beat(self, number, token, stop, every=60, post=None, worker=None, **kw):
        self.beats.append((number, worker))

    def runner(self, seen_markers=None):
        def run(cmd, cwd, env=None, **kw):
            self.calls.append((cmd, Path(cwd)))
            if seen_markers is not None:
                seen_markers.append({n: worker.build_marker(n).exists() for n in (1, 2)})
            if cmd[:3] == ["git", "worktree", "add"]:
                wt = Path(cmd[-2])
                (wt / "docs").mkdir(parents=True)
                (wt / "docs" / "build_prompt.md").write_text("intro\n\n---\n\nDo the build.\n")
            if cmd[0] == "codex":
                (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text("{}")
            return Done()
        return run

    def test_studio_175_slot_count_is_one_or_two(self):
        for value, expected in (("", 1), ("1", 1), ("2", 2), ("5", 2), ("0", 1), ("two", 1)):
            with mock.patch.dict(os.environ, {"DIETER_CODEX_SLOTS": value}):
                self.assertEqual(worker.slot_count(), expected, value)

    def test_studio_175_each_slot_checks_in_with_its_own_id_and_the_slot_count(self):
        self.assertEqual(worker.capabilities(1)["worker_id"], "kitchen-pc/slot-1")
        self.assertEqual(worker.capabilities(2)["worker_id"], "kitchen-pc/slot-2")
        self.assertEqual(worker.capabilities(2)["slots"], 2)
        self.assertEqual(worker.capabilities()["worker_id"], "kitchen-pc")  # one-slot workers report as before
        self.assertNotIn("slots", worker.capabilities())

    def test_studio_175_two_slots_never_share_a_clone_worktree_or_marker(self):
        markers = []
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t"}):
            self.assertEqual(worker.build(31, self.runner(markers), "t", slot=1), "replied")
            during_first = [m for m in markers if any(m.values())]
            markers.clear()
            self.assertEqual(worker.build(32, self.runner(markers), "t", slot=2), "replied")
        adds = [(cmd[-2], cwd) for cmd, cwd in self.calls if cmd[:3] == ["git", "worktree", "add"]]
        self.assertEqual(len(adds), 2)
        (wt1, clone1), (wt2, clone2) = adds
        self.assertNotEqual(wt1, wt2)
        self.assertEqual(clone1.name, "codex-clone-slot-1")
        self.assertEqual(clone2.name, "codex-clone-slot-2")
        self.assertTrue(during_first and all(m == {1: True, 2: False} for m in during_first))
        self.assertTrue(any(m == {1: False, 2: True} for m in markers))
        self.assertFalse(worker.build_marker(1).exists() or worker.build_marker(2).exists())

    def test_studio_175_each_heartbeat_and_api_call_carries_its_own_slot_id(self):
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t"}):
            worker.build(41, self.runner(), "t", slot=2)
        self.assertEqual(self.beats, [(41, "kitchen-pc/slot-2")])
        sent = []

        def open_request(request, timeout):
            sent.append(json.loads(request.data))
            return io.BytesIO(b"{}")

        with mock.patch.object(worker.urllib.request, "urlopen", open_request):
            worker.build_api(41, "t", body={"status": "working"}, worker=worker.worker_id(2))
            worker.build_api(41, "t", body={"status": "working"})
        self.assertEqual([s["worker_id"] for s in sent], ["kitchen-pc/slot-2", "kitchen-pc"])

    def test_studio_175_one_slots_crash_does_not_stop_the_other(self):
        stop = worker.threading.Event()
        seen = {1: 0, 2: 0}

        def once(slot):
            seen[slot] += 1
            if sum(seen.values()) >= 6:
                stop.set()
            if slot == 1:
                raise RuntimeError("slot 1 broke")
            return None

        threads = worker.start_slots(2, stop, target=lambda slot, ev: worker.slot_loop(slot, ev, once, pause=0.01))
        for thread in threads.values():
            thread.join(5)
        self.assertFalse(any(t.is_alive() for t in threads.values()))
        self.assertGreaterEqual(seen[1], 2)  # slot 1 kept going after its crash
        self.assertGreaterEqual(seen[2], 1)
        self.assertIn("slot 1: error RuntimeError", worker.LOG.read_text())

    def test_studio_175_the_installer_passes_the_slot_count_and_sees_every_slots_marker(self):
        text = (Path(__file__).parent.parent / "scripts" / "install_codex_worker.ps1").read_text()
        self.assertIn("[int]$Slots = 1", text)
        self.assertIn("DIETER_CODEX_SLOTS", text)
        self.assertIn('"codex-worker-build-active*"', text)


class Studio303RetiredReviewWorkerTests(unittest.TestCase):
    def test_studio_303_worker_has_no_retired_review_poller(self):
        self.assertFalse(hasattr(worker, "review_api"))
        self.assertFalse(hasattr(worker, "review_once"))
        self.assertFalse(hasattr(worker, "review_loop"))
        self.assertNotIn("codex-review", Path(worker.__file__).read_text(encoding="utf-8"))
