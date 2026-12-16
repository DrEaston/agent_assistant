"""Studio #217 (Dec 15 laptop outage): queued work moves off a silent Codex worker.

Always on used to write its own lane pick onto each report it started, which looked the same as Curtis's choice on the
report page, so the Duet spill and the Claude drain skipped those builds and they waited for the laptop. Now only his
choice pins a report; Dieter's picks are marked "auto"."""

import time
import unittest
from unittest import mock

from apps.issues import audit
from core.chat import lanes
from tests.test_studio_163 import Studio163AutomaticDuetTests as _Base


class Studio217FailoverTests(unittest.TestCase):
    setUp, tearDown = _Base.setUp, _Base.tearDown
    report, current_credit = _Base.report, _Base.current_credit

    def silent_laptop(self, quiet=20 * 60):
        """A Codex worker that last checked in `quiet` seconds ago, so no machine is live."""
        self.builds._conn().execute(
            "INSERT INTO dieter_codex_workers (worker_id, seen_at) VALUES ('curtis_laptop/slot-1', ?)",
            (time.time() - quiet,))
        self.db._commit()

    def codex_build(self, title, area="Assistant", status="queued"):
        report = self.report(title, area)
        build = self.builds.start(self.chats.create(title)["id"], "work", report_id=report["id"], area=area)
        self.builds._set(build["id"], status=status, model=lanes.CODEX, builder_lane=lanes.CODEX,
                         updated_at=time.time())
        return report, self.builds._row(build["id"])

    def test_studio_217_auto_lane_pick_does_not_hold_work_on_a_silent_laptop(self):
        self.current_credit()
        self.silent_laptop()
        report, queued = self.codex_build("Started by Always on")
        self.builds._set_report_lane(report["id"], lanes.CODEX)  # what Always on writes when it starts a report
        self.assertEqual(self.builds.report_lane(report["id"]), lanes.CODEX)
        self.assertEqual(self.builds.pinned_lane(report["id"]), "")
        self.assertTrue(self.builds._report_may_start(queued, lanes.CLAUDE_DUET))
        row = self.builds.duet_claim("duet-worker-1")
        self.assertEqual(row["id"], queued["id"])
        self.assertEqual(row["builder_lane"], lanes.CLAUDE_DUET)

    def test_studio_217_curtis_lane_choice_still_pins_and_is_never_overwritten(self):
        self.current_credit()
        self.silent_laptop()
        report, queued = self.codex_build("He chose Codex")
        self.studio.set_builder_lane(report["id"], lanes.CODEX)
        self.assertEqual(self.builds.pinned_lane(report["id"]), lanes.CODEX)
        self.assertFalse(self.builds._report_may_start(queued, lanes.CLAUDE_DUET))
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        self.assertEqual(self.builds._row(queued["id"])["builder_lane"], lanes.CODEX)

        # Always on starts another report he pinned to Duet: his choice stays, even when the start fails.
        own = self.report("He chose Duet", area="Music")
        self.studio.set_builder_lane(own["id"], lanes.CLAUDE_DUET)
        with mock.patch.object(self.builds, "idle_room", side_effect=[True, False]), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            self.builds.idle_pick(1, [own], lambda _id: False, [], lambda *_a: False)
        self.assertEqual(self.builds.report_lane(own["id"]), lanes.CLAUDE_DUET)
        self.assertEqual(self.builds.pinned_lane(own["id"]), lanes.CLAUDE_DUET)

    def test_studio_217_always_on_marks_its_own_pick_and_undoes_it_when_the_start_fails(self):
        report = self.report("Nobody chose")
        with mock.patch.object(self.builds, "idle_room", side_effect=[True, False]), \
                mock.patch.object(self.builds, "_someone_can_run", return_value=True), \
                mock.patch.object(self.builds, "report_eligible", return_value=True), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            self.builds.idle_pick(1, [report], lambda _id: False, [], lambda *_a: False)
        self.assertEqual(self.builds.report_lane(report["id"]), "")
        seen = []
        with mock.patch.object(self.builds, "idle_room", side_effect=[True, False]), \
                mock.patch.object(self.builds, "_someone_can_run", return_value=True), \
                mock.patch.object(self.builds, "report_eligible", return_value=True), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            self.builds.idle_pick(1, [report], lambda _id: seen.append(_id) or True, [], lambda *_a: False)
        self.assertEqual(seen, [report["id"]])
        self.assertEqual(self.builds.report_lane(report["id"]), lanes.CODEX)
        self.assertEqual(self.builds.pinned_lane(report["id"]), "")

    def test_studio_217_older_codex_rows_count_as_automatic_other_lanes_as_his(self):
        self.builds._lanes_table()
        conn = self.db.connect()
        old_codex, old_duet = self.report("Old Codex row"), self.report("Old Duet row")
        conn.execute("INSERT INTO studio_report_lanes (report_id, lane, source) VALUES (?, 'codex', '')",
                     (old_codex["id"],))
        conn.execute("INSERT INTO studio_report_lanes (report_id, lane, source) VALUES (?, 'claude_duet', '')",
                     (old_duet["id"],))
        self.db._commit()
        self.assertEqual(self.builds.pinned_lane(old_codex["id"]), "")
        self.assertEqual(self.builds.pinned_lane(old_duet["id"]), lanes.CLAUDE_DUET)

    def test_studio_217_working_build_on_a_silent_laptop_is_not_moved(self):
        self.current_credit()
        self.silent_laptop()
        _report, working = self.codex_build("Building on the laptop", status="working")
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        kept = self.builds._row(working["id"])
        self.assertEqual((kept["status"], kept["builder_lane"]), ("working", lanes.CODEX))

    def test_studio_217_audit_names_a_silent_codex_worker_and_what_can_move(self):
        self.current_credit()
        self.silent_laptop(quiet=40 * 60)
        now = time.time()
        self.codex_build("Waiting one")
        pinned, _ = self.codex_build("He chose Codex", area="Music")
        self.studio.set_builder_lane(pinned["id"], lanes.CODEX)
        found = audit.stale_worker(self.db, 1, now, builds=self.builds)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["check"], "stale_worker")
        self.assertIn("hasn't checked in for 40 min", found[0]["text"])
        self.assertIn("2 builds wait on its lane", found[0]["text"])
        self.assertIn("1 of them can go to another runner", found[0]["text"])

    def test_studio_217_audit_quiet_for_a_fresh_or_paused_worker_and_threshold_is_a_setting(self):
        self.silent_laptop(quiet=10 * 60)
        now = time.time()
        self.codex_build("Waiting")
        self.assertEqual(audit.stale_worker(self.db, 1, now, builds=self.builds), [])
        self.builds.set_setting(1, "runner_stale_minutes", "5")
        self.assertEqual(len(audit.stale_worker(self.db, 1, now, builds=self.builds)), 1)
        with mock.patch.object(self.builds, "codex_paused_until", return_value=now + 3600):
            self.assertEqual(audit.stale_worker(self.db, 1, now, builds=self.builds), [])


if __name__ == "__main__":
    unittest.main()
