import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scripts import ask_deeter_companion


class AskDeeterCompanionTests(unittest.TestCase):
    def test_token_defaults_to_protected_environment(self):
        captured = {}
        with patch.dict(os.environ, {"DIETER_DEVICE_TOKEN": "device-secret"}), patch.object(
            sys, "argv", ["ask_deeter_companion.py", "--url", "https://example.test", "--model", "gpt-test",
                         "--billing-evidence", "subscription", "--once"]
        ), patch.object(ask_deeter_companion, "work_once", side_effect=lambda *args, **_: captured.setdefault("args", args)):
            ask_deeter_companion.main()
        self.assertEqual("device-secret", captured["args"][1])

    def test_installer_does_not_put_token_on_command_line(self):
        installer = Path("scripts/install_ask_deeter_companion.ps1").read_text(encoding="utf-8")
        self.assertIn("DIETER_DEVICE_TOKEN", installer)
        self.assertNotIn("--token", installer)
        self.assertIn("read_device_token.ps1", installer)

    def test_companion_uses_installer_selected_codex_path(self):
        with patch.object(ask_deeter_companion, "post", side_effect=[{"job": {
            "id": 4, "provider": "chatgpt", "model": "gpt-test", "messages": [{"text": "hello"}]
        }}, {}]), patch.object(ask_deeter_companion, "run_turn") as run:
            run.return_value = type("Result", (), {
                "model": "gpt-test", "text": "reply", "input_units": 1,
                "output_units": 1, "latency_ms": 2,
            })()
            ask_deeter_companion.work_once("https://example.test", "token", "gpt-test", "plan", "C:/Codex/codex.exe")
        self.assertEqual(["C:/Codex/codex.exe", "app-server"], run.call_args.kwargs["command"])

    def test_companion_uses_short_poll_wait_to_avoid_holding_cloud_run_open(self):
        with patch.object(ask_deeter_companion, "post", return_value={"job": None}) as post:
            self.assertFalse(ask_deeter_companion.work_once(
                "https://example.test", "token", "gpt-test", "subscription"))
        self.assertEqual("/ask/api/companion/wait", post.call_args.args[1])
        self.assertEqual({"models": ["gpt-test"], "evidence": "subscription", "wait_seconds": 0},
                         post.call_args.args[3])
        self.assertEqual(15, post.call_args.kwargs["timeout"])

    def test_main_uses_adaptive_short_poll_sleep_between_empty_checks(self):
        class StopLoop(BaseException):
            pass

        outcomes = iter([False, True, False])

        def step(*args, **kwargs):
            try:
                return next(outcomes)
            except StopIteration:
                raise StopLoop()

        with patch.dict(os.environ, {"DIETER_DEVICE_TOKEN": "device-secret"}), patch.object(
            sys, "argv", ["ask_deeter_companion.py", "--url", "https://example.test", "--model", "gpt-test",
                          "--billing-evidence", "subscription"]
        ), patch.object(ask_deeter_companion, "work_once", side_effect=step), \
                patch.object(ask_deeter_companion.time, "sleep") as sleep:
            with self.assertRaises(StopLoop):
                ask_deeter_companion.main()
        # First empty check sleeps idle interval, handled turn loops immediately, next empty check sleeps active interval.
        self.assertEqual(
            [ask_deeter_companion.IDLE_POLL_SECONDS, ask_deeter_companion.ACTIVE_POLL_SECONDS],
            [call.args[0] for call in sleep.call_args_list],
        )

    def test_installer_discovers_and_verifies_codex_before_registering_task(self):
        installer = Path("scripts/install_ask_deeter_companion.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-AppxPackage OpenAI.Codex", installer)
        self.assertIn("--verify --eligible-local-host", installer)
        self.assertIn('$model = $verification.model', installer)
        self.assertIn('$taskName = "Dieter Ask companion"', installer)
        self.assertIn("Unregister-ScheduledTask", installer)
        self.assertIn('Contains("ask_deeter_companion.py")', installer)
        self.assertNotIn('--codex-path "$codex"', installer)

    def test_main_retries_transient_wait_errors_without_exiting(self):
        calls = []

        class StopLoop(BaseException):
            pass

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise TimeoutError("deploy restart")
            raise StopLoop()

        with patch.dict(os.environ, {"DIETER_DEVICE_TOKEN": "device-secret"}), patch.object(
            sys, "argv", ["ask_deeter_companion.py", "--url", "https://example.test", "--model", "gpt-test",
                          "--billing-evidence", "subscription"]
        ), patch.object(ask_deeter_companion, "work_once", side_effect=flaky), \
                patch.object(ask_deeter_companion.time, "sleep") as sleep:
            with self.assertRaises(StopLoop):
                ask_deeter_companion.main()
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2)


if __name__ == "__main__":
    unittest.main()
