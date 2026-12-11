import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import refresh_claude_usage


class ClaudeUsageRefreshTests(unittest.TestCase):
    def test_studio_112_fresh_reading_skips_claude(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"claude_sent_at": 10_000}), encoding="utf-8")
            runner = mock.Mock()
            result = refresh_claude_usage.refresh(now=20_000, state_path=state,
                                                  token_loader=mock.Mock(), runner=runner)
        self.assertEqual(0, result)
        runner.assert_not_called()

    def test_studio_112_stale_reading_runs_smallest_claude_session_with_scoped_token(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"claude": 1}), encoding="utf-8")
            runner = mock.Mock(return_value=mock.Mock(returncode=0))
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "old"}):
                result = refresh_claude_usage.refresh(now=20_000, state_path=state,
                                                      token_loader=lambda: "secret", runner=runner)
                self.assertEqual("old", os.environ["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertEqual(0, result)
        command = runner.call_args.args[0]
        self.assertIn("haiku", command)
        self.assertEqual("secret", runner.call_args.kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertIs(subprocess.DEVNULL, runner.call_args.kwargs["stdout"])

    def test_missing_unattended_credential_does_not_start_claude(self):
        runner = mock.Mock()
        result = refresh_claude_usage.refresh(now=20_000, state_path="missing",
                                              token_loader=lambda: "", runner=runner)
        self.assertEqual(1, result)
        runner.assert_not_called()
