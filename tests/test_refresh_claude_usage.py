import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import refresh_claude_usage


class ClaudeUsageRefreshTests(unittest.TestCase):
    @staticmethod
    def response():
        response = mock.MagicMock()
        entered = response.__enter__.return_value
        entered.read.return_value = b'{"content": []}'
        entered.headers = {
            "anthropic-ratelimit-unified-5h-utilization": "0.10",
            "anthropic-ratelimit-unified-5h-reset": "21000",
            "anthropic-ratelimit-unified-7d-utilization": "0.20",
            "anthropic-ratelimit-unified-7d-reset": "22000",
        }
        return response

    def test_studio_112_fresh_reading_skips_claude(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"claude_sent_at": 19_000}), encoding="utf-8")
            runner = mock.Mock()
            result = refresh_claude_usage.refresh(now=20_000, state_path=state,
                                                  token_loader=mock.Mock(), runner=runner)
        self.assertEqual(0, result)
        runner.assert_not_called()

    def test_studio_112_stale_reading_uses_scoped_token_without_starting_claude(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"claude": 1}), encoding="utf-8")
            opener = mock.Mock(return_value=self.response())
            with mock.patch.object(refresh_claude_usage.reporter, "load_token", return_value="device"):
                result = refresh_claude_usage.refresh(now=20_000, state_path=state,
                                                      token_loader=lambda: "secret", opener=opener,
                                                      sender=mock.Mock())
        self.assertEqual(0, result)
        request = opener.call_args.args[0]
        self.assertEqual("Bearer secret", request.headers["Authorization"])
        self.assertEqual("POST", request.get_method())
        self.assertEqual("claude-code/2.1", request.headers["User-agent"])

    def test_missing_unattended_credential_does_not_start_claude(self):
        runner = mock.Mock()
        with tempfile.TemporaryDirectory() as folder:
            result = refresh_claude_usage.refresh(now=20_000, state_path=Path(folder) / "state.json",
                                                  token_loader=lambda: "", runner=runner,
                                                  failure_sender=mock.Mock())
        self.assertEqual(1, result)
        runner.assert_not_called()
