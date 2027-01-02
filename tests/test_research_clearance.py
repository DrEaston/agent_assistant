"""Exercise the paired research check with a disposable journal and no network."""

import hashlib
import json
import sqlite3
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from apps.issues import routes as studio_routes
from apps.issues.research_authority import APPROVE, DECLINE, StudioAuthority, install_simulation, owner_router
from apps.issues.research_clearance import (
    ClaimRegistration, ClearanceCheck, Decision, Reservations, StageReceipt, answer, reservation_ref,
)
from apps.issues.research_jobs import (
    Artifact, Checkout, Directive, Journal, LocalGPU, ProcessEvidence, Sample, STAGES,
)
from apps.issues.research_sequence import SharedSequence, initial_record
from apps.issues.store import Invalid, StudioStore
from core.chat import routes
from database import Database, reset_current_user_id, set_current_user_id


class GenerationBucket:
    """Each reader has its own snapshot. A stale writer cannot change the object."""

    def __init__(self, spec):
        self.name = f"research-sequences/v1/{spec.owner}/{spec.build}.json"
        self.data = json.dumps(initial_record(spec)).encode()
        self.generation = 1
        self.lock = Lock()
        self.before_write = None
        self.lose_reply = False

    def get_blob(self, name, *, timeout, retry):
        if name != self.name or self.data is None:
            return None
        with self.lock:
            data = self.data
            blob = Mock(generation=self.generation, size=len(data))

        def download(*, if_generation_match, raw_download, timeout, retry):
            if if_generation_match != blob.generation:
                raise RuntimeError("wrong read generation")
            # The SDK clears Blob.generation when the response lacks that header.
            # Every subsequent write must still target the original generation.
            blob.generation = None
            return data

        def upload(value, *, content_type, if_generation_match, timeout, retry):
            if self.before_write:
                self.before_write()
            with self.lock:
                if if_generation_match != self.generation:
                    raise FileExistsError("stale write")
                self.data = value.encode()
                self.generation += 1
                if self.lose_reply:
                    raise TimeoutError

        blob.download_as_bytes = download
        blob.upload_from_string = upload
        return blob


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

    def journal(self, path=":memory:"):
        journal = Journal(path, binding=lambda: (1, "paired", "paired"), clearance=None,
                          clock=lambda: self.now, measure=lambda *_: Sample(self.now, 50, 100, None, None),
                          inspect_checkout=lambda *_: Checkout(self.spec.revision, True, "prepare", b"fixture", b"fixture"),
                          inspect_process=None, inspect_artifact=None)
        self.addCleanup(journal.db.close)
        journal.register(self.spec, authorized=self.spec)
        return journal

    def test_reserve_then_reauthorize_the_exact_launch_outside_local_transaction(self):
        store = self.durable()
        args = self.spec, self.spec.worker, self.spec.revision
        journal = self.journal()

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

    def test_paired_registration_recovers_lost_reply_and_commits_once_across_restart(self):
        self.durable()
        local = self.path.with_name("local.sqlite")
        journal = self.journal(local)
        args = self.spec, self.spec.worker, self.spec.revision

        def decide(*_):
            self.assertFalse(journal.db.in_transaction)
            return replace(self.current, allow_registration=True)

        self.lookup.side_effect = decide
        self.poll()
        with self.check.admission() as read:
            journal.clearance = read
            token = journal.claim(*args)[1]
        self.check = ClaimRegistration(journal, self.spec, clock=lambda: self.now)

        def lose_reply(*a, **kw):
            reply = self.wait(*a, **kw)
            request = a[3]["research_check"]
            self.assertEqual(set(request), {"nonce", "build", "scope", "register"})
            self.assertEqual(reply["research_registered"], request["nonce"])
            self.assertNotIn("research_accepted", reply)
            for private in (token, self.spec.device, self.spec.revision, self.spec.source_digest):
                self.assertNotIn(private, str((request, reply)))
            raise TimeoutError

        self.post.side_effect = lose_reply
        with self.assertRaises(TimeoutError):
            self.poll()
        self.assertFalse(self.check.registered)
        self.assertEqual(journal.summary(7)["state"], "reserved")
        journal.db.close()
        journal = self.journal(local)
        self.post.side_effect = self.wait
        with patch.object(routes, "_research_decision", Reservations(self.path, self.lookup)):
            registration = ClaimRegistration(journal, self.spec, clock=lambda: self.now)
            self.check = registration
            self.poll()
            self.assertTrue(registration.registered)
            self.check = self.new_check(token)
            self.poll()
            with self.check.admission() as read:
                journal.clearance = read
                self.assertIsNotNone(journal.begin_launch(*args, token))
            self.poll()
            self.assertIsNone(self.grant(token))
            self.check = registration
            self.poll()
            self.assertNotIn("research_check", self.post.call_args.args[3])
            self.assertFalse(registration.registered)

    def registration(self, token):
        journal = Mock()
        journal.pending_reservation.return_value = STAGES[0], token, ""
        return ClaimRegistration(journal, self.spec, clock=lambda: self.now)

    def test_registration_needs_explicit_current_authority_and_exact_scope(self):
        token = "a" * 48
        request = self.registration(token).request()
        allowed = replace(self.current, allow_registration=True)
        self.lookup.return_value = allowed
        self.assertFalse(answer(1, "paired", self.pin, self.lookup, request))
        store = self.durable()

        def register(body=request):
            return answer(1, "paired", self.pin, store, body)

        for value in ("", None, [], token, "0" * 65):
            self.assertFalse(register(dict(request, register=value)))
        self.lookup.assert_not_called()
        for change in ({"approved": False}, {"revoked": True}, {"dependencies_met": False},
                       {"allow_registration": 1}, {"allow_registration": False}, {"stage": "train"},
                       {"directive": replace(self.spec, project=9)}, {"reservation_ref": "a" * 64}):
            self.lookup.return_value = replace(allowed, **change)
            self.assertFalse(register())
        self.lookup.return_value = allowed
        self.assertFalse(register(dict(request, register="f" * 64)))
        self.assertFalse(answer(2, "paired", self.pin, store, request))
        self.pin.side_effect = ["paired", None]
        self.assertFalse(register())
        self.pin.side_effect = None
        self.assertTrue(answer(1, "paired", self.pin, store, self.new_check().request()))
        self.assertEqual(register(), {"research_registered": request["nonce"]})
        self.assertFalse(register(self.registration("b" * 48).request()))
        self.assertFalse(answer(1, "paired", self.pin, store, self.new_check().request()))
        self.assertFalse(answer(1, "paired", self.pin, store, self.new_check("b" * 48).request()))
        for change in ({"allow_registration": False}, {"revoked": True}, {"dependencies_met": False}):
            self.lookup.return_value = replace(allowed, **change)
            self.assertFalse(answer(1, "paired", self.pin, store, self.new_check(token).request()))
        changed = replace(self.spec, reserve_ram=8)
        self.lookup.return_value = replace(allowed, directive=changed)
        self.assertFalse(answer(1, "paired", self.pin, store, ClearanceCheck(changed, "prepare", token).request()))
        self.lookup.return_value = allowed
        self.assertTrue(answer(1, "paired", self.pin, store, self.new_check(token).request()))
        self.assertFalse(register())

    def test_registration_ack_is_separate_fresh_and_bound_to_pending_claim(self):
        self.check = self.registration("a" * 48)
        self.post.side_effect = lambda *a, **kw: {
            "job": None, "research_accepted": a[3]["research_check"]["nonce"]}
        self.poll()
        self.assertFalse(self.check.registered)
        request = self.check.request()
        self.now += 15
        self.check.receive(request["nonce"])
        self.assertFalse(self.check.registered)
        request = self.check.request()
        self.check._journal.pending_reservation.return_value = None
        self.check.receive(request["nonce"])
        self.assertFalse(self.check.registered)
        self.check._journal.pending_reservation.side_effect = OSError
        self.post.side_effect = self.wait
        self.poll()
        self.assertNotIn("research_check", self.post.call_args.args[3])

    def test_competing_registrations_cannot_replace_a_claim_or_undo_revocation(self):
        first = self.durable()
        second = Reservations(self.path, self.lookup)
        self.lookup.return_value = replace(self.current, allow_registration=True)
        gate = Barrier(2, timeout=5)

        def register(store, token):
            request = self.registration(token).request()
            gate.wait()
            return bool(answer(1, "paired", self.pin, store, request))

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(register, store, token * 48) for store, token in ((first, "a"), (second, "b"))]
            self.assertEqual(sum(task.result() for task in attempts), 1)
        self.assertFalse(first.revoke(self.spec, "prepare"))
        for token in ("a" * 48, "b" * 48):
            self.assertFalse(answer(1, "paired", self.pin, second, self.registration(token).request()))
            self.assertFalse(answer(1, "paired", self.pin, second, self.new_check(token).request()))

    def shared(self, *, authorize=True):
        self.bucket = GenerationBucket(self.spec)
        self.current = replace(self.current, allow_registration=True)
        self.lookup.side_effect = lambda owner, device, build, stage: replace(self.current, stage=stage)
        store = SharedSequence(self.bucket, self.lookup)
        if authorize:
            store.record_approval(self.spec, 1)
            store.record_dependencies(self.spec, 2, met=True)
        self.enterContext(patch.object(routes, "_research_decision", store))
        return store

    def send(self, check):
        return routes.ask_companion_heartbeat({"research_check": check.request()}, "token")

    def start_stage(self, journal, stage):
        args = self.spec, self.spec.worker, self.spec.revision
        self.check = ClearanceCheck(self.spec, stage, clock=lambda: self.now)
        self.poll()
        with self.check.admission() as read:
            journal.clearance = read
            token = journal.claim(*args)[1]
        self.check = ClaimRegistration(journal, self.spec, clock=lambda: self.now)
        self.poll()
        self.assertTrue(self.check.registered)
        self.check = ClearanceCheck(self.spec, stage, token, clock=lambda: self.now)
        self.poll()
        with self.check.admission() as read:
            journal.clearance = read
            launch = journal.begin_launch(*args, token)
        self.assertIsNotNone(launch)
        self.assertNotIn("research_accepted", self.send(self.check))
        return launch.attempt

    def owner_fixture(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = Database(str(root / "studio.db"))
        self.db.init()
        self.addCleanup(self.db.conn.close)
        owner = self.db.create_user("owner@example.invalid", "Owner", "unused", role="admin")
        self.assertEqual(owner, 1)
        self.addCleanup(reset_current_user_id, set_current_user_id(owner))
        self.request = Request({"type": "http", "method": "POST"})
        self.request.state.current_user = dict(self.db.get_user_by_id(owner))
        self.admin = Mock()
        self.enterContext(patch.dict(studio_routes._state, require_admin=self.admin))
        project = self.db.add_project("Fixture")

        def report():
            return self.db.add_app_feedback_report("Fixture", "Studio", "", "", "", "", "test", project)

        self.dependency = report()
        self.spec = replace(self.spec, project=project, report=report())
        self.studio = StudioStore(self.db)
        self.studio.set_order(self.spec.report, after=[self.dependency])
        self.studio.set_status(self.dependency, "done")
        self.bucket = GenerationBucket(self.spec)
        self.authority = StudioAuthority(self.studio, self.bucket, self.spec)
        self.enterContext(patch.object(routes, "_research_decision", self.authority.sequence))
        self.question = self.authority.ask()

    def owner_client(self):
        self.owner_fixture()
        app = FastAPI()
        origin = "https://studio.invalid"

        @app.middleware("http")
        async def session(request, call_next):
            request.state.current_user = self.request.state.current_user
            return await call_next(request)

        install_simulation(app, self.authority, origin)
        self.url = f"/apps/issues/research/{self.question}/"
        self.headers = {"Origin": origin, "X-Research-Binding": self.authority.binding}
        return self.enterContext(TestClient(app, base_url=origin))

    def now_client(self):
        from core import now
        from core.chat import builds

        client = self.owner_client()
        client.app.add_api_route(studio_routes.NOW, studio_routes.studio_now)
        self.enterContext(patch.dict(studio_routes._state, db=self.db, store=self.studio))
        self.enterContext(patch.object(builds, "ready", return_value=["disabled"]))
        self.enterContext(patch.object(builds.build_caps, "policy", return_value=None))
        self.enterContext(patch.object(routes, "builds", return_value=Mock(
            always_on=Mock(return_value={"on": True}), stuck=Mock(return_value=[]))))
        self.enterContext(patch.multiple(studio_routes, _codex_slots=Mock(return_value=None),
                                        _machine_lanes=Mock(return_value=None), _lanes_status=Mock(return_value=[]),
                                        _incidents=Mock(return_value=[]), now_list=Mock(return_value=now.build_now(
                                            builds=[], for_you=[], questions=[], startables=[]))))
        return client

    def test_now_owner_controls_follow_verified_stage_state_without_granting_a_launch(self):
        client = self.now_client()
        page = client.get(studio_routes.NOW)
        self.assertEqual(page.headers["cache-control"], "private, no-store")
        for value in ("Research simulation #7", f'href="/projects/{self.spec.project}"',
                      f'href="/apps/issues/{self.spec.report}"', f'href="/apps/issues/{self.dependency}"',
                      "Prepare (CPU)", "Train (GPU)", "Evaluate (CPU)", APPROVE, DECLINE,
                      f'data-binding="{self.authority.binding}"', f'data-url="{self.url}"'):
            self.assertIn(value, page.text)
        self.assertEqual(self.bucket.generation, 1)
        self.assertTrue(self.studio.question(self.question)["open"])
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 200)
        token = "e" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        self.assertIn("Reserved.", client.get(studio_routes.NOW).text)
        self.assertIn("research_accepted", self.send(self.new_check(token)))
        self.assertTrue(client.post(self.url + "withdraw", headers=self.headers).json()["launch_pending_exit"])
        generation = self.bucket.generation
        page = client.get(studio_routes.NOW)
        self.assertIn("Permission withdrawn", page.text)
        self.assertIn("Process status unknown", page.text)
        for private in (token, reservation_ref(token), self.spec.revision, self.spec.source_digest, "data-decision="):
            self.assertNotIn(private, page.text)
        self.assertEqual(self.bucket.generation, generation)

    def test_now_rejects_changed_prerequisites_and_hides_inaccessible_links(self):
        client = self.now_client()
        self.studio.set_order(self.spec.report, after=[])
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 409)
        self.studio.set_order(self.spec.report, after=[self.dependency])
        self.studio.delete(self.dependency)
        page = client.get(studio_routes.NOW)
        self.assertNotIn(f'href="/apps/issues/{self.dependency}"', page.text)
        self.assertIn("required report is unavailable", page.text)
        self.assertNotIn('data-decision="approve"', page.text)
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 409)
        self.assertTrue(self.studio.question(self.question)["open"])
        self.studio.restore(self.dependency)
        self.studio.set_status(self.dependency, "open")
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 200)
        self.assertIn("Waiting for report prerequisites", client.get(studio_routes.NOW).text)
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_now_is_opt_in_and_requires_the_same_active_owner_and_project(self):
        client = self.now_client()
        user = self.request.state.current_user
        for change in (dict(id=2), dict(status="disabled"), dict(role="user")):
            self.request.state.current_user = dict(user, **change)
            self.assertNotIn(self.authority.binding, client.get(studio_routes.NOW).text)
        self.request.state.current_user = user
        del client.app.state.research_simulation
        self.assertNotIn("Research simulation", client.get(studio_routes.NOW).text)
        client.app.state.research_simulation = self.authority
        progress = self.authority.sequence.progress

        def reassign_during_read(spec):
            self.db.connect().execute("UPDATE projects SET user_id = NULL")
            self.db._commit()
            return progress(spec)

        with patch.object(self.authority.sequence, "progress", side_effect=reassign_during_read) as read:
            self.assertNotIn("Research simulation", client.get(studio_routes.NOW).text)
            read.assert_called_once()

    def test_now_lost_reply_and_missing_storage_do_not_promote_permission(self):
        client = self.now_client()
        self.bucket.lose_reply = True
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 503)
        self.assertIn("Retry confirmation", client.get(studio_routes.NOW).text)
        self.assertEqual(self.bucket.generation, 2)
        self.bucket.lose_reply = False
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 200)
        self.bucket.data = None
        page = client.get(studio_routes.NOW)
        self.assertIn("Status unknown", page.text)
        self.assertNotIn('data-decision="approve"', page.text)
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_now_stopped_stages_cannot_offer_a_restart(self):
        client = self.now_client()
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 200)
        record = json.loads(self.bucket.data)
        for state in ("checkpointed", "failed", "cancelled"):
            record["stages"] = [dict(reference="1" * 64, state="completed"),
                                dict(reference="2" * 64, state=state)]
            self.bucket.data = json.dumps(record).encode()
            page = client.get(studio_routes.NOW)
            self.assertIn("Stopped. No automatic restart.", page.text)
            self.assertIn(state, page.text)
            self.assertNotIn("data-decision=", page.text)
            self.assertNotIn("2" * 64, page.text)
            self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_research_actions_require_owner_origin_and_exact_job(self):
        client = self.owner_client()
        url = self.url + "approve"
        for origin in ("", "http://studio.invalid", "https://studio.invalid/path"):
            with self.assertRaises(ValueError):
                owner_router(self.authority, origin)
        self.assertEqual(client.get(url, headers=self.headers).status_code, 405)
        for headers in ({}, {"Origin": "https://studio.invalid"},
                        dict(self.headers, Origin="https://other.invalid"),
                        dict(self.headers, **{"X-Research-Binding": "0" * 64})):
            self.assertEqual(client.post(url, headers=headers).status_code, 403)
        for path in (self.url + "start", "/apps/issues/research/0/withdraw"):
            self.assertEqual(client.post(path, headers=self.headers).status_code, 404)
        self.request.state.current_user["id"] = 2
        for action in ("approve", "decline", "withdraw"):
            self.assertEqual(client.post(self.url + action, headers=self.headers).status_code, 403)
        self.assertTrue(self.studio.question(self.question)["open"])
        self.assertEqual(self.bucket.generation, 1)

    def test_owner_can_retry_lost_approval_and_withdrawal_without_reanswering(self):
        client = self.owner_client()
        with patch.object(self.studio, "answer", wraps=self.studio.answer) as save:
            for action, expected in (("approve", {"recorded": "approve"}),
                                     ("withdraw", {"withdrawn": True, "launch_pending_exit": False})):
                url = self.url + action
                self.bucket.lose_reply = True
                self.assertEqual(client.post(url, headers=self.headers).status_code, 503)
                self.bucket.lose_reply = False
                self.assertEqual(client.post(url, headers=self.headers).json(), expected)
                self.assertEqual("research_accepted" in self.send(self.new_check()), action == "approve")
            self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 409)
            save.assert_called_once_with(self.question, APPROVE, by="curtis")

    def test_owner_decline_retries_only_the_same_answer(self):
        client = self.owner_client()
        for _ in range(2):
            self.assertEqual(client.post(self.url + "decline", headers=self.headers).json(),
                             {"recorded": "decline"})
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 409)
        self.assertEqual(self.bucket.generation, 2)

    def test_only_direct_owner_answer_can_approve_the_bound_question(self):
        self.owner_fixture()
        self.assertNotIn("research_accepted", self.send(self.new_check()))
        user = self.request.state.current_user
        for change in (dict(id=True), dict(id=2), dict(status="disabled"), dict(role="user")):
            self.request.state.current_user = dict(user, **change)
            with self.assertRaises(PermissionError):
                self.authority.answer(self.request, self.question, APPROVE)
        self.request.state.current_user = user
        token = set_current_user_id(2)
        try:
            with self.assertRaises(PermissionError):
                self.authority.answer(self.request, self.question, APPROVE)
        finally:
            reset_current_user_id(token)
        self.admin.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.authority.answer(self.request, self.question, APPROVE)
        self.admin.side_effect = None
        for number, choice in ((self.question + 1, APPROVE), (self.question, APPROVE + " if idle")):
            with self.assertRaises(ValueError):
                self.authority.answer(self.request, number, choice)
        self.studio.answer(self.question, APPROVE, by="chatgpt")
        with self.assertRaises(ValueError):
            self.authority.answer(self.request, self.question, APPROVE)
        self.authority.sync()
        self.assertEqual(self.bucket.generation, 1)
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_direct_answer_alone_and_duplicate_questions_cannot_grant_permission(self):
        self.owner_fixture()
        self.studio.answer(self.question, APPROVE, by="curtis")
        with self.assertRaises(ValueError):
            self.authority.ask()
        self.assertEqual(len(self.studio.questions(self.spec.report)), 1)
        self.authority.sync()
        self.assertEqual(self.bucket.generation, 1)
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_other_approvals_and_deleted_dependencies_still_block_research(self):
        self.owner_fixture()
        self.studio.delete(self.dependency)
        self.assertNotIn("research_accepted", self.send(self.new_check()))
        with self.assertRaises(ValueError):
            self.authority.answer(self.request, self.question, APPROVE)
        self.studio.restore(self.dependency)
        self.authority.answer(self.request, self.question, APPROVE)
        self.assertIn("research_accepted", self.send(self.new_check()))
        with patch.object(self.authority, "_dependency", return_value=None):
            self.assertNotIn("research_accepted", self.send(self.new_check()))
        gate = self.studio.require_approvals(self.spec.report, ["looks"])[0]
        self.studio.answer(gate["question_id"], "No, keep the current appearance")
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_decline_cannot_be_overwritten_or_treated_as_a_build_start(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, DECLINE)
        with self.assertRaises(ValueError):
            self.authority.answer(self.request, self.question, APPROVE)
        self.assertEqual(self.authority.sequence.authority_snapshot(self.spec), (2, False, False, True))
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_owner_source_rechecks_scope_and_prerequisites_after_restart(self):
        self.owner_fixture()
        self.bucket.lose_reply = True
        with self.assertRaises(TimeoutError):
            self.authority.answer(self.request, self.question, APPROVE)
        self.bucket.lose_reply = False
        self.assertEqual(self.authority.sequence.authority_snapshot(self.spec), (2, True, False, False))
        restarted = StudioAuthority(StudioStore(self.db), self.bucket, self.spec)
        restarted.sync()
        self.assertIn("research_accepted", self.send(self.new_check()))
        for field in (dict(revision="b" * 40), dict(project=9), dict(device="other"), dict(vram=30)):
            changed = StudioAuthority(self.studio, self.bucket, replace(self.spec, **field))
            self.assertIsNone(changed.lookup(1, changed.spec.device, 7, "prepare"))
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        self.authority.set_prerequisite_status(self.dependency, "open")
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        restarted.sync()
        with patch.object(self.authority, "sync"):  # Stopped after save, before resynchronization.
            self.authority.set_prerequisite_status(self.dependency, "done")
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        with patch.object(restarted, "_report", return_value=dict(restarted._report(), after_json="[]")):
            restarted.sync()
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        restarted.sync()
        self.db.connect().execute("UPDATE projects SET user_id = NULL")
        self.db._commit()
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.assertEqual(json.loads(self.bucket.data)["stages"][0]["state"], "registered")

    def test_prerequisite_edit_fences_stale_launch_and_resync(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        original = self.studio._save_status

        def change(number, status, *args, **kwargs):
            other = StudioAuthority(StudioStore(self.db), self.bucket, self.spec)
            with self.assertRaises(ValueError):
                other.sync()
            with self.assertRaises(ValueError):
                other.set_prerequisite_status(number, "done")
            self.assertNotIn("research_accepted", self.send(self.new_check(token)))
            return original(number, status, *args, **kwargs)

        def reopen():
            self.bucket.before_write = None
            with patch.object(self.studio, "_save_status", change):
                self.authority.set_prerequisite_status(self.dependency, "open")

        self.bucket.before_write = reopen
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "open")
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.authority.set_prerequisite_status(self.dependency, "done")
        self.assertIn("research_accepted", self.send(self.new_check(token)))
        with self.assertRaises(ValueError):
            self.authority.set_prerequisite_status(self.dependency, "open")
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "done")

    def shared_jobs(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        objects = {self.bucket.name: self.bucket.get_blob}
        self.bucket.get_blob = lambda name, **kw: objects[name](name, **kw)
        jobs = []
        for build in (8, 9):
            report = self.db.add_app_feedback_report("Fixture", "Studio", "", "", "", "", "test",
                                                     self.spec.project)
            self.studio.set_order(report, after=[self.dependency])
            spec = replace(self.spec, build=build, report=report)
            obj = GenerationBucket(spec)
            objects[obj.name] = obj.get_blob
            jobs.append(StudioAuthority(self.studio, self.bucket, spec))
        jobs[0].answer(self.request, jobs[0].ask(), APPROVE)
        return jobs

    def test_shared_edit_requires_all_jobs_and_blocks_new_members(self):
        peer, late = self.shared_jobs()
        for peers in ((), (self.authority,), (late,)):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                self.authority.set_prerequisite_status(self.dependency, "open", peers=peers)
        original = self.studio._save_status

        def change(number, status, *args, **kwargs):
            with self.assertRaisesRegex(ValueError, "being edited"):
                late.ask()
            for job in (self.authority, peer):
                self.assertFalse(job.sequence.authority_snapshot(job.spec)[2])
                with self.assertRaises(ValueError):
                    job.sync()
            return original(number, status, *args, **kwargs)

        with patch.object(self.studio, "_save_status", change):
            peer.set_prerequisite_status(self.dependency, "open", peers=[self.authority])
        for job in (self.authority, peer):
            self.assertFalse(job.sequence.authority_snapshot(job.spec)[2])
        self.authority.set_prerequisite_status(self.dependency, "done", peers=[peer])
        for job in (self.authority, peer):
            self.assertTrue(job.sequence.authority_snapshot(job.spec)[2])
        self.assertTrue(late.ask())

    def test_ordinary_status_edit_fences_shared_jobs_and_preserves_history(self):
        peer, _ = self.shared_jobs()
        self.authority.bind_status_writer()
        with self.assertRaisesRegex(Invalid, "could not confirm"):
            self.studio.set_status(self.dependency, "open")
        self.authority.bind_status_writer(peer)
        args = (peer.spec.owner, peer.spec.device, peer.spec.build)
        self.assertTrue(peer.sequence.admit(*args, lambda _: True, register="b" * 64))

        def reopen(_):
            saved = self.studio.set_status(self.dependency, "open", "Check again", internal_transition=True)
            self.assertFalse(saved["status_unchanged"])
            return True

        with self.assertRaises(FileExistsError):
            peer.sequence.admit(*args, reopen)
        for job in (self.authority, peer):
            self.assertFalse(job.sequence.authority_snapshot(job.spec)[2])
        history = self.db.connect().execute(
            "SELECT audit_action_history_json FROM app_feedback_reports WHERE id = ?", (self.dependency,)
        ).fetchone()[0]
        self.assertEqual([a["summary"] for a in json.loads(history)].count("Check again"), 1)
        self.studio.set_status(self.dependency, "watching")
        self.assertTrue(peer.sequence.admit(*args, lambda _: True))
        with self.assertRaises(ValueError):
            self.studio.set_status(self.dependency, "open")
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "watching")

    def test_other_connections_cannot_bypass_protected_prerequisites(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        other = Database(self.db.db_path)
        conn = other.connect()
        self.addCleanup(conn.close)
        studio = StudioStore(other)
        target = other.add_app_feedback_report("Fixture", "Studio", "", "", "", "", "test", self.spec.project)
        self.authority.set_prerequisite_status(self.dependency, "open")
        for change in (
            lambda: studio.set_status(self.dependency, "done", internal_transition=True),
            lambda: other.update_app_feedback_report_status(self.dependency, "done"),
            lambda: other.delete_app_feedback_report(self.dependency),
            lambda: studio.delete(self.dependency),
            lambda: studio.merge_duplicate(self.dependency, target, "Change dependency"),
            lambda: studio.set_order(self.spec.report, after=[]),
            lambda: conn.execute("UPDATE studio_report_order SET after_json = '[]' WHERE report_id = ?",
                                 (self.spec.report,)),
            lambda: conn.execute("DELETE FROM studio_report_order WHERE report_id = ?", (self.spec.report,)),
            lambda: conn.execute("UPDATE app_feedback_reports SET user_id = NULL WHERE id = ?", (self.dependency,)),
            lambda: conn.execute("INSERT OR REPLACE INTO app_feedback_reports (id, title, raw_feedback) "
                                 "VALUES (?, 'Replacement', '')", (self.dependency,)),
            lambda: conn.execute("DELETE FROM app_feedback_reports WHERE id = ?", (self.dependency,)),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(sqlite3.IntegrityError, "Protected"):
                with conn:
                    change()
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "open")
        self.assertEqual(json.loads(self.authority._report()["after_json"]), [self.dependency])
        self.assertFalse(studio.deleted_info(self.dependency))
        studio.set_status(target, "done")
        studio.delete(target)
        self.assertTrue(studio.deleted_info(target))
        studio.set_order(self.spec.report, priority="high")

    def test_reservation_and_lost_save_do_not_allow_an_ordinary_write(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        self.authority.bind_status_writer()
        other = StudioStore(self.db)
        original = self.studio._save_status

        def deny_bypass():
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Protected"):
                with self.db.connect():
                    other.set_status(self.dependency, "watching")

        def lose_reply(*args, **kwargs):
            if "research_token" not in kwargs:
                return original(*args, **kwargs)
            deny_bypass()
            original(*args, **kwargs)
            deny_bypass()
            raise TimeoutError

        self.bucket.before_write = deny_bypass
        with patch.object(self.studio, "_save_status", lose_reply), self.assertRaisesRegex(Invalid, "could not confirm"):
            self.studio.set_status(self.dependency, "open")
        self.bucket.before_write = None
        deny_bypass()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "Stale"):
            with self.db.connect():
                other._save_status(self.dependency, "done", "", False, research_token="wrong")
        self.assertFalse(self.db.connect().execute("SELECT 1 FROM studio_research_writes").fetchone())
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "open")
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_approval_between_ordinary_lookup_and_update_blocks_the_stale_writer(self):
        self.owner_fixture()
        self.authority.bind_status_writer()
        route = self.studio.research_status_writer

        def approve_during_write(number, *args):
            result = route(number, *args)
            if number == self.dependency:
                self.assertIsNone(result)
                self.authority.answer(self.request, self.question, APPROVE)
            return result

        with patch.object(self.studio, "research_status_writer", approve_during_write):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Protected"):
                with self.db.connect():
                    self.studio.set_status(self.dependency, "open")
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "done")
        self.assertIn("research_accepted", self.send(self.new_check()))

    def test_shared_edit_conflict_before_save_releases_first_job(self):
        peer, _ = self.shared_jobs()
        with peer.sequence.dependency_edit(peer.spec):
            with self.assertRaises(ValueError):
                self.authority.set_prerequisite_status(self.dependency, "open", peers=[peer])
            self.assertEqual(self.authority._dependency(self.dependency)["status"], "done")
            self.authority.sync()
            self.assertTrue(self.authority.sequence.authority_snapshot(self.spec)[2])

    def test_shared_edit_races_peer_launch_in_both_orders(self):
        peer, _ = self.shared_jobs()
        args = (peer.spec.owner, peer.spec.device, peer.spec.build)
        self.assertTrue(peer.sequence.admit(*args, lambda _: True, register="a" * 64))

        def reopen(_):
            self.authority.set_prerequisite_status(self.dependency, "open", peers=[peer])
            return True

        with self.assertRaises(FileExistsError):
            peer.sequence.admit(*args, reopen)
        self.assertFalse(peer.sequence.admit(*args, lambda _: True))
        self.authority.set_prerequisite_status(self.dependency, "done", peers=[peer])
        self.assertTrue(peer.sequence.admit(*args, lambda _: True))
        with self.assertRaises(ValueError):
            self.authority.set_prerequisite_status(self.dependency, "open", peers=[peer])
        self.assertEqual(self.authority._dependency(self.dependency)["status"], "done")

    def test_shared_edit_lost_reply_holds_every_job_and_membership(self):
        peer, late = self.shared_jobs()
        original = self.studio._save_status

        def lose_reply(number, status, *args, **kwargs):
            original(number, status, *args, **kwargs)
            raise TimeoutError

        with patch.object(self.studio, "_save_status", lose_reply), self.assertRaises(TimeoutError):
            self.authority.set_prerequisite_status(self.dependency, "done", peers=[peer])
        for job in (self.authority, peer):
            restarted = StudioAuthority(StudioStore(self.db), self.bucket, job.spec)
            with self.assertRaises(ValueError):
                restarted.sync()
            self.assertFalse(restarted.sequence.authority_snapshot(job.spec)[2])
        with self.assertRaisesRegex(ValueError, "being edited"):
            late.ask()
        self.assertFalse(peer.revoke(self.request))

    def test_deferred_prerequisite_change_cannot_reopen_admission(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        with patch.object(self.studio, "_save_status", return_value={"status_unchanged": True}):
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                self.authority.set_prerequisite_status(self.dependency, "open")
        self.assertNotIn("research_accepted", self.send(self.new_check()))

    def test_uncertain_prerequisite_edit_stays_blocked_after_restart(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        with self.assertRaises(ValueError):
            self.authority.set_prerequisite_status(self.spec.report, "done")
        with patch.object(self.studio, "_save_status", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.authority.set_prerequisite_status(self.dependency, "open")
        other = StudioAuthority(StudioStore(self.db), self.bucket, self.spec)
        with self.assertRaises(ValueError):
            other.sync()
        self.assertNotIn("research_accepted", self.send(self.new_check()))
        self.assertFalse(other.revoke(self.request))
        self.assertTrue(json.loads(self.bucket.data)["revoked"])

    def test_owner_withdrawal_fences_stale_commit_and_lost_ack(self):
        self.owner_fixture()
        self.authority.answer(self.request, self.question, APPROVE)
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))

        def withdraw():
            self.bucket.before_write = None
            self.bucket.lose_reply = True
            with self.assertRaises(TimeoutError):
                self.authority.revoke(self.request)
            self.bucket.lose_reply = False

        self.bucket.before_write = withdraw
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.assertIsNone(self.bucket.before_write)
        self.assertFalse(self.authority.revoke(self.request))
        self.authority.sync()
        self.assertTrue(json.loads(self.bucket.data)["revoked"])
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))

    def test_paired_sequence_across_restarts_and_lost_exit_acknowledgements(self):
        client = self.now_client()
        self.assertEqual(client.post(self.url + "approve", headers=self.headers).status_code, 200)
        local = Path(self.enterContext(tempfile.TemporaryDirectory())) / "local.db"
        outputs = {}

        def reopen():
            journal = self.journal(local)
            journal.inspect_checkout = lambda _, name: Checkout(self.spec.revision, True, name, b"fixture", b"fixture")
            journal.measure = lambda challenge, _: Sample(self.now, 50, 100, 100, LocalGPU(challenge, 0, 0, 0, False))
            journal.inspect_artifact = lambda _, attempt, kind: outputs.get(attempt)
            return journal

        journal = reopen()
        for stage, _, _, kind in STAGES:
            attempt = self.start_stage(journal, stage)
            self.check = StageReceipt(journal, self.spec, stage)
            self.assertFalse(self.check.request())
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", False)
            self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "running"))
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", True)
            self.assertFalse(journal.observe(7, "worker", attempt, "12:34", "completed", output=kind))
            self.assertFalse(self.check.request())
            outputs[attempt] = Artifact(7, attempt, "12:34", kind, "completed", b"local only")
            self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "completed", output=kind))
            message = self.check.request()
            self.assertEqual(set(message), {"build", "stage", "scope", "outcome", "nonce"})
            for change in (dict(outcome="failed"), dict(scope="0" * 64), dict(stage="invalid"),
                           dict(outcome=[]), dict(outcome="running"), dict(process="12:34")):
                self.assertFalse(answer(1, "paired", self.pin, routes._research_decision, dict(message, **change)))
            self.pin.side_effect = ["paired", None]
            self.assertNotIn("research_recorded", self.send(self.check))
            self.pin.side_effect = None
            with self.assertRaises(ValueError):
                self.studio.set_status(self.dependency, "open")
            with patch.object(self.authority, "_dependency", return_value={"status": "open"}):
                self.assertNotIn("research_recorded", self.send(self.check))
            self.bucket.lose_reply = True
            self.poll()
            self.assertFalse(self.check.acknowledged)
            self.bucket.lose_reply = False
            generation = self.bucket.generation
            journal.db.close()
            journal = reopen()
            self.check = StageReceipt(journal, self.spec, stage)
            restarted = StudioAuthority(StudioStore(self.db), self.bucket, self.spec)
            with patch.object(routes, "_research_decision", restarted.sequence):
                self.poll()
                self.assertTrue(self.check.acknowledged)
            self.assertEqual(self.bucket.generation, generation)
            for private in (attempt, "12:34", self.spec.device, self.spec.revision, "local only"):
                self.assertNotIn(private, str((message, self.bucket.data)))
        self.assertEqual(self.bucket.generation, 12)
        self.assertEqual([s["state"] for s in json.loads(self.bucket.data)["stages"]], ["completed"] * 3)
        self.assertEqual(journal.summary(7)["state"], "completed")
        page = client.get(studio_routes.NOW)
        self.assertIn("Simulation complete.", page.text)
        self.assertNotIn("data-decision=", page.text)
        self.assertNotIn("local only", page.text)
        self.assertEqual(self.bucket.generation, 12)
        for stage, *_ in STAGES:
            self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, stage)))

    def test_independent_approval_and_dependencies_are_both_required(self):
        store = self.shared(authorize=False)
        self.assertEqual(store.authority_snapshot(self.spec), (1, False, False, False))
        token = "a" * 48
        self.assertNotIn("research_registered", self.send(self.registration(token)))
        with self.assertRaises(ValueError):
            store.record_dependencies(self.spec, 1, met=True)
        for change in (dict(device="other"), dict(project=91), dict(reserve_ram=99)):
            with self.assertRaises(ValueError):
                store.record_approval(replace(self.spec, **change), 1)
        self.bucket.lose_reply = True
        with self.assertRaises(TimeoutError):
            store.record_approval(self.spec, 1)
        self.bucket.lose_reply = False
        store = SharedSequence(self.bucket, self.lookup)
        self.assertEqual(store.authority_snapshot(self.spec), (2, True, False, False))
        self.assertNotIn("research_accepted", self.send(self.new_check()))
        with self.assertRaises(ValueError):
            store.record_approval(self.spec, 2)
        with self.assertRaises(ValueError):
            store.record_dependencies(self.spec, 2, met=1)
        store.record_dependencies(self.spec, 2, met=True)
        self.current = replace(self.current, dependencies_met=False)
        self.assertNotIn("research_registered", self.send(self.registration(token)))
        store.revoke(self.spec)
        with self.assertRaises(ValueError):
            store.record_dependencies(self.spec, 4, met=True)

    def test_dependency_loss_fences_launch_and_stale_restoration(self):
        store = self.shared()
        other = SharedSequence(self.bucket, self.lookup)
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        generation = store.authority_snapshot(self.spec)[0]

        def block():
            self.bucket.before_write = None
            self.assertFalse(other.record_dependencies(self.spec, generation, met=False))

        self.bucket.before_write = block
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        with self.assertRaises(ValueError):
            store.record_dependencies(self.spec, generation, met=True)
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        store.record_dependencies(self.spec, generation + 1, met=True)
        self.assertIn("research_accepted", self.send(self.new_check(token)))
        self.assertTrue(other.record_dependencies(self.spec, generation + 3, met=False))
        store.record_dependencies(self.spec, generation + 4, met=True)
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))

    def test_two_instances_commit_once_and_revocation_wins_over_stale_writer(self):
        first = self.shared()
        second = SharedSequence(self.bucket, self.lookup)
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        self.assertNotIn("research_registered", self.send(self.registration("b" * 48)))
        self.bucket.before_write = Barrier(2, timeout=5).wait

        def launch(store):
            try:
                return bool(answer(1, "paired", self.pin, store, self.new_check(token).request()))
            except FileExistsError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(launch, (first, second))), 1)
        self.bucket.before_write = None
        self.assertTrue(second.revoke(self.spec))
        self.assertFalse(launch(first))

        first = self.shared()
        second = SharedSequence(self.bucket, self.lookup)
        self.assertIn("research_registered", self.send(self.registration(token)))

        def revoke_before_commit():
            self.bucket.before_write = None
            self.assertFalse(second.revoke(self.spec))

        self.bucket.before_write = revoke_before_commit
        self.assertFalse(launch(first))
        self.assertFalse(launch(second))
        self.assertTrue(json.loads(self.bucket.data)["revoked"])

    def test_receipt_cannot_override_a_changed_approval_or_revoked_sequence(self):
        store = self.shared()
        journal = self.journal()
        attempt = self.start_stage(journal, "prepare")
        journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", True)
        self.assertTrue(journal.reconcile(self.spec, "worker", self.spec.revision).exited)
        journal.inspect_artifact = lambda *_: Artifact(7, attempt, "12:34", "dataset", "completed", b"data")
        self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "completed", output="dataset"))
        self.check = StageReceipt(journal, self.spec, "prepare", clock=lambda: self.now)
        message = self.check.request()
        self.now += 15
        self.check.receive(message["nonce"])
        self.assertFalse(self.check.acknowledged)
        self.post.side_effect = lambda *a, **kw: {
            "job": None, "research_accepted": a[3]["research_check"]["nonce"]}
        self.poll()
        self.assertFalse(self.check.acknowledged)
        self.assertFalse(answer(1, "other", lambda: "other", store, message))
        self.assertFalse(answer(1, "paired", self.pin, self.lookup, message))
        original = self.current
        for changes in (dict(approved=False), dict(revoked=True), dict(allow_registration=False),
                        dict(directive=replace(self.spec, report=42))):
            self.current = replace(original, **changes)
            self.assertNotIn("research_recorded", self.send(self.check))
        self.current = original
        self.assertTrue(store.revoke(self.spec))
        self.assertNotIn("research_recorded", self.send(self.check))
        self.current = replace(original, revoked=True, allow_revoked_exit=True)
        self.assertNotIn("research_recorded", self.send(self.check))
        self.assertEqual(json.loads(self.bucket.data)["stages"][0]["state"], "committed")
        self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, "train")))

    def test_missing_corrupt_stale_or_ambiguous_storage_never_reopens_a_launch(self):
        self.shared()
        original = self.bucket.data
        for invalid in (None, b"{", b"{}", b"a" * 2049, b"null",
                        original.replace(b'"approved": true', b'"approved": false, "approved": true'),
                        original.replace(b'"dependencies_met": true', b'"dependencies_met": 1'),
                        json.dumps(dict(initial_record(self.spec), revoked=0)).encode(),
                        json.dumps(initial_record(replace(self.spec, reserve_ram=10))).encode()):
            self.bucket.data = invalid
            self.poll()
            self.assertIsNone(self.grant())
            self.assertEqual(self.bucket.generation, 3)
        self.bucket.data = original
        self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, "train")))
        token = "a" * 48
        self.assertIn("research_registered", self.send(self.registration(token)))
        self.bucket.lose_reply = True
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.bucket.lose_reply = False
        self.assertEqual(json.loads(self.bucket.data)["stages"][0]["state"], "committed")
        self.assertNotIn("research_accepted", self.send(self.new_check(token)))
        self.assertNotIn("research_registered", self.send(self.registration(token)))
        self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, "train")))

    def test_revoked_exit_requires_both_sources_and_survives_lost_reply(self):
        for outcome in ("cancelled", "failed"):
            self.current = Decision(self.spec, "prepare", "", True, False, True)
            store = self.shared()
            journal = self.journal()
            attempt = self.start_stage(journal, "prepare")
            if outcome == "cancelled":
                self.assertTrue(journal.request_cancel(self.spec, "worker", self.spec.revision, attempt))
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", False)
            self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "running"))
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", True)
            if outcome == "cancelled":
                journal.inspect_artifact = lambda *_: Artifact(7, attempt, "12:34", "dataset", "completed", b"data")
                self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "completed", output="dataset"))
            else:
                self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "failed"))
            self.check = StageReceipt(journal, self.spec, "prepare")
            message = self.check.request()
            self.assertEqual(message["outcome"], outcome)
            previous = self.current
            stopped = Decision(self.spec, "prepare", "", False, True, False, allow_revoked_exit=True)
            self.current = stopped
            self.assertFalse(answer(1, "paired", self.pin, store, message))
            self.assertTrue(store.revoke(self.spec))
            for denied in (previous, replace(stopped, allow_revoked_exit=False),
                           replace(stopped, directive=replace(self.spec, report=99))):
                self.current = denied
                self.assertFalse(answer(1, "paired", self.pin, store, message))
            self.current = stopped
            self.assertFalse(answer(1, "paired", Mock(side_effect=["paired", None]), store, message))
            self.assertFalse(answer(1, "paired", self.pin, store, dict(message, scope="0" * 64)))
            self.assertTrue(store.revoke(self.spec))
            self.bucket.lose_reply = True
            self.poll()
            self.assertFalse(self.check.acknowledged)
            self.bucket.lose_reply = False
            generation = self.bucket.generation
            restarted = SharedSequence(self.bucket, self.lookup)
            with patch.object(routes, "_research_decision", restarted):
                self.poll()
                self.assertTrue(self.check.acknowledged)
                self.assertFalse(restarted.revoke(self.spec))
                self.current = previous
                for stage, *_ in STAGES:
                    self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, stage)))
            self.assertEqual(self.bucket.generation, generation)
            record = json.loads(self.bucket.data)
            self.assertTrue(record["revoked"])
            self.assertEqual(record["stages"][0]["state"], outcome)

    def test_stop_or_failure_records_exit_without_authorizing_next_stage(self):
        for outcome in ("failed", "cancelled"):
            self.shared()
            journal = self.journal()
            attempt = self.start_stage(journal, "prepare")
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", False)
            self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "running"))
            journal.inspect_process = lambda _: ProcessEvidence(attempt, "12:34", True)
            if outcome == "cancelled":
                self.assertTrue(journal.request_cancel(self.spec, "worker", self.spec.revision, attempt))
                journal.inspect_artifact = lambda *_: Artifact(7, attempt, "12:34", "dataset", "completed", b"data")
                self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "completed", output="dataset"))
            else:
                self.assertTrue(journal.observe(7, "worker", attempt, "12:34", "failed"))
            self.check = StageReceipt(journal, self.spec, "prepare")
            self.poll()
            self.assertTrue(self.check.acknowledged)
            self.assertEqual(json.loads(self.bucket.data)["stages"][0]["state"], outcome)
            for stage, *_ in STAGES:
                self.assertNotIn("research_accepted", self.send(ClearanceCheck(self.spec, stage)))
