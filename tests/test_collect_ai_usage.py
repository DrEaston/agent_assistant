import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts import collect_ai_usage as collect

LIMITS = {"primary": {"used_percent": 12.5, "window_minutes": 300, "resets_at": 1796000000},
          "secondary": {"used_percent": 40, "window_minutes": 10080, "resets_at": 1796500000},
          "credits": {"has_credits": True, "unlimited": False, "balance": "25"}}


class CollectTests(unittest.TestCase):
    def test_codex_limits_become_remaining_percent_snapshots(self):
        snaps = collect.codex_snapshots(LIMITS, 1795990000)
        by = {s["period_kind"]: s for s in snaps}
        self.assertEqual(87.5, by["rolling"]["remaining_percent"])
        self.assertEqual(60, by["weekly"]["remaining_percent"])
        self.assertEqual(1796500000, by["weekly"]["reset_at"])
        self.assertEqual(25, by["credits"]["credit_balance"])
        self.assertTrue(all(s["source_kind"] == "codex_session_log" for s in snaps))

    def test_unlimited_credits_are_skipped(self):
        limits = dict(LIMITS, credits={"has_credits": True, "unlimited": True, "balance": None})
        self.assertNotIn("credits", [s["period_kind"] for s in collect.codex_snapshots(limits, 1)])

    def test_reads_newest_sample_from_session_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "2026" / "12" / "08"
            day.mkdir(parents=True)
            old = {"timestamp": "2026-12-08T10:00:00Z", "payload": {"type": "token_count", "rate_limits": LIMITS}}
            new_limits = dict(LIMITS, primary=dict(LIMITS["primary"], used_percent=30))
            new = {"timestamp": "2026-12-08T11:00:00Z", "payload": {"type": "token_count", "rate_limits": new_limits}}
            (day / "rollout-a.jsonl").write_text("\n".join(json.dumps(e) for e in (old, new)) + "\nnot json\n")
            limits, observed = collect.latest_codex_sample(tmp)
        self.assertEqual(30, limits["primary"]["used_percent"])
        self.assertEqual(1796727600, observed)

    def test_missing_folder_gives_nothing(self):
        self.assertIsNone(collect.latest_codex_sample("/nonexistent/sessions"))

    def test_claude_statusline_rate_limits(self):
        status = {"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 1796000000},
                                  "seven_day": {"used_percentage": 55, "resets_at": 1796500000}}}
        snaps = collect.claude_snapshots(status, 1795990000)
        self.assertEqual(["rolling", "weekly"], [s["period_kind"] for s in snaps])
        self.assertEqual(45, snaps[1]["remaining_percent"])
        self.assertEqual("claude_code", snaps[0]["product"])
        self.assertEqual([], collect.claude_snapshots({"model": "x"}, 1))

    def test_snapshots_are_accepted_by_the_monitor(self):
        from core.usage_monitor.service import UsageMonitor
        import database
        with tempfile.TemporaryDirectory() as tmp:
            db = database.Database(str(Path(tmp) / "t.db")) if hasattr(database, "Database") else None
            if db is None:
                self.skipTest("no Database class")
            monitor = UsageMonitor(db)
            import time
            now = time.time()
            for s in collect.codex_snapshots(LIMITS, now - 60) + collect.claude_snapshots(
                    {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": now + 3600}}}, now - 5):
                monitor.record_snapshot(1, s)
            # Database.close() intentionally keeps the app's shared connection alive. This
            # standalone Windows test owns its database, so release the file before temp cleanup.
            if db.conn is not None:
                db.conn.close()
                db.conn = None


if __name__ == "__main__":
    unittest.main()
