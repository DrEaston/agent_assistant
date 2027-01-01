"""Exercise the paired research check with a disposable journal and no network."""

import hashlib
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from apps.issues.research_clearance import ClearanceCheck, Decision, Reservations, answer, reservation_ref
from apps.issues.research_jobs import Checkout, Directive, Journal, Sample
from core.chat import routes


class ResearchClearance(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(Path("scripts").resolve()), *sys.path]))
        from scripts import ask_deeter_companion
        self.companion = ask_deeter_companion
        self.now = 100
        digest = hashlib.sha256(b"fixture").hexdigest()
        self.spec = Directive(7, 3, 4, "worker", "a" * 40, 1, "paired", (4, 8, 6), (1, 2, 1),
                              12, 4, 2, 3, (digest,) * 3, digest)
        self.current = Decision(self.spec, "prepare", "", True, False, True)
        self.lookup = Mock(return_value=self.current)
        self.pin = Mock(return_value="paired")
        self.auth = Mock(return_value={"user_id": 1, "worker_id": "paired"})
        self.broker = Mock()
        self.broker.claim.return_value = None
        self.enterContext(patch.multiple(routes, _ask_companion=self.broker, _ask_companion_auth=self.auth,
                                         _ask_companion_lanes=self.pin, _research_decision=self.lookup))
        self.lab = self.enterContext(patch.object(routes, "_lab_exchange", return_value={"lab": {"version": 2}}))
        self.post = self.enterContext(patch.object(self.companion, "post", side_effect=self.wait))
        self.check = self.new_check()

    def new_check(self, reservation=""):
        return ClearanceCheck(self.spec, "prepare", reservation, clock=lambda: self.now)

    def wait(self, base, path, token, body, **kwargs):
        self.assertEqual(path, "/ask/api/companion/wait")
        return routes.ask_companion_wait(json.loads(json.dumps(body)), token)

    def poll(self):
        return self.companion.work_once("https://example.invalid", "credential", "model", "plan",
                                        clearance=self.check)

    def grant(self, reservation=""):
        with self.check.admission() as read:
            return read(7, "prepare", reservation)

    def test_no_server_source_or_unpaired_device(self):
        body = {"research_check": self.check.request(), "worker_id": "paired", "user_id": 1}
        with patch.object(routes, "_research_decision", None):
            self.assertNotIn("research_accepted", routes.ask_companion_heartbeat(body, "token"))
        self.auth.return_value = None
        self.assertEqual(401, routes.ask_companion_heartbeat(body, "bad").status_code)
        for owner, device, pin in ((1, "other", "paired"), (1, "paired", None), (True, "paired", "paired")):
            self.auth.return_value = {"user_id": owner, "worker_id": device}
            self.pin.return_value = pin
            self.assertNotIn("research_accepted", routes.ask_companion_heartbeat(body, "token"))
        self.lookup.assert_not_called()
        self.pin.return_value = "paired"
        self.auth.return_value = {"user_id": 2, "worker_id": "paired"}
        self.assertNotIn("research_accepted", routes.ask_companion_heartbeat(body, "token"))
        self.lookup.assert_called_once_with(2, "paired", 7)

    def test_recheck_pin_and_reject_bad_request_before_lookup(self):
        request = self.check.request()
        for change in ({"approved": True}, {"build": True}, {"build": 2**63}, {"nonce": []},
                       {"scope": "private"}, {"device": "paired"}):
            body = {"research_check": dict(request, **change)}
            self.assertNotIn("research_accepted", routes.ask_companion_heartbeat(body, "token"))
        self.lookup.assert_not_called()
        self.pin.side_effect = ["paired", None]
        self.poll()
        self.assertIsNone(self.grant())
        self.assertEqual(self.pin.call_count, 2)

    def test_redacted_request_and_heartbeat(self):
        token = "b" * 48
        self.check = self.new_check(token)
        self.lookup.return_value = replace(self.current, reservation_ref=reservation_ref(token))
        request = self.check.request()
        self.assertEqual(set(request), {"build", "nonce", "scope"})
        body = {"research_check": request}
        self.assertNotIn("research_accepted", routes.ask_companion_heartbeat(body, "token"))
        self.assertTrue(self.durable().bind(self.lookup.return_value))
        reply = routes.ask_companion_heartbeat(body, "token")
        self.assertEqual(reply["research_accepted"], request["nonce"])
        for value in (token, "paired", "worker", self.spec.revision, self.spec.source_digest, reservation_ref(token)):
            self.assertNotIn(value, str((request, reply, self.check, self.lookup.return_value)))

    def test_approval_dependency_and_exact_scope_are_required(self):
        for change in ({"approved": 1}, {"revoked": True}, {"revoked": None}, {"dependencies_met": None},
                       {"stage": "train"}, {"reservation_ref": "b" * 64},
                       {"directive": replace(self.spec, reserve_cpu=5)},
                       {"directive": replace(self.spec, project=99)},
                       {"directive": replace(self.spec, device="other")},
                       {"directive": replace(self.spec, source_digest="d" * 64)}):
            self.lookup.return_value = replace(self.current, **change)
            self.poll()
            self.assertIsNone(self.grant(), change)
        self.lookup.side_effect = OSError("private")
        self.assertFalse(self.poll())
        self.assertIsNone(self.grant())
        self.assertEqual(self.broker.claim.call_count, self.lookup.call_count)

    def test_no_extension_replay_or_survival_after_restart(self):
        first = self.check.request()
        self.check.request()
        self.check.receive(first["nonce"])
        self.assertIsNone(self.grant())
        self.poll()
        accepted = self.post.call_args.args[3]["research_check"]["nonce"]
        self.now += 10
        with self.check.admission() as read:
            self.assertEqual(read(7, "prepare", "").expires, 115)
            self.assertEqual(read(7, "prepare", "").expires, 115)
            self.assertIsNone(read(7, "prepare", ""))
        self.check.receive(accepted)
        self.assertIsNone(self.grant())
        self.check = self.new_check()
        self.check.receive(accepted)
        self.assertIsNone(self.grant())
        for delay in (15, -1):
            request = self.check.request()
            self.now += delay
            self.check.receive(request["nonce"])
            self.assertIsNone(self.grant())

    def test_decision_and_both_pin_checks_share_studio_lock(self):
        events = []

        @contextmanager
        def lock():
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")

        self.pin.side_effect = lambda *_: events.append("pin") or "paired"
        self.lookup.side_effect = lambda *_: events.append("decision") or self.current
        with patch.object(routes.chat_builds.Builds, "_reservation_lock", lock()):
            self.poll()
        self.assertEqual(events, ["enter", "pin", "decision", "pin", "exit"])
        self.assertIsNotNone(self.grant())

    def test_expiry_or_new_request_between_local_reads(self):
        for expire in (True, False):
            self.poll()
            with self.check.admission() as read:
                self.assertIsNotNone(read(7, "prepare", ""))
                if expire:
                    self.now += 15
                else:
                    self.check.request()
                self.assertIsNone(read(7, "prepare", ""))

    def test_new_check_timeout_and_lab_directive_drop_clearance(self):
        self.poll()
        self.post.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.poll()
        self.check.receive(self.post.call_args.args[3]["research_check"]["nonce"])
        self.assertIsNone(self.grant())
        self.post.side_effect = self.wait
        self.lab.return_value = {"lab": {"version": 2, "run": "busy"}}
        self.poll()
        self.assertIsNone(self.grant())
        self.lab.return_value = {}
        self.broker.claim.return_value = dict(id=4, provider="model", model="test", messages=[])
        with patch.object(self.companion, "run_turn", return_value=Mock(stage_ms={})):
            self.post.side_effect = lambda *a, **kw: self.wait(*a, **kw) if a[1].endswith("/wait") else {}
            self.assertTrue(self.poll())
        self.assertIsNone(self.grant())

    def durable(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "studio.sqlite"
        store = Reservations(self.path, self.lookup)
        self.enterContext(patch.object(routes, "_research_decision", store))
        return store

    def test_lost_launch_response_blocks_replay_and_new_claim_after_restart(self):
        store = self.durable()
        token = "a" * 48
        self.check = self.new_check(token)
        decision = replace(self.current, reservation_ref=reservation_ref(token))
        self.lookup.return_value = decision
        self.poll()
        self.assertIsNone(self.grant(token))
        self.assertTrue(store.bind(decision))
        self.assertTrue(store.bind(decision))
        changed = replace(decision, directive=replace(self.spec, reserve_cpu=9))
        self.assertFalse(store.bind(changed))
        self.lookup.return_value = changed
        self.check = ClearanceCheck(changed.directive, "prepare", token, clock=lambda: self.now)
        self.poll()
        self.assertIsNone(self.grant(token))
        self.lookup.return_value = decision
        self.check = self.new_check(token)
        self.pin.side_effect = ["paired", None]
        self.poll()
        self.assertIsNone(self.grant(token))
        self.pin.side_effect = None
        body = {"research_check": self.check.request(), "wait_seconds": 0}
        self.assertIn("research_accepted", self.wait(None, "/ask/api/companion/wait", "token", body))
        restarted = Reservations(self.path, self.lookup)
        with patch.object(routes, "_research_decision", restarted):
            self.assertNotIn("research_accepted", self.wait(None, "/ask/api/companion/wait", "token", body))
            self.poll()
            self.assertIsNone(self.grant(token))
            self.assertFalse(restarted.bind(decision))
            self.lookup.return_value = self.current
            self.check = self.new_check()
            self.poll()
            self.assertIsNone(self.grant())
            self.assertTrue(restarted.revoke(self.spec, "prepare"))

    def test_revocation_before_binding_is_durable_and_scoped(self):
        store = self.durable()
        self.assertFalse(store.revoke(self.spec, "prepare"))
        self.poll()
        self.assertIsNone(self.grant())
        decision = replace(self.current, reservation_ref=reservation_ref("a" * 48))
        restarted = Reservations(self.path, self.lookup)
        self.assertFalse(restarted.bind(decision))
        self.assertTrue(restarted.bind(replace(decision, directive=replace(self.spec, owner=2))))

    def test_two_connections_race_revocation_and_two_launches(self):
        store = self.durable()
        other = Reservations(self.path, self.lookup)
        token = "b" * 48
        self.lookup.return_value = replace(self.current, reservation_ref=reservation_ref(token))
        self.assertTrue(store.bind(self.lookup.return_value))
        gate = Barrier(3, timeout=5)

        def launch(source):
            request = self.new_check(token).request()
            gate.wait()
            return bool(answer(1, "paired", self.pin, source, request))

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(launch, source) for source in (store, other)]
            gate.wait()
            committed = store.revoke(self.spec, "prepare")
            self.assertEqual(sum(task.result() for task in attempts), int(committed))
        self.check = self.new_check(token)
        self.poll()
        self.assertIsNone(self.grant(token))

    def test_reserve_then_reauthorize_the_exact_launch_outside_local_transaction(self):
        store = self.durable()
        args = self.spec, self.spec.worker, self.spec.revision
        journal = Journal(":memory:", binding=lambda: (1, "paired", "paired"), clearance=None,
                          clock=lambda: self.now, measure=lambda *_: Sample(self.now, 50, 100, None, None),
                          inspect_checkout=lambda *_: Checkout(self.spec.revision, True, "prepare", b"fixture", b"fixture"),
                          inspect_process=None, inspect_artifact=None)
        self.addCleanup(journal.db.close)
        journal.register(self.spec, authorized=self.spec)

        def decide(*_):
            self.assertFalse(journal.db.in_transaction)
            return self.current

        self.lookup.side_effect = decide
        for revoked in (True, False):
            self.current = replace(self.current, reservation_ref="", revoked=False)
            self.check = self.new_check()
            self.poll()
            with self.check.admission() as read:
                journal.clearance = read
                reservation = journal.claim(*args)[1]
            self.assertIsNone(read(7, "prepare", ""))
            self.check = self.new_check(reservation)
            self.poll()
            self.assertIsNone(self.grant(reservation))
            self.current = replace(self.current, reservation_ref=reservation_ref(reservation), revoked=revoked)
            if not revoked:
                self.assertTrue(store.bind(self.current))
            self.poll()
            with self.check.admission() as read:
                journal.clearance = read
                launch = journal.begin_launch(*args, reservation)
            self.assertEqual(journal.summary(7)["state"], "blocked" if revoked else "starting")
            self.assertEqual(launch is None, revoked)
        self.assertEqual(launch.inputs.source, b"fixture")
        self.assertIsNone(journal.begin_launch(*args, reservation))
