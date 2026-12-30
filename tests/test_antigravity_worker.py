"""Unit tests for the local Antigravity CLI build worker (quota routing, overage guard, worktree build)."""

import importlib.util
import json
import os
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

    def test_parse_usage_json_and_text_fallback(self):
        parsed = worker.parse_usage(SAMPLE_USAGE_JSON)
        self.assertAlmostEqual(parsed["gemini"]["weekly"], 32.0)
        self.assertAlmostEqual(parsed["gemini"]["5h"], 75.0)
        self.assertAlmostEqual(parsed["gemini"]["min"], 32.0)
        self.assertAlmostEqual(parsed["3p"]["min"], 100.0)

        tab_text = (
            "Gemini Models\tWeekly Limit Remaining\t50%\t2026-12-24T18:44:38Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t80%\t2026-12-20T00:08:35Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t90%\t\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\n"
        )
        parsed_text = worker.parse_usage(tab_text)
        self.assertEqual(parsed_text["gemini"]["min"], 50.0)
        self.assertEqual(parsed_text["3p"]["min"], 90.0)

    def test_select_model_routes_to_3p_pool_when_gemini_below_reserve(self):
        usage = worker.parse_usage(SAMPLE_USAGE_JSON)  # gemini min 32%, 3p min 100%
        with mock.patch.dict(os.environ, {"DIETER_AGY_GEMINI_RESERVE": "35", "DIETER_AGY_FALLBACK_FLOOR": "15"}):
            self.assertEqual(worker.select_model(usage), ("claude-sonnet-5-5-high", "3p"))

        with mock.patch.dict(os.environ, {"DIETER_AGY_GEMINI_RESERVE": "25"}):
            self.assertEqual(worker.select_model(usage), ("gemini-4-neon-high", "gemini"))

        low_both = {"gemini": {"min": 10.0}, "3p": {"min": 10.0}}
        self.assertEqual(worker.select_model(low_both), (None, "quota-low"))
        self.assertEqual(worker.select_model(None), (None, "usage-unavailable"))

    def test_headless_settings_always_disables_paid_ai_credits(self):
        path = worker.ensure_headless_settings()
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(data["useG1Credits"], False)
        self.assertEqual(data["artifactReviewPolicy"], "always-proceed")

    def test_opt_in_g1_credits_enables_settings_and_fallback_pool(self):
        low_both = {"gemini": {"min": 5.0}, "3p": {"min": 5.0}}
        with mock.patch.dict(os.environ, {"DIETER_AGY_USE_G1_CREDITS": "1"}):
            path = worker.ensure_headless_settings()
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(data["useG1Credits"], True)
            self.assertEqual(data["artifactReviewPolicy"], "always-proceed")
            self.assertEqual(worker.select_model(low_both), ("gemini-4-neon-high", "g1-credits"))
        with mock.patch.dict(os.environ, {"DIETER_AGY_USE_G1_CREDITS": "1", "DIETER_AGY_PREFER_FALLBACK": "1"}):
            self.assertEqual(worker.select_model(low_both), ("claude-sonnet-5-5-high", "g1-credits"))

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
        self.assertEqual(caps["model"], "claude-sonnet-5-5-high")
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
        self.assertIn("--dangerously-skip-permissions", agy_cmd)
        self.assertEqual(len(posted_usage), 1)
        self.assertEqual((posted_usage[0]["provider"], posted_usage[0]["input_tokens"],
                          posted_usage[0]["cached_input_tokens"]), ("anthropic", 500, 300))
        reply_calls = [c for c in calls if len(c[0]) >= 3 and c[0][2] == "reply"]
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(reply_calls[0][2]["DIETER_RUNNER_PROVIDER"], "antigravity")
        self.assertTrue(any(c[0] == ["git", "reset", "--hard", "origin/main"] for c in calls))
        self.assertFalse(worker.build_marker().exists())

    def test_loop_once_skips_checkin_when_quota_low(self):
        with mock.patch.object(worker, "checkin") as mock_checkin:
            got = worker.loop_once(usage_reader=lambda: {"gemini": {"min": 10.0}, "3p": {"min": 10.0}})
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
