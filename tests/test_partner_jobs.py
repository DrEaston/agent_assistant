"""Synthetic sessions only. No network, provider accounts or real worker credentials."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from apps.issues.partner_jobs import PartnerJobs, ProjectPolicy, SimulatedDevice
from tests import test_studio_489_project_access as access


class PartnerJobsTests(unittest.TestCase):
    setUpBase = access.ProjectAccessTests.setUp
    enroll = access.ProjectAccessTests.enroll
    grant = access.ProjectAccessTests.grant
    space = access.ProjectAccessTests.space

    def setUp(self):
        self.setUpBase()
        self.enroll(self.partner)
        self.share = self.grant()
        self.policy = ProjectPolicy(self.project, "a" * 40, ("app/example.py",), ("read", "test"), 8, 8)
        self.pc = SimulatedDevice(self.owner, "first", "codex", True)
        self.second = SimulatedDevice(self.partner, "second", "claude", True)
        with access.signed_in(self.owner):
            self.draft = self.space(self.share).add("draft", "Synthetic change")

    def queue(self, **changes):
        return PartnerJobs(self.space(self.share), replace(self.policy, **changes))

    def request(self, actor):
        with access.signed_in(actor):
            return self.queue().request(self.draft, 1)

    def test_request_is_not_consent_and_device_is_bound(self):
        job = self.request(self.partner)
        with access.signed_in(self.owner):
            q = self.queue()
            self.assertIsNone(q.claim(self.pc))
            with self.assertRaises(PermissionError):
                q.accept(job, self.second)
            attempt = q.accept(job, self.pc)
            for wrong in (replace(self.pc, device="other"), replace(self.pc, provider="claude")):
                self.assertIsNone(q.claim(wrong))
                with self.assertRaises(PermissionError):
                    q.withdraw(attempt, wrong)
            claimed = q.claim(self.pc)
            self.assertEqual((self.partner, self.owner, self.pc.device, "codex", attempt),
                             tuple(claimed[k] for k in ("requester", "contributor", "device", "provider", "attempt")))
            self.assertEqual({"commit": "a" * 40, "files": ["app/example.py"], "tools": ["read", "test"]},
                             claimed["scope"])
            self.assertIsNone(q.claim(self.pc))
            q.finish(attempt, self.pc, success=True)
            with self.assertRaises(PermissionError):
                q.accept(job, self.pc)

    def test_stale_session_outsider_and_revocation(self):
        job = self.request(self.owner)
        with access.signed_in(self.partner):
            q = self.queue()
            attempt = q.accept(job, self.second)
        with access.signed_in(self.outsider):
            for queue in (q, self.queue()):
                with self.assertRaises(PermissionError):
                    queue.pending()
                with self.assertRaises(PermissionError):
                    queue.request(self.draft, 1)
                with self.assertRaises(PermissionError):
                    queue.claim(self.second)
        with access.signed_in(self.owner):
            with self.assertRaises(PermissionError):
                self.queue().withdraw(attempt, self.pc)
            self.space(self.share).revoke()
        with access.signed_in(self.partner):
            with self.assertRaises(PermissionError):
                q.claim(self.second)

    def test_withdraw_failure_and_explicit_handoff(self):
        job = self.request(self.owner)
        with access.signed_in(self.partner):
            q = self.queue()
            for bad in (replace(self.second, local_signed_in=False), replace(self.second, paid_enabled=True)):
                q.accept(job, self.second)
                self.assertIsNone(q.claim(bad))
                self.assertIsNone(q.claim(self.second))
            q.withdraw(q.accept(job, self.second), self.second)
            self.assertIsNone(q.claim(self.second))
            old = q.accept(job, self.second)
            q.claim(self.second)
            q.withdraw(old, self.second)
            new = q.accept(job, self.second)
            q.claim(self.second)
            with self.assertRaises(PermissionError):
                q.finish(old, self.second, success=True)
            q.finish(new, self.second, success=False)
        with access.signed_in(self.owner):
            q = self.queue()
            self.assertIsNone(q.claim(self.pc))
            q.accept(job, self.pc)
            self.assertEqual(job, q.claim(self.pc)["id"])

    def test_scope_and_draft_changes(self):
        job = self.request(self.partner)
        with access.signed_in(self.owner):
            q = self.queue()
            q.accept(job, self.pc)
            for change in (dict(commit="b" * 40), dict(files=("other",)), dict(tools=("edit",))):
                self.assertIsNone(self.queue(**change).claim(self.pc))
            for change in (dict(commit="main"), dict(files=("../other",)), dict(tools=("shell",))):
                with self.assertRaises(ValueError):
                    self.queue(**change).request(self.draft, 1)
            self.space(self.share).edit(self.draft, 1, "Changed")
            self.assertIsNone(q.claim(self.pc))
            with self.assertRaises(PermissionError):
                q.request(self.draft, 1)

    def test_equal_priorities_rotate_across_polls_and_keep_fifo(self):
        a, b, c, d = [self.request(who) for who in (self.owner, self.owner, self.partner, self.partner)]
        with access.signed_in(self.owner):
            for job in (a, b, c, d):
                self.queue().accept(job, self.pc)
            for expected in (a, c, b, d):
                q = self.queue()
                claim = q.claim(self.pc)
                self.assertEqual(expected, claim["id"])
                q.finish(claim["attempt"], self.pc, success=True)

    def test_limits_include_failures_and_reset_next_day(self):
        first = self.request(self.owner)
        second = self.request(self.partner)
        with access.signed_in(self.partner):
            q = self.queue()
            q.accept(first, self.second)
            q.finish(q.claim(self.second)["attempt"], self.second, success=False)
        with access.signed_in(self.owner):
            self.queue().accept(second, self.pc)
            self.assertIsNone(self.queue(person_limit=1).claim(self.pc))
            self.assertIsNone(self.queue(project_limit=1).claim(self.pc))
            self.conn.execute("UPDATE studio_partner_starts SET day=date('now','-1 day')")
            self.db._commit()
            self.assertIsNone(self.queue(person_limit=0).claim(self.pc))
            self.assertEqual(second, self.queue(person_limit=1, project_limit=1).claim(self.pc)["id"])

    def test_competing_polls_only_start_once(self):
        job = self.request(self.owner)
        with access.signed_in(self.partner):
            self.queue().accept(job, self.second)

        def poll(_):
            with access.signed_in(self.partner):
                return self.queue().claim(self.second)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(poll, range(2)))
        self.assertEqual([job], [row["id"] for row in results if row])

    def test_project_limit_is_shared_even_for_distinct_self_builds(self):
        for worker in (self.pc, self.second):
            job = self.request(worker.owner)
            with access.signed_in(worker.owner):
                q = self.queue(person_limit=1, project_limit=1)
                q.accept(job, worker)
                claim = q.claim(worker)
                if worker == self.pc:
                    q.finish(claim["attempt"], worker, success=True)
                else:
                    self.assertIsNone(claim)
                    self.assertEqual(job, self.queue(person_limit=1).claim(worker)["id"])

    def test_person_limit_skips_capped_requester_and_respects_priority(self):
        first = self.request(self.partner)
        with access.signed_in(self.partner):
            q = self.queue()
            q.accept(first, self.second)
            q.finish(q.claim(self.second)["attempt"], self.second, success=True)
        with access.signed_in(self.owner):
            q = self.queue(person_limit=1)
            q.space.priority(1)
            low = q.request(self.draft, 1)
            q.space.priority(5)
            capped = self.request(self.partner)
            q.space.priority(4)
            high = q.request(self.draft, 1)
            for job in (low, capped, high):
                q.accept(job, self.pc)
            self.assertEqual(high, q.claim(self.pc)["id"])
            self.assertIsNone(q.claim(self.pc))
