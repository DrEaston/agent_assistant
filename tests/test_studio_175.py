"""Two Codex slots on one PC (Studio #175, docs/pc_codex_slots_plan.md, step 2: the server)."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import builds as builds_module
from core.chat.builds import Builds, slot_identity
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class CodexSlotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "slots.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.sent = []
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda work: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, requirements=()):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, list(requirements))
        return cur.lastrowid

    def start(self, report=None, rank=1):
        return self.builds.start(self.chats.create("Synthetic")["id"], "work", report_id=report, rank=rank)

    def allowance(self, remaining=90.0, days_left=3.0):
        now = time.time()
        UsageMonitor(self.db).record_snapshot(1, {
            "provider": "openai", "source_kind": "codex_session_log", "product": "shared_agent_pool",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Codex shared pool",
            "availability": "current", "observed_at": now, "remaining_percent": remaining,
            "reset_at": now + days_left * 86400})

    def checkin(self, worker, slots=2):
        return self.builds.codex_checkin({"worker_id": worker, "dieter_repo": True, "slots": slots})

    def two_slots_ready(self):
        self.builds.set_setting(1, "codex_slots_per_machine", "2")
        self.allowance()
        self.assertIsNone(self.checkin("pc/slot-1"))
        self.assertIsNone(self.checkin("pc/slot-2"))

    def test_studio_175_unset_setting_keeps_one_build_per_pc(self):
        self.allowance()
        self.assertIsNone(self.checkin("pc/slot-1"))
        self.assertIsNone(self.checkin("pc/slot-2"))
        first, second = self.start(self.report()), self.start(self.report())
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        self.assertIsNone(self.checkin("pc/slot-2"))
        self.assertEqual(self.builds._row(second["id"])["status"], "queued")
        self.assertEqual(self.builds.codex_status(1)["machines"][0]["limit_reason"], "the slots setting is 1")

    def test_studio_175_slot_identity_keeps_old_worker_ids_as_one_slot(self):
        self.assertEqual(slot_identity("pc/slot-2"), ("pc", 2))
        self.assertEqual(slot_identity("laptop"), ("laptop", 1))
        self.assertEqual(slot_identity("odd/slot-0"), ("odd/slot-0", 1))

    def test_studio_175_two_slots_on_one_pc_take_two_different_builds(self):
        self.two_slots_ready()
        first, second, third = self.start(self.report()), self.start(self.report()), self.start(self.report())
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        self.assertEqual(self.checkin("pc/slot-2"), second["id"])
        self.assertIsNone(self.checkin("pc/slot-1"))  # one build per slot
        self.assertIsNone(self.checkin("pc/slot-3"))  # beyond the PC's limit of two
        self.assertEqual(self.builds._row(third["id"])["status"], "queued")
        machines = self.builds.codex_status(1)["machines"]
        self.assertEqual(machines[0]["capacity"], 2)
        held = {s["worker_id"]: s["build_id"] for s in machines[0]["slots"]}
        self.assertEqual((held["pc/slot-1"], held["pc/slot-2"]), (first["id"], second["id"]))

    def test_studio_175_a_worker_without_slots_still_runs_one_build(self):
        self.allowance()
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        first, second = self.start(self.report()), self.start(self.report())
        self.assertEqual(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}), first["id"])
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        self.assertEqual(self.builds._row(second["id"])["status"], "queued")

    def test_studio_175_unknown_or_tight_allowance_leaves_the_second_slot_idle(self):
        self.builds.set_setting(1, "codex_slots_per_machine", "2")
        self.assertIsNone(self.checkin("pc/slot-1"))
        self.assertIsNone(self.checkin("pc/slot-2"))
        first, second = self.start(self.report()), self.start(self.report())
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        self.assertIsNone(self.checkin("pc/slot-2"))  # no Codex reading at all
        idle = [s for s in self.builds.codex_slots(1)[0]["slots"] if s["worker_id"] == "pc/slot-2"][0]
        self.assertIn("allowance", idle["idle_reason"])
        self.allowance(remaining=20.0, days_left=5.0)  # 20% left with most of the week to go
        self.assertIsNone(self.checkin("pc/slot-2"))
        self.allowance(remaining=80.0, days_left=5.0)
        self.assertEqual(self.checkin("pc/slot-2"), second["id"])

    def test_studio_175_slots_setting_caps_a_pc(self):
        self.two_slots_ready()
        self.builds.set_setting(1, "codex_slots_per_machine", "1")
        first, second = self.start(self.report()), self.start(self.report())
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        self.assertIsNone(self.checkin("pc/slot-2"))
        self.assertEqual(self.builds._row(second["id"])["status"], "queued")
        idle = [s for s in self.builds.codex_slots(1)[0]["slots"] if s["worker_id"] == "pc/slot-2"][0]
        self.assertEqual(idle["idle_reason"], "the slots setting is 1")

    def test_studio_175_simultaneous_slot_reservations_never_share_a_build_or_pass_the_limit(self):
        # Both slots race inside the reservation boundary, where every gate is rechecked.
        self.two_slots_ready()
        only = self.start(self.report())
        capabilities = self.builds._clean_capabilities({"dieter_repo": True})
        barrier = threading.Barrier(2, timeout=5)
        results = []

        def reserve(worker):
            token = set_current_user_id(1)
            try:
                barrier.wait()
                results.append(self.builds._reserve_codex_build(only["id"], 1, worker, capabilities))
            except Exception as exc:  # surfaced by the assertion below
                results.append(exc)
            finally:
                reset_current_user_id(token)

        threads = [threading.Thread(target=reserve, args=(w,), daemon=True) for w in ("pc/slot-1", "pc/slot-2")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.builds._machine_active(1, "pc")), 1)

        self.builds.set_setting(1, "codex_slots_per_machine", "1")
        second = self.start(self.report())
        free = "pc/slot-1" if self.builds._row(only["id"])["claimed_by_worker"] == "pc/slot-2" else "pc/slot-2"
        self.assertFalse(self.builds._reserve_codex_build(second["id"], 1, free, capabilities))

    def test_studio_175_a_stale_slot_loses_its_build_and_the_other_slot_carries_on(self):
        self.two_slots_ready()
        first, second, third = self.start(self.report()), self.start(self.report()), self.start(self.report())
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        self.assertEqual(self.checkin("pc/slot-2"), second["id"])
        stale = time.time() - builds_module.STALE_SECONDS - 60
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?", (stale, first["id"]))
        self.db._commit()
        self.assertNotIn("pc/slot-1", self.builds._machine_active(1, "pc"))
        self.assertEqual(self.builds._machine_active(1, "pc"), {"pc/slot-2": second["id"]})
        self.assertEqual(self.checkin("pc/slot-1"), third["id"])  # the restarted slot takes only new work

    def test_studio_175_conflicting_or_ineligible_work_waits_while_later_work_starts(self):
        self.two_slots_ready()
        first = self.start(self.report(), rank=1)
        self.builds.declare_claims(first["id"], ["core/shared.py"])
        self.assertEqual(self.checkin("pc/slot-1"), first["id"])
        conflict = self.start(self.report(), rank=0)
        self.builds.declare_claims(conflict["id"], ["core/shared.py"])
        needs_gpu = self.start(self.report(["needs_gpu"]), rank=0)
        independent = self.start(self.report(), rank=9)
        self.builds.declare_claims(independent["id"], ["apps/assistant/independent.py"])
        self.assertEqual(self.checkin("pc/slot-2"), independent["id"])
        self.assertEqual(self.builds._row(conflict["id"])["status"], "queued")
        self.assertEqual(self.builds._row(needs_gpu["id"])["status"], "queued")

    def test_studio_175_picker_treats_a_one_slot_worker_as_before(self):
        self.builds.set_setting(1, "runner_preference", "codex")
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        self.assertFalse(self.builds._codex_busy(1))
        self.start(self.report())
        self.assertTrue(self.builds._codex_busy(1))  # one slot, one queued build: full

    def test_studio_175_picker_counts_free_slots(self):
        self.builds.set_setting(1, "runner_preference", "codex")
        self.two_slots_ready()
        self.start(self.report())
        self.assertFalse(self.builds._codex_busy(1))  # a second live slot has room
        self.start(self.report())
        self.assertTrue(self.builds._codex_busy(1))

if __name__ == "__main__":
    unittest.main()
