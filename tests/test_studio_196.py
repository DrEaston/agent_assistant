"""Studio #196: a ready build waiting behind a busy Codex is offered to Claude Duet's lane instead."""

import time
import unittest
from unittest import mock

from core.chat import lanes
from tests.test_studio_163 import Studio163AutomaticDuetTests as _Base


class Studio196SpillTests(unittest.TestCase):
    setUp, tearDown = _Base.setUp, _Base.tearDown
    report, current_credit = _Base.report, _Base.current_credit

    def codex_pc(self, capacity=1, live=True):
        """One live laptop worker with this many slots (or none checked in)."""
        for patcher in (mock.patch.object(self.builds, "_live_machines",
                                          return_value={"curtis_laptop": ["curtis_laptop/slot-1"]} if live else {}),
                        mock.patch.object(self.builds, "machine_capacity", return_value={"capacity": capacity})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def codex_build(self, title, area="Assistant", status="queued", requirements=()):
        report = self.report(title, area, requirements)
        build = self.builds.start(self.chats.create(title)["id"], "work", report_id=report["id"], area=area)
        self.builds._set(build["id"], status=status, model=lanes.CODEX, builder_lane=lanes.CODEX,
                         updated_at=time.time())
        return report, self.builds._row(build["id"])

    def busy(self):
        """Codex is running one build (Trainer) on its one slot."""
        self.current_credit()
        self.codex_pc(capacity=1)
        return self.codex_build("Running on Codex", area="Trainer", status="working")

    def test_studio_196_queued_codex_build_goes_to_duet_when_codex_is_full(self):
        _running, _ = self.busy()
        report, queued = self.codex_build("Waiting behind Codex")
        row = self.builds.duet_claim("duet-worker-1")
        self.assertEqual(row["id"], queued["id"])
        self.assertEqual((row["status"], row["builder_lane"], row["model"], row["claimed_by_worker"]),
                         ("working", lanes.CLAUDE_DUET, lanes.CLAUDE_DUET, "duet-worker-1"))
        self.assertTrue(row["lease_token"])
        self.assertEqual(self.studio.builder_lane(report["id"]), lanes.CLAUDE_DUET)  # timeline shows Claude Duet
        self.assertIn("Moved from Codex's queue to Claude Duet", row["progress"])
        # Codex can never also build it: its reservation needs a queued build on its lane.
        self.assertFalse(self.builds._reserve_codex_build(row["id"], 1, "curtis_laptop/slot-1",
                                                          self.builds._clean_capabilities({})))
        self.assertTrue(self.builds.duet_renew(row["id"], row["lease_token"], "duet-worker-1"))

    def test_studio_196_codex_with_a_free_slot_keeps_its_queue(self):
        self.current_credit()
        self.codex_pc(capacity=2)
        self.codex_build("Running on Codex", area="Trainer", status="working")
        _report, queued = self.codex_build("Next for Codex")
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        self.assertEqual(self.builds._row(queued["id"])["builder_lane"], lanes.CODEX)

    def test_studio_196_no_codex_worker_checked_in_counts_as_busy(self):
        self.current_credit()
        self.codex_pc(live=False)
        _report, queued = self.codex_build("Nobody to run it")
        self.assertEqual(self.builds.duet_claim("duet-worker-1")["id"], queued["id"])

    def test_studio_196_pc_only_held_pinned_and_same_area_builds_stay_with_codex(self):
        self.busy()
        _pc, pc_only = self.codex_build("Needs his PC", area="Kitchen", requirements=("pc_repo",))
        approval_report, approval = self.codex_build("Waits on approval", area="Music")
        self.db.connect().execute("INSERT INTO studio_approval_requirements (report_id, approval_class, state) "
                                  "VALUES (?, 'looks', 'pending')", (approval_report["id"],))
        self.db._commit()
        pinned_report, pinned = self.codex_build("Pinned to Codex", area="Studio")
        self.studio.set_builder_lane(pinned_report["id"], lanes.CODEX)
        _same, same_area = self.codex_build("Same area as Codex's build", area="Trainer")
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        for build in (pc_only, approval, pinned, same_area):
            kept = self.builds._row(build["id"])
            self.assertEqual((kept["status"], kept["builder_lane"]), ("queued", lanes.CODEX))

    def test_studio_196_duet_takes_its_own_work_first_and_moves_one_at_a_time(self):
        self.busy()
        _first, first = self.codex_build("First waiting")
        _second, second = self.codex_build("Second waiting", area="Kitchen")
        own = self.report("Assigned to Duet", area="Music")
        self.studio.set_builder_lane(own["id"], lanes.CLAUDE_DUET)
        mine = self.builds.start(self.chats.create("Duet's own")["id"], "work", report_id=own["id"], area="Music")
        self.assertEqual(self.builds.duet_claim("duet-worker-1")["id"], mine["id"])
        self.assertIsNone(self.builds.duet_claim("duet-worker-2"))  # Duet already has an attempt going
        self.builds._set(mine["id"], status="replied")
        self.assertEqual(self.builds.duet_claim("duet-worker-1")["id"], first["id"])
        self.assertEqual(self.builds._row(second["id"])["builder_lane"], lanes.CODEX)

    def test_studio_196_moved_build_returns_to_the_queue_when_its_lease_runs_out(self):
        self.busy()
        report, queued = self.codex_build("Waiting behind Codex")
        row = self.builds.duet_claim("duet-worker-1")
        self.builds._set(row["id"], lease_until=time.time() - 1)
        self.assertEqual(self.builds.recover_duet(1), [row["id"]])
        back = self.builds._row(row["id"])
        self.assertEqual((back["status"], back["claimed_by_worker"]), ("queued", ""))
        self.assertNotEqual(back["builder_lane"], lanes.CLAUDE_DUET)
        self.assertEqual(self.studio.builder_lane(report["id"]), "")

    def test_studio_196_no_credit_moves_nothing(self):
        self.codex_pc(capacity=1)
        self.codex_build("Running on Codex", area="Trainer", status="working")
        _report, queued = self.codex_build("Waiting behind Codex")
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        self.assertEqual(self.builds._row(queued["id"])["builder_lane"], lanes.CODEX)


if __name__ == "__main__":
    unittest.main()
