import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import refresh_claude_usage


ROOT = Path(__file__).parent.parent
SPEC = importlib.util.spec_from_file_location("codex_build_worker_179", ROOT / "scripts" / "codex_build_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class ClaudePlanRefreshTests(unittest.TestCase):
    @staticmethod
    def response():
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "five_hour": {"utilization": 10}, "seven_day": {"utilization": 20},
        }).encode()
        return response

    def test_studio_179_worker_runs_the_claude_refresh_from_its_clone(self):
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            clone = Path(folder)
            script = clone / "scripts" / "refresh_claude_usage.py"
            script.parent.mkdir()
            script.write_text("# installed with the worker clone\n", encoding="utf-8")
            result = worker.collect_claude_usage(
                lambda command, cwd, **kwargs: calls.append((command, cwd, kwargs)) or mock.Mock(returncode=0),
                clone,
            )
        self.assertEqual("ok", result)
        # The worker first tries main's copy (Studio #213); with none to read, it runs the clone's own.
        self.assertEqual([worker.sys.executable, str(script)], calls[-1][0])
        self.assertEqual(clone, calls[-1][1])
        self.assertEqual(240, calls[-1][2]["timeout"])

    def test_studio_179_readings_older_than_an_hour_are_refreshed(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"claude_sent_at": 10_000}), encoding="utf-8")
            opener = mock.Mock(return_value=self.response())
            with mock.patch.object(refresh_claude_usage.reporter, "load_token", return_value="device-token"):
                result = refresh_claude_usage.refresh(
                    now=10_000 + 60 * 60 + 1, state_path=state,
                    token_loader=lambda: "saved-token", opener=opener, sender=mock.Mock())
        self.assertEqual(0, result)
        self.assertEqual("Bearer saved-token", opener.call_args.args[0].headers["Authorization"])


if __name__ == "__main__":
    unittest.main()
