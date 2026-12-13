import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import collect_ai_usage, refresh_claude_usage
from core.usage_monitor.capabilities import CAPABILITIES


ROOT = Path(__file__).parent.parent
SPEC = importlib.util.spec_from_file_location("codex_build_worker_192", ROOT / "scripts" / "codex_build_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class Done:
    def __init__(self, code=0, out=""):
        self.returncode = code
        self.stdout = out


class Response:
    def __init__(self, headers):
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"content": []}'


class Studio192UsageRefreshTests(unittest.TestCase):
    def test_studio_192_claude_readings_are_stale_after_two_hours(self):
        self.assertEqual(2 * 60 * 60, CAPABILITIES["anthropic"]["freshness"]["rolling"])
        self.assertEqual(2 * 60 * 60, CAPABILITIES["anthropic"]["freshness"]["weekly"])

    def test_studio_192_oauth_usage_becomes_five_hour_and_weekly_snapshots(self):
        snapshots = collect_ai_usage.claude_oauth_snapshots({
            "five_hour": {"utilization": 12.5, "resets_at": "2026-12-13T00:00:00Z"},
            "seven_day": {"utilization": 40, "resets_at": "2026-12-19T00:00:00Z"},
        }, 1_765_000_000)
        self.assertEqual(["rolling", "weekly"], [row["period_kind"] for row in snapshots])
        self.assertEqual([87.5, 60], [row["remaining_percent"] for row in snapshots])
        self.assertTrue(all(row["source_kind"] == "claude_oauth_usage" for row in snapshots))

    def test_studio_192_refresh_posts_both_windows_without_starting_claude(self):
        headers = {
            "anthropic-ratelimit-unified-5h-utilization": "0.10",
            "anthropic-ratelimit-unified-5h-reset": "21000",
            "anthropic-ratelimit-unified-7d-utilization": "0.20",
            "anthropic-ratelimit-unified-7d-reset": "22000",
        }
        sent = []
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(refresh_claude_usage.reporter, "load_token", return_value="device-token"):
            state = Path(folder) / "usage.json"
            result = refresh_claude_usage.refresh(
                now=20_000, state_path=state, token_loader=lambda: "claude-token",
                opener=lambda request, timeout: Response(headers),
                sender=lambda url, token, snapshot: sent.append((url, token, snapshot)),
            )
            saved = json.loads(state.read_text())
        self.assertEqual(0, result)
        self.assertEqual(2, len(sent))
        self.assertEqual("device-token", sent[0][1])
        self.assertEqual([90, 80], [row[2]["remaining_percent"] for row in sent])
        self.assertEqual(20_000, saved["claude_sent_at"])


class Studio192WorkerUpdateTests(unittest.TestCase):
    def test_studio_192_worker_replaces_itself_from_main_only_between_builds(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            clone = root / "clone"
            (clone / ".git").mkdir(parents=True)
            installed = root / "codex_build_worker.py"
            installed.write_text("old\n", encoding="utf-8")
            calls = []

            def run(command, cwd, **kwargs):
                calls.append(command)
                return Done(out="new\n" if command[:2] == ["git", "show"] else "")

            with mock.patch.object(worker, "HOME", root):
                self.assertEqual("updated", worker.self_update(run, clone, installed))
                self.assertEqual("new\n", installed.read_text(encoding="utf-8"))
                (root / "codex-worker-build-active-slot-1").write_text("505")
                self.assertEqual("busy", worker.self_update(run, clone, installed))
        self.assertEqual(3, len(calls))  # fetch, show, and the new file's probe of Dieter (Studio #200)
        self.assertEqual("--probe", calls[2][-1])

    def test_studio_192_installer_removes_the_obsolete_refresh_task(self):
        text = (ROOT / "scripts" / "install_codex_worker.ps1").read_text(encoding="utf-8")
        self.assertIn('Unregister-ScheduledTask -TaskName "Dieter Claude usage refresh"', text)


if __name__ == "__main__":
    unittest.main()
