import io
import json
import unittest
from unittest import mock

from scripts import report_ai_usage


class ReportAiUsageTests(unittest.TestCase):
    def test_builds_an_allowance_only_from_prompted_values(self):
        answers = iter(["openai", "shared_agent_pool", "rolling", "Codex shared pool", "37.5",
                        "2026-12-09T05:00:00+00:00"])
        with mock.patch("builtins.input", side_effect=lambda _: next(answers)), \
                mock.patch.object(report_ai_usage.dt, "datetime", wraps=report_ai_usage.dt.datetime) as clock:
            clock.now.return_value = report_ai_usage.dt.datetime(2026, 12, 8, tzinfo=report_ai_usage.dt.timezone.utc)
            reading = report_ai_usage.build_snapshot()
        self.assertEqual("manual_cli", reading["source_kind"])
        self.assertEqual("shared_agent_pool", reading["product"])
        self.assertEqual("37.5", reading["remaining_percent"])
        self.assertNotIn("credit_balance", reading)

    def test_builds_claude_code_reading_without_shared_credit_assumptions(self):
        answers = iter(["anthropic", "claude_code", "weekly", "Claude Code", "62", ""])
        with mock.patch("builtins.input", side_effect=lambda _: next(answers)):
            reading = report_ai_usage.build_snapshot()
        self.assertEqual("anthropic", reading["provider"])
        self.assertEqual("claude_code", reading["product"])
        self.assertEqual("allowance", reading["usage_kind"])
        self.assertNotIn("credit_balance", reading)

    def test_rejects_unsupported_claude_credits(self):
        answers = iter(["anthropic", "claude_chat", "credits"])
        with mock.patch("builtins.input", side_effect=lambda _: next(answers)):
            with self.assertRaisesRegex(ValueError, "not supported"):
                report_ai_usage.build_snapshot()

    def test_send_uses_only_bearer_token_and_normalized_json(self):
        context = mock.MagicMock()
        context.__enter__.return_value = io.BytesIO(json.dumps({"saved": True, "snapshot_id": 7}).encode())
        with mock.patch.object(report_ai_usage.urllib.request, "urlopen", return_value=context) as open_url:
            result = report_ai_usage.send("https://example.test", "dtr_secret", {"period_kind": "weekly"})
        request = open_url.call_args.args[0]
        self.assertEqual("Bearer dtr_secret", request.headers["Authorization"])
        self.assertEqual({"period_kind": "weekly"}, json.loads(request.data))
        self.assertEqual(7, result["snapshot_id"])


if __name__ == "__main__":
    unittest.main()
