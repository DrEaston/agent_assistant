"""Unit tests for the local Antigravity CLI build worker (quota routing, overage guard, worktree build)."""

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "antigravity_build_worker",
    Path(__file__).parent.parent / "scripts" / "antigravity_build_worker.py",
)
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class Done:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


SAMPLE_USAGE_JSON = json.dumps({
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.32},
                        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.75},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
                        {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0},
                    ],
                },
            ]
        },
    },
})


class AntigravityWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        for name, value in (("HOME", root), ("CLONE", root / "clone"), ("LOG", root / "agy.log")):
            patcher = mock.patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        (root / "clone" / ".git").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"DIETER_AGY": "agy", "DIETER_BUILD_TOKEN": "tok"})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()

    models = {worker.DEFAULT_GEMINI_MODEL, worker.DEFAULT_FALLBACK_MODEL}

    def usage(self, gemini=.32, fallback=1.0):
        data = json.loads(SAMPLE_USAGE_JSON)
        groups = data["command"]["data"]["groups"]
        groups[0]["buckets"][0]["remaining_fraction"] = gemini
        groups[1]["buckets"][1]["remaining_fraction"] = fallback
        return worker.parse_usage(json.dumps(data))

    def test_both_windows_and_floors_are_mandatory_even_with_legacy_opt_in(self):
        with mock.patch.dict(os.environ, {"DIETER_AGY_USE_G1_CREDITS": "1",
                                          "DIETER_AGY_GEMINI_RESERVE": "25",
                                          "DIETER_AGY_FALLBACK_FLOOR": "0"}):
            for first, second, expected in [
                (.35, .15, (worker.DEFAULT_GEMINI_MODEL, "gemini")),
                (.349, .15, (worker.DEFAULT_FALLBACK_MODEL, "3p")),
                (.349, .149, (None, "quota-low")),
            ]:
                self.assertEqual(worker.select_model(self.usage(first, second), self.models), expected)
            with mock.patch.dict(os.environ, {"DIETER_AGY_PREFER_FALLBACK": "1"}):
                self.assertEqual(worker.select_model(self.usage(.1, .1), self.models), (None, "quota-low"))

    def test_incomplete_duplicate_invalid_and_unstructured_usage_cannot_authorize(self):
        for bad in [True, None, -1, 1.01, "0.5", float("nan"), float("inf")]:
            self.assertIsNone(self.usage(bad))
        for text in ["", "{}", "null", '{"command":[]}', "Gemini Models\tweekly\t80%",
                     SAMPLE_USAGE_JSON.replace("SUCCESS", "ERROR")]:
            self.assertIsNone(worker.parse_usage(text))
        for index in range(2):
            for change in ("missing", "duplicate", "expired", "bad-reset"):
                data = json.loads(SAMPLE_USAGE_JSON)
                buckets = data["command"]["data"]["groups"][index]["buckets"]
                if change == "missing":
                    buckets.pop()
                elif change == "duplicate":
                    buckets.append(buckets[0])
                else:
                    buckets[0]["reset_time"] = "2001-01-01T00:00:00Z" if change == "expired" else "?"
                self.assertIsNone(worker.parse_usage(json.dumps(data)))

    def test_expired_snapshot_or_reset_requires_a_fresh_read(self):
        with mock.patch.object(worker.time, "time", return_value=1000) as clock:
            data = json.loads(SAMPLE_USAGE_JSON)
            data["command"]["data"]["groups"][1]["buckets"][0]["reset_at"] = 1010
            usage = worker.parse_usage(json.dumps(data))
            self.assertEqual(worker.select_model(usage, self.models)[1], "3p")
            clock.return_value = 1010
            self.assertEqual(worker.select_model(usage, self.models), (None, "usage-unavailable"))
            self.assertIsNone(worker.parse_usage(SAMPLE_USAGE_JSON, started=900))
            data["timestamp"] = 800
            self.assertIsNone(worker.parse_usage(json.dumps(data)))
            self.assertEqual(worker.select_model(self.usage(.8), self.models)[1], "gemini")

    def test_ambiguous_cli_output_cannot_authorize_a_claim_or_identify_a_builder(self):
        for raw in (
            SAMPLE_USAGE_JSON.replace('"remaining_fraction": 0.32',
                                      '"remaining_fraction": 0.01, "remaining_fraction": 0.99'),
            SAMPLE_USAGE_JSON.replace('"status":', '"status": "ERROR", "status":'),
        ):
            runner = mock.Mock(side_effect=[Done(), Done(out="\n".join(self.models)), Done(out=raw)])
            self.assertEqual(worker.preflight(runner), (None, "usage-unavailable"))
        for raw in (
            '{"model":"claude-test","model":"gemini-test"}',
            r'{"model_id":"claude-test","model\u005fid":"gemini-test"}',
            '{"status":"ERROR","status":"SUCCESS","model":"gemini-test"}',
        ):
            self.assertEqual(worker.parse_agy_json(raw), {})

    def test_probes_use_private_session_and_only_available_models(self):
        overrides = {"DIETER_AGY_USE_G1_CREDITS": "yes", "GOOGLE_GEMINI_BASE_URL": "test",
                     "GOOGLE_APPLICATION_CREDENTIALS": "test", "GEMINI_API_KEY": "test",
                     "GOOGLE_GENAI_USE_VERTEXAI": "true", "ANTHROPIC_AUTH_TOKEN": "test",
                     "AGY_MODEL_PROVIDER": "gemini", "DIETER_BUILD_TOKEN": "test", "GH_TOKEN": "test"}
        runner = mock.Mock(side_effect=[Done(), Done(out="\n".join(self.models)), Done(out=SAMPLE_USAGE_JSON)])
        with mock.patch.dict(os.environ, overrides):
            self.assertEqual(worker.preflight(runner), (worker.DEFAULT_FALLBACK_MODEL, "3p"))
        for call, args in zip(runner.call_args_list, [["login", "--status"], ["models"], ["usage", "--json"]]):
            self.assertFalse(overrides.keys() & call.kwargs["env"].keys())
            cmd = call.args[0]
            self.assertEqual(cmd[-len(args):], args)
            self.assertIn("--no-server", cmd)
            self.assertNotIn("-p", cmd)
            settings = json.loads(cmd[cmd.index("--settings") + 1])
            self.assertIs(settings["useG1Credits"], False)
            self.assertEqual(settings["modelProvider"], "")
        self.assertEqual(worker.select_model(self.usage(), {worker.DEFAULT_GEMINI_MODEL}),
                         (None, "model-unavailable"))
        with mock.patch.dict(os.environ, {"DIETER_AGY_FALLBACK_MODEL": worker.DEFAULT_GEMINI_MODEL}):
            self.assertIsNone(worker.select_model(self.usage(), self.models)[0])

    def test_login_failure_is_distinct_rechecked_and_logged_once_per_transition(self):
        runner = mock.Mock(side_effect=[Done(1, err="Error: not signed in; login")] * 2 +
                                       [Done(), Done(out="\n".join(self.models)), Done(out=SAMPLE_USAGE_JSON),
                                        Done(1, err="not signed in"), Done(1, err="network error")])
        with mock.patch.object(worker, "report_idle") as idle, \
                mock.patch.dict(worker._LAST_QUOTA_NOTE, state=""), mock.patch.object(worker, "log") as log, \
                mock.patch.object(worker, "checkin", return_value=(None, "", "", "")) as claim:
            for _ in range(5):
                worker.loop_once(check=lambda: worker.preflight(runner))
            claim.assert_called_once_with(model=worker.DEFAULT_FALLBACK_MODEL)
            self.assertEqual(idle.call_args_list, [mock.call("sign-in-required")] * 3 +
                             [mock.call("sign-in-unverified")])
            self.assertEqual([str(c).count("sign-in-required") for c in log.call_args_list], [1, 1, 0])
            self.assertIn("sign-in-unverified", str(log.call_args_list[-1]))

    def test_model_identity_never_comes_from_request_pool_or_response_text(self):
        for result in [{}, {"model": "unknown"}, {"response": '{"model":"claude-test"}'},
                       {"model": "claude-test", "model_id": "gpt-test"}]:
            payload = worker.token_usage_payload(result, worker.DEFAULT_FALLBACK_MODEL, "completed", 1)
            self.assertEqual((payload["model"], payload["provider"]), ("", "unknown"))
        for model, provider in [("claude-test", "anthropic"), ("gpt-test", "openai"), ("gemini-test", "google")]:
            payload = worker.token_usage_payload({"model_id": model}, "gemini-request", "completed", 1)
            self.assertEqual((payload["model"], payload["provider"]), (model, provider))
            self.assertEqual(payload["requested_model"], "gemini-request")

    def test_installation_checks_before_replacing_worker_or_task(self):
        script = (Path(worker.__file__).parent / "install_antigravity_worker.ps1").read_text()
        self.assertLess(script.index("Get-ScheduledTask"), script.index("Invoke-WebRequest"))
        self.assertLess(script.index("--preflight"), script.index("Copy-Item"))
        self.assertLess(script.index("--probe"), script.index("Copy-Item"))
        self.assertLess(script.index("if ($checksOnly)"), script.index("Copy-Item"))
        self.assertIn("DIETER_WORKER_HOME = `$PSScriptRoot", script)
        self.assertIn("-MultipleInstances IgnoreNew", script)

    @unittest.skipUnless(os.name == "nt", "Windows scheduled task installer")
    def test_prepare_missing_cli_without_installing_worker(self):
        root = worker.HOME
        home = root / "worker home"
        home.mkdir()
        (home / "read_token.ps1").write_text("'fixture'")
        shutil.copy(Path(worker.__file__).with_name("install_antigravity_worker.ps1"), root)
        (root / "antigravity_build_worker.py").write_text(
            "import sys\nwith open('checks', 'a') as f: print(sys.argv[1], file=f)\n")
        (root / "exercise.ps1").write_text(r"""
$ErrorActionPreference = 'Stop'
$env:LOCALAPPDATA = $PSScriptRoot
$homeDir = Join-Path $PSScriptRoot 'worker home'
function Get-ScheduledTask($TaskPath) {
    [pscustomobject]@{TaskName='Dieter Antigravity worker'; State='Disabled'
        Actions=@([pscustomobject]@{Arguments=('-File "' + $homeDir + '\run_antigravity_worker.ps1"')})}
}
function Get-Command($Name) {
    if ($Name -eq 'python.exe') { Microsoft.PowerShell.Core\Get-Command python.exe }
}
function Invoke-WebRequest([switch]$UseBasicParsing, $Uri, $OutFile) {
    Set-Content -LiteralPath $OutFile -Value @'
New-Item -ItemType Directory -Path "$env:LOCALAPPDATA\agy\bin" | Out-Null
New-Item -ItemType File -Path "$env:LOCALAPPDATA\agy\bin\agy.exe" | Out-Null
'@
}
function Register-ScheduledTask { throw 'Unexpected registration' }
try {
    & .\install_antigravity_worker.ps1 -WorkerHome $PSScriptRoot -PrepareOnly -InstallCli
    throw 'Accepted mismatched task'
} catch { if ($_.Exception.Message -notlike '*different launcher*') { throw } }
try {
    & .\install_antigravity_worker.ps1 -WorkerHome $homeDir -CheckOnly -InstallCli
    throw 'CheckOnly installed CLI'
} catch { if ($_.Exception.Message -notlike '*CLI missing*') { throw } }
& .\install_antigravity_worker.ps1 -WorkerHome $homeDir -PrepareOnly -InstallCli
""")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                 "-File", "exercise.ps1"], cwd=root, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((root / "checks").read_text().splitlines(), ["--preflight", "--probe"])
        self.assertEqual([p.name for p in home.iterdir()], ["read_token.ps1"])

    def test_capabilities_advertises_on_pc_and_allowlisted_slugs_only(self):
        value = json.dumps({"dieter-research": "C:/private/path", "unapproved": "C:/secret"})
        with mock.patch.dict(os.environ, {"DIETER_LOCAL_REPOS": value, "DIETER_DEVICE_TOKEN": "dev",
                                          "DIETER_WORKER_GPU": "1"}), \
                mock.patch.object(worker.socket, "gethostname", return_value="worker-pc"):
            caps = worker.capabilities("claude-sonnet-5-5-high")
        self.assertEqual(caps["worker_id"], "worker-pc/antigravity-1")
        self.assertTrue(caps["on_pc"])
        self.assertTrue(caps["gpu"])
        self.assertTrue(caps["dieter_connector"])
        self.assertEqual(caps["local_repos"], ["dieter-research"])
        self.assertEqual(caps["model"], "claude-sonnet-5-5-high (configured)")
        self.assertNotIn("private", json.dumps(caps))

    def test_build_runs_agy_with_overage_lock_and_sends_reply_and_usage(self):
        calls = []
        posted_usage = []

        def fake_runner(cmd, cwd, env=None, **kw):
            calls.append((cmd, cwd, env))
            if cmd[:3] == ["git", "worktree", "add"]:
                wt = Path(cmd[-2])
                (wt / "docs").mkdir(parents=True)
                (wt / "docs" / "build_prompt.md").write_text("intro\n\n---\n\nDo the build.\n", encoding="utf-8")
            if cmd[:3] == ["gh", "auth", "token"]:
                return Done(out="gho_test\n")
            if cmd[0] == "agy":
                (Path(cwd) / ".dieter-reply.json").write_text('{"reply":"done"}', encoding="utf-8")
                return Done(out=json.dumps({
                    "conversation_id": "conv-123",
                    "model_id": "claude-test",
                    "status": "SUCCESS",
                    "usage": {"input_tokens": 500, "cache_read_tokens": 300,
                              "output_tokens": 50, "thinking_tokens": 20},
                }))
            return Done()

        def fake_build_api(number, token, suffix="", body=None, **kw):
            if suffix == "/token-usage":
                posted_usage.append(body)
            return {}

        with mock.patch.dict(os.environ, {
            "DIETER_AGY_USE_G1_CREDITS": "1",
            "GOOGLE_GEMINI_BASE_URL": "test",
            "OPENAI_API_KEY": "sk-test-openai",
            "ANTHROPIC_API_KEY": "sk-test-anthropic",
            "GEMINI_API_KEY": "AIza-test-gemini",
        }), mock.patch.object(worker, "build_api", side_effect=fake_build_api):
            outcome = worker.build(42, model="claude-sonnet-5-5-high", pool="3p",
                                   runner=fake_runner, token="tok", attempt="att-1")

        self.assertEqual(outcome, "replied")
        agy_calls = [c for c in calls if c[0][0] == "agy"]
        self.assertEqual(len(agy_calls), 1)
        agy_cmd, _, agy_env = agy_calls[0]
        self.assertNotIn("OPENAI_API_KEY", agy_env)
        self.assertNotIn("ANTHROPIC_API_KEY", agy_env)
        self.assertNotIn("GEMINI_API_KEY", agy_env)
        self.assertIn("--model", agy_cmd)
        self.assertEqual(agy_cmd[agy_cmd.index("--model") + 1], "claude-sonnet-5-5-high")
        self.assertIn("--settings", agy_cmd)
        self.assertNotIn("--dangerously-skip-permissions", agy_cmd)
        self.assertNotIn("GOOGLE_GEMINI_BASE_URL", agy_env)
        self.assertNotIn("DIETER_AGY_USE_G1_CREDITS", agy_env)
        self.assertIs(json.loads(agy_cmd[agy_cmd.index("--settings") + 1])["useG1Credits"], False)
        self.assertEqual(len(posted_usage), 1)
        self.assertEqual((posted_usage[0]["provider"], posted_usage[0]["input_tokens"],
                          posted_usage[0]["cached_input_tokens"]), ("anthropic", 500, 300))
        reply_calls = [c for c in calls if len(c[0]) >= 3 and c[0][2] == "reply"]
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(reply_calls[0][2]["DIETER_RUNNER_MODEL"], "claude-test")
        self.assertEqual(reply_calls[0][2]["DIETER_RUNNER_PROVIDER"], "antigravity")
        self.assertTrue(any(c[0] == ["git", "reset", "--hard", "origin/main"] for c in calls))
        self.assertFalse(worker.build_marker().exists())

    def test_mid_run_limit_with_partial_reply_returns_one_fenced_failure(self):
        def fake_runner(cmd, cwd, env=None, **kwargs):
            if cmd[:3] == ["git", "worktree", "add"]:
                docs = Path(cmd[-2]) / "docs"
                docs.mkdir(parents=True)
                (docs / "build_prompt.md").write_text("Test only.")
            if cmd[0] == "agy":
                (Path(cwd) / ".dieter-reply.json").write_text('{"reply":"partial"}')
                return Done(1, json.dumps({"status": "ERROR", "error": "private: RESOURCE_EXHAUSTED"}))
            self.assertNotIn("reply", cmd)
            return Done()

        with mock.patch.object(worker, "build_api"), mock.patch.object(worker.urllib.request, "urlopen") as post:
            outcome = worker.build(77, model=worker.DEFAULT_GEMINI_MODEL, runner=fake_runner, attempt="one")
        self.assertEqual(outcome, "failed")
        post.assert_called_once()
        body = json.loads(post.call_args.args[0].data)
        self.assertTrue(body["plan_limit"])
        self.assertEqual(body["attempt"], "one")
        self.assertEqual(body["runner_model"], "not reported")
        self.assertNotIn("private", str(body))

    def test_probe_requires_explicit_dry_run_support(self):
        for advertised in (None, False, "false"):
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(
                {"ok": True, "dry_run_claim": advertised}).encode()
            with mock.patch.object(worker.urllib.request, "urlopen", return_value=response) as post:
                self.assertFalse(worker.probe())
                post.assert_called_once()

    def test_loop_once_skips_checkin_when_quota_low(self):
        with mock.patch.object(worker, "checkin") as mock_checkin, \
                mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "test"}), \
                mock.patch.object(worker.urllib.request, "urlopen", side_effect=OSError) as post:
            got = worker.loop_once(check=lambda: worker.select_model(self.usage(.1, .1), self.models))
        request = post.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/antigravity/heartbeat"))
        self.assertEqual(json.loads(request.data), {"reason": "quota-low"})
        self.assertIsNone(got)
        mock_checkin.assert_not_called()

    def test_single_instance_socket_blocks_duplicate(self):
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


if __name__ == "__main__":
    unittest.main()
