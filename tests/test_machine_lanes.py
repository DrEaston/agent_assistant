"""Lanes by computer on Studio Now (Studio #394). Made-up machine names only."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from core.chat import machine_lanes
from database import Database, reset_current_user_id, set_current_user_id

ROLES = json.dumps({"primary": "pc-a", "laptop": "pc-b", "primary_name": "Bertha"})


class MachineLaneTests(unittest.TestCase):
    def setUp(self):
        from core.chat.builds import Builds
        from core.chat.store import ChatStore

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "lanes.db"))
        self.db.init()
        token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(token))
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)

    def _checkin(self, worker_id, age=0):
        self.builds._conn().execute(
            "INSERT OR REPLACE INTO dieter_codex_workers (worker_id, seen_at, capabilities_json, machine_id, slot, slots) "
            "VALUES (?, ?, '{}', ?, ?, 2)", (worker_id, time.time() - age, worker_id.split("/")[0],
                                             int(worker_id.rsplit("-", 1)[1])))
        self.db._commit()

    def _lanes(self, raw=ROLES):
        data = machine_lanes.snapshot(self.builds, 1, raw_assignments=raw)
        return data, {l["name"]: l for c in data["computers"] for l in c["lanes"]}

    def test_without_assignments_every_lane_is_planned_and_workers_are_unmapped(self):
        self._checkin("pc-a/slot-1")
        data, lanes = self._lanes(raw="")
        self.assertTrue(all(l["status"] == "planned" for l in lanes.values()))
        self.assertEqual(data["available"], 0)
        self.assertEqual([u["worker"] for u in data["unmapped"]], ["pc-a/slot-1"])

    def test_conflicting_assignment_is_not_trusted(self):
        _, lanes = self._lanes(raw=json.dumps({"primary": "x", "laptop": "x"}))
        self.assertTrue(all(l["status"] == "planned" for l in lanes.values()))

    def test_ready_offline_and_disabled_are_separate_and_only_ready_counts(self):
        self._checkin("pc-a/slot-1")
        self._checkin("pc-a/slot-2", age=3600)
        data, lanes = self._lanes()
        self.assertEqual(lanes["Bertha · Codex 1"]["status"], "ready")
        self.assertEqual(lanes["Bertha · Codex 2"]["status"], "disabled")  # slots setting is 1
        self.assertEqual(lanes["Bertha · Claude 1"]["status"], "planned")
        self.assertEqual(data["available"], 1)
        self.builds.set_codex_slots(1, 2)
        _, lanes = self._lanes()
        self.assertEqual(lanes["Bertha · Codex 2"]["status"], "offline")

    def test_laptop_is_standby_and_never_counted(self):
        self._checkin("pc-b/slot-1")
        data, lanes = self._lanes()
        self.assertEqual(lanes["Laptop · Overflow 1"]["status"], "standby")
        self.assertEqual(data["available"], 0)
        self.assertEqual(data["unmapped"], [])

    def test_a_spoofed_name_on_another_computer_is_unmapped(self):
        self._checkin("pc-c/slot-1")
        data, lanes = self._lanes()
        self.assertEqual(lanes["Bertha · Codex 1"]["status"], "offline")
        self.assertEqual(data["available"], 0)
        self.assertEqual(len(data["unmapped"]), 1)

    def test_busy_lane_links_its_report(self):
        self._checkin("pc-a/slot-1")
        chat = self.chats.create("Lane test")
        now_at = time.time()
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, model, report_id, claimed_by_worker, created_at, updated_at) "
            "VALUES (?, 1, 'x', 'working', 'codex', 394, 'pc-a/slot-1', ?, ?)", (chat["id"], now_at, now_at))
        self.db._commit()
        self.builds._start_execution(cur.lastrowid, "codex", "pc-a/slot-1")
        data, lanes = self._lanes()
        lane = lanes["Bertha · Codex 1"]
        self.assertEqual((lane["status"], lane["report_id"]), ("busy", 394))
        self.assertEqual((data["busy"], data["available"]), (1, 0))

    def test_ask_and_gpu_are_listed_apart_from_build_capacity(self):
        data, _ = self._lanes()
        self.assertEqual([s["name"] for s in data["services"]],
                         ["Bertha · Ask", "Bertha · GPU Research", "Laptop · Ask"])


if __name__ == "__main__":
    unittest.main()


class TakeOneJobTests(MachineLaneTests):
    """Laptop overflow: one tap, one check, at most one job, then standby (Studio #394)."""

    def setUp(self):
        super().setUp()
        import os
        from unittest import mock
        patcher = mock.patch.dict(os.environ, {"DIETER_MACHINE_LANES": ROLES, "DIETER_GITHUB_TOKEN": "gh",
                                                  "DIETER_BUILD_TOKEN": "secret"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _caps(self, worker):
        return {"worker_id": worker, "on_pc": True, "dieter_repo": True, "attempts": True}

    def test_laptop_does_not_pick_up_without_a_tap(self):
        self.assertIsNone(self.builds.codex_checkin(self._caps("pc-b/slot-1")))

    def test_one_pending_request_and_cancel(self):
        ok, _ = machine_lanes.take_one(self.builds, 1)
        self.assertTrue(ok)
        self.assertFalse(machine_lanes.take_one(self.builds, 1)[0])
        data, lanes = self._lanes()
        self.assertEqual(lanes["Laptop · Overflow 1"]["status"], "offline")  # no check-in yet
        self.assertTrue(data["laptop_pending"])
        self.assertTrue(machine_lanes.cancel(self.builds, 1))
        self.assertIsNone(machine_lanes.consume_permit(self.builds, "pc-b"))

    def test_permit_is_spent_by_one_checkin_even_with_nothing_queued(self):
        machine_lanes.take_one(self.builds, 1)
        self.assertIsNone(self.builds.codex_checkin(self._caps("pc-b/slot-1")))
        self.assertIsNone(machine_lanes.consume_permit(self.builds, "pc-b"))
        self.assertEqual(machine_lanes.last_result(self.builds, 1), "empty")
        _, lanes = self._lanes()
        self.assertEqual(lanes["Laptop · Overflow 1"]["status"], "standby")

    def test_permit_expires(self):
        machine_lanes.take_one(self.builds, 1, now=time.time() - machine_lanes.PERMIT_SECONDS - 5)
        self.assertIsNone(machine_lanes.consume_permit(self.builds, "pc-b"))
        self.assertEqual(machine_lanes.last_result(self.builds, 1), "expired")

    def test_no_tap_while_laptop_is_busy(self):
        self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (user_id, chat_id, status, model, claimed_by_worker, request, created_at, "
            "updated_at) VALUES (1, 1, 'working', 'codex', 'pc-b/slot-1', 'x', ?, ?)", (time.time(), time.time()))
        self.db._commit()
        ok, _ = machine_lanes.take_one(self.builds, 1)
        self.assertFalse(ok)

    def test_unassigned_laptop_cannot_be_tapped(self):
        self.assertFalse(machine_lanes.take_one(self.builds, 1, raw_assignments="")[0])

    def test_primary_workers_ignore_permits(self):
        machine_lanes.take_one(self.builds, 1)
        self.builds.codex_checkin(self._caps("pc-a/slot-1"))
        self.assertIsNotNone(machine_lanes.current_permit(self.builds, 1))

    def test_one_tap_takes_at_most_one_job_and_is_not_rearmed(self):
        self.builds.pause_for_limit(1, time.time() + 7200)  # Claude paused, so queued work goes to Codex
        first = self.builds.start(self.chats.create("a")["id"], "work")["id"]
        second = self.builds.start(self.chats.create("b")["id"], "work")["id"]
        machine_lanes.take_one(self.builds, 1)
        self.assertEqual(self.builds.codex_checkin(self._caps("pc-b/slot-1")), first)
        self.assertEqual(machine_lanes.last_result(self.builds, 1), "taken")
        self.assertIsNone(self.builds.codex_checkin(self._caps("pc-b/slot-1")))  # no second job
        self.builds.update(first, reply="Done.")  # finishing does not rearm it
        self.assertIsNone(self.builds.codex_checkin(self._caps("pc-b/slot-1")))
        self.assertEqual(self.builds._row(second)["status"], "queued")
