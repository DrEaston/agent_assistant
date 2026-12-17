"""Merge rules that match the risk of the change (Studio #224 phase 2): the risk script, independent review records,
the review tools and the merge check. Made-up data only."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.chat import routes
from core.connector.tools import ToolError, connector_app
from core.coordination import connector as coord
from core.coordination import pr_review_connector
from core.coordination.pr_reviews import OVERDUE, PRReviews
from core.coordination.store import Invalid, Refused
from core.notify import routes as notify_routes
from apps.issues import merges
from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
SHA2 = "b" * 40
SHA3 = "c" * 40
FINGERPRINT = "d" * 64


class _Notifications:
    def __init__(self):
        self.items = []

    def post(self, user_id, app, key, title, **fields):
        self.items.append(dict(user_id=user_id, app=app, key=key, title=title, **fields))
        return len(self.items)


class _Response:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class Studio224ReadyNoticeTests(unittest.TestCase):
    def _request(self, risk):
        return lambda method, path, **kwargs: _Response({
            "number": 700, "state": "open", "labels": [{"name": risk}] if risk else []})

    def test_studio_224_high_risk_never_tells_curtis_it_is_ready_to_merge(self):
        notify = _Notifications()
        self.assertFalse(merges.post_ready(notify, 1, 700, "Safety change",
                                           request=self._request("risk-high")))
        self.assertEqual(notify.items, [])

    def test_studio_224_missing_risk_label_fails_closed(self):
        notify = _Notifications()
        self.assertFalse(merges.post_ready(notify, 1, 700, "Unclassified change",
                                           request=self._request("")))
        self.assertEqual(notify.items, [])

    def test_studio_224_low_and_normal_risk_can_still_notify(self):
        for risk in ("risk-low", "risk-normal"):
            notify = _Notifications()
            self.assertTrue(merges.post_ready(notify, 1, 700, "Ordinary change", request=self._request(risk)))
            self.assertEqual(notify.items[0]["key"], "merge:700")

    def test_studio_224_external_repo_keeps_manual_merge_notice(self):
        notify = _Notifications()
        self.assertTrue(merges.post_ready(notify, 1, 7, "Other project", repo="Owner/project",
                                          request=lambda *a, **k: self.fail("external PR should not be fetched")))


def _risk_module():
    spec = importlib.util.spec_from_file_location("merge_risk", ROOT / ".github" / "scripts" / "merge_risk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Studio224RiskTests(unittest.TestCase):
    def setUp(self):
        self.risk = _risk_module()

    def test_studio_224_docs_and_tests_only_are_low(self):
        level, _ = self.risk.classify(["docs/plan.md", "tests/test_x.py", "README.md"])
        self.assertEqual(level, "low")
        level, _ = self.risk.classify(["tests/test_usage.py"], {"tests/test_usage.py": ["CREATE TABLE t (a)"]})
        self.assertEqual(level, "low")

    def test_studio_224_ordinary_app_code_is_normal(self):
        self.assertEqual(self.risk.classify(["apps/kitchen/routes.py", "docs/a.md"])[0], "normal")

    def test_studio_224_build_data_and_money_changes_are_high(self):
        for path in ("core/chat/builds.py", "database.py", "apps/kitchen/store.py", "apps/pipeline.py",
                     ".github/scripts/merge_gate.py", ".github/workflows/ci.yml", "core/usage/gate.py",
                     "apps/kitchen/instacart.py", "core/billing.py", "scripts/codex_build_worker.py",
                     "core/coordination/pr_reviews.py", "core/connector/authorization.py", "api.py"):
            level, reasons = self.risk.classify([path])
            self.assertEqual(level, "high", path)
            self.assertTrue(reasons[0].startswith(path))
        level, reasons = self.risk.classify(["apps/kitchen/routes.py"],
                                            {"apps/kitchen/routes.py": ["conn.execute('ALTER TABLE x ADD y')"]})
        self.assertEqual(level, "high")
        self.assertIn("database schema change", reasons[0])
        self.assertEqual(self.risk.classify(["apps/kitchen/border.py"])[0], "normal")

    def test_studio_224_every_independent_review_gate_file_is_high_risk(self):
        for path in ("core/coordination/pr_reviews.py", "core/coordination/pr_review_connector.py"):
            level, reasons = self.risk.classify([path])
            self.assertEqual(level, "high", path)
            self.assertIn("independent review gate", reasons[0])

    def test_studio_224_unreadable_diff_counts_as_high(self):
        self.assertEqual(self.risk.classify([])[0], "high")

    def test_studio_224_parses_a_unified_diff(self):
        diff = ("diff --git a/core/x.py b/core/x.py\n--- a/core/x.py\n+++ b/core/x.py\n@@ -1 +1,2 @@\n a\n"
                "+CREATE TABLE IF NOT EXISTS t (id INTEGER)\n"
                "diff --git a/docs/y.md b/docs/y.md\n--- a/docs/y.md\n+++ b/docs/y.md\n+hello\n")
        paths, added = self.risk.parse_diff(diff)
        self.assertEqual(paths, ["core/x.py", "docs/y.md"])
        self.assertEqual(self.risk.classify(paths, added)[0], "high")


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "reviews.db"))
        self.db.init()
        conn = self.db.connect()
        conn.execute("INSERT INTO users (email, display_name, password_hash, role) "
                     "VALUES ('admin@example.test', 'Admin', 'test', 'admin')")
        conn.execute("INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.report = conn.execute("SELECT max(id) FROM app_feedback_reports").fetchone()[0]
        conn.execute("CREATE TABLE IF NOT EXISTS dieter_chat_builds (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "pull_request INTEGER, builder_lane TEXT DEFAULT '', report_id INTEGER)")
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) VALUES (700, 'codex', ?)",
                     (self.report,))
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) "
                     "VALUES (701, 'claude_duet', ?)", (self.report,))
        self.db._commit()
        self.token = set_current_user_id(1)
        self.now = [10000.0]
        self.reviews = PRReviews(self.db, clock=lambda: self.now[0])

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def history(self):
        row = self.db.connect().execute("SELECT audit_action_history_json FROM app_feedback_reports WHERE id=?",
                                        (self.report,)).fetchone()
        return json.loads(row[0] or "[]")


class Studio224ReviewTests(_Setup):
    def test_studio_224_low_and_normal_merge_on_green(self):
        self.assertTrue(self.reviews.check(700, SHA, "low", ["docs"])["ok"])
        self.assertTrue(self.reviews.check(702, SHA, "normal")["ok"])

    def test_studio_224_high_waits_for_review_from_another_provider(self):
        result = self.reviews.check(700, SHA, "high", ["core/chat/builds.py"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["builder_lane"], "codex")
        self.assertEqual(result["report_id"], self.report)
        with self.assertRaises(Refused):
            self.reviews.submit(700, SHA, "chatgpt", "pass", ["read the diff"], "Looks fine.")
        self.reviews.submit(700, SHA, "duet", "pass", ["read the diff", "ran the tests"], "Logic matches the plan.")
        self.assertTrue(self.reviews.check(700, SHA, "high")["ok"])

    def test_studio_224_review_counts_only_for_its_commit(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.submit(700, SHA, "claude", "pass", ["diff"], "Fine.")
        self.assertFalse(self.reviews.check(700, SHA2, "high")["ok"])

    def test_studio_224_review_carries_across_unchanged_merge_of_main(self):
        self.reviews.check(700, SHA, "high", diff_fingerprint=FINGERPRINT)
        self.reviews.submit(700, SHA, "claude", "pass", ["diff"], "Fine.")
        result = self.reviews.check(700, SHA2, "high", diff_fingerprint=FINGERPRINT,
                                    parents=[SHA, SHA3])
        self.assertTrue(result["ok"])
        self.assertEqual(result["inherited_from"], SHA)

    def test_studio_224_failed_parent_review_blocks_inherited_pass(self):
        self.reviews.check(700, SHA, "high", diff_fingerprint=FINGERPRINT)
        self.reviews.submit(700, SHA, "claude", "pass", ["diff"], "Fine.")
        self.reviews.submit(700, SHA, "duet", "fail", ["diff"], "Unsafe edge case.")

        result = self.reviews.check(700, SHA2, "high", diff_fingerprint=FINGERPRINT,
                                    parents=[SHA, SHA3])

        self.assertFalse(result["ok"])
        self.assertIn("waiting for an independent review", result["reason"])

    def test_studio_224_changed_diff_or_non_merge_needs_a_fresh_review(self):
        self.reviews.check(700, SHA, "high", diff_fingerprint=FINGERPRINT)
        self.reviews.submit(700, SHA, "claude", "pass", ["diff"], "Fine.")
        changed = self.reviews.check(700, SHA2, "high", diff_fingerprint="e" * 64,
                                     parents=[SHA, SHA3])
        direct_push = self.reviews.check(700, SHA3, "high", diff_fingerprint=FINGERPRINT, parents=[SHA])
        self.assertFalse(changed["ok"])
        self.assertFalse(direct_push["ok"])

    def test_studio_224_failing_review_holds_and_writes_why(self):
        self.reviews.check(701, SHA, "high")
        with self.assertRaises(Refused):
            self.reviews.submit(701, SHA, "claude", "pass", ["diff"], "Same provider.")
        self.reviews.submit(701, SHA, "codex", "fail", ["diff"], "The usage gate skips the reset check.",
                            reviewer_id="codex-1")
        result = self.reviews.check(701, SHA, "high")
        self.assertFalse(result["ok"])
        self.assertIn("failed", result["reason"])
        self.assertTrue(any("Held: review by codex" in item["summary"] for item in self.history()))
        held = self.db.connect().execute(
            "SELECT recipient_role, title FROM coord_messages WHERE title LIKE 'Review held%'").fetchall()
        self.assertEqual([(row[0], row[1]) for row in held], [("duet", "Review held pull request #701")])

    def test_studio_224_review_needs_verdict_checks_and_notes(self):
        with self.assertRaises(Invalid):
            self.reviews.submit(700, SHA, "claude", "maybe", ["diff"], "x")
        with self.assertRaises(Invalid):
            self.reviews.submit(700, SHA, "claude", "pass", [], "x")
        with self.assertRaises(Invalid):
            self.reviews.submit(700, SHA, "claude", "pass", ["diff"], "")
        with self.assertRaises(Invalid):
            self.reviews.submit(700, "not-a-sha", "claude", "pass", ["diff"], "x")

    def test_studio_224_unknown_builder_cannot_receive_an_independent_review(self):
        self.reviews.check(702, SHA, "high")
        with self.assertRaises(Refused):
            self.reviews.submit(702, SHA, "duet", "pass", ["diff"], "Fine.")
        queued = next(item for item in self.reviews.queue() if item["pr"] == 702)
        self.assertEqual(queued["may_review"], [])

    def test_studio_224_authenticated_out_of_band_builder_can_receive_review(self):
        self.reviews.check(702, SHA, "high")
        saved = self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.assertEqual(saved["builder_lane"], "claude")
        queued = next(item for item in self.reviews.queue() if item["pr"] == 702)
        self.assertIn("chatgpt", queued["may_review"])
        self.assertNotIn("duet", queued["may_review"])
        self.reviews.submit(702, SHA, "chatgpt", "pass", ["diff"], "Fine.")
        self.assertTrue(self.reviews.check(702, SHA, "high")["ok"])

    def test_studio_224_authenticated_agent_cannot_claim_an_unproved_builder(self):
        self.reviews.check(702, SHA, "high")
        for evidence in ("", "openai"):
            with self.assertRaises(Refused):
                self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, evidence)
        self.assertEqual(self.reviews.builder(702, SHA), ("", None))

    def test_studio_224_registered_builder_provider_cannot_be_rewritten(self):
        self.reviews.check(702, SHA, "high")
        self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.reviews.check(702, SHA2, "high")
        with self.assertRaises(Refused):
            self.reviews.register_builder(702, SHA2, "codex", "codex-worker", self.report, "openai")

    def test_studio_224_builder_registration_needs_authenticated_exact_head(self):
        with self.assertRaises(Refused):
            self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.reviews.check(702, SHA, "high")
        self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.reviews.check(702, SHA2, "high")
        self.assertEqual(self.reviews.builder(702, SHA2), ("", None))

    def test_studio_224_registration_cannot_override_chat_build_provenance(self):
        self.reviews.check(700, SHA, "high")
        with self.assertRaises(Refused):
            self.reviews.register_builder(700, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.assertEqual(self.reviews.builder(700, SHA), ("codex", self.report))

    def test_studio_224_builder_registration_uses_authenticated_connector_role(self):
        pr_review_connector._state["reviews"] = self.reviews
        old_coord = dict(coord._state)
        coord._state["db"] = self.db
        app = connector_app.set("Claude")
        try:
            self.reviews.check(702, SHA, "high")
            with mock.patch.object(pr_review_connector, "_head_provider", return_value="anthropic"):
                out = pr_review_connector.register({"role": "claude", "pr": 702, "head_sha": SHA,
                                                    "worker_id": "scheduled-claude", "report_id": self.report})
            self.assertEqual(out["builder"]["builder_lane"], "claude")
            self.reviews.check(703, SHA, "high")
            with mock.patch.object(pr_review_connector, "_head_provider", return_value="anthropic"):
                with self.assertRaises(ToolError):
                    pr_review_connector.register({"role": "codex", "pr": 703, "head_sha": SHA,
                                                  "worker_id": "codex-worker"})
        finally:
            connector_app.reset(app)
            coord._state.clear()
            coord._state.update(old_coord)
            pr_review_connector._state["reviews"] = None

    def test_studio_224_builder_proof_uses_linked_github_author_on_current_head(self):
        client = mock.Mock()
        client.get.side_effect = [
            mock.Mock(status_code=200, json=lambda: {"head": {"sha": SHA}}),
            mock.Mock(status_code=200, json=lambda: {"author": {"login": "claude"}}),
        ]
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "token"}):
            self.assertEqual(pr_review_connector._head_provider(702, SHA, client), "anthropic")
        self.assertEqual(client.get.call_count, 2)

    def test_studio_224_builder_proof_rejects_old_head_and_unlinked_author(self):
        old = mock.Mock()
        old.get.return_value = mock.Mock(status_code=200, json=lambda: {"head": {"sha": SHA2}})
        unknown = mock.Mock()
        unknown.get.side_effect = [
            mock.Mock(status_code=200, json=lambda: {"head": {"sha": SHA}}),
            mock.Mock(status_code=200, json=lambda: {"author": {"login": "DrEaston"}}),
        ]
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "token"}):
            self.assertEqual(pr_review_connector._head_provider(702, SHA, old), "")
            self.assertEqual(pr_review_connector._head_provider(702, SHA, unknown), "")

    def test_studio_224_report_shows_each_pull_requests_risk(self):
        self.reviews.check(700, SHA, "high", ["core/chat/builds.py"])
        self.reviews.check(700, SHA2, "high", ["core/chat/builds.py"])
        notes = [item["summary"] for item in self.history() if item["action"] == "merge risk"]
        self.assertEqual(notes, ["Pull request #700: high risk (core/chat/builds.py)"])

    def test_studio_224_risk_is_recorded_once_per_commit(self):
        self.reviews.check(700, SHA, "high", ["first"])
        self.assertEqual(self.reviews.check(700, SHA, "low", ["second"])["risk"], "high")

    def test_studio_224_queue_lists_unreviewed_high_risk_for_eligible_roles(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.check(702, SHA, "normal")
        queue = self.reviews.queue()
        self.assertEqual([item["pr"] for item in queue], [700])
        self.assertNotIn("codex", queue[0]["may_review"])
        self.assertNotIn("chatgpt", queue[0]["may_review"])
        self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.")
        self.assertEqual(self.reviews.queue(), [])

    def test_studio_224_tools_act_as_the_signed_in_role(self):
        pr_review_connector._state["reviews"] = self.reviews
        old_coord = dict(coord._state)
        coord._state["db"] = self.db
        app = connector_app.set("Claude")
        try:
            self.reviews.check(700, SHA, "high")
            with mock.patch.object(pr_review_connector, "_author_providers", return_value=set()):
                queued = pr_review_connector.queue({"role": "duet"})
                self.assertEqual([item["pr"] for item in queued["waiting"]], [700])
                out = pr_review_connector.submit({"role": "duet", "pr": 700, "head_sha": SHA, "verdict": "pass",
                                                  "checked": ["diff"], "notes": "Fine.", "worker_id": "duet-1"})
                self.assertEqual(out["review"]["reviewer_role"], "duet")
                with self.assertRaises(ToolError):
                    pr_review_connector.submit({"role": "codex", "pr": 700, "head_sha": SHA, "verdict": "pass",
                                                "checked": ["diff"], "notes": "Fine."})
        finally:
            connector_app.reset(app)
            coord._state.clear()
            coord._state.update(old_coord)
            pr_review_connector._state["reviews"] = None


class Studio224FailedReviewRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "failed-review.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.builds = chat_builds.Builds(
            self.db, ChatStore(self.db), dispatch=lambda *args: None, pr_state=lambda work: "open")
        self.reviews = PRReviews(self.db)
        conn = self.db.connect()
        conn.execute("INSERT INTO app_feedback_reports (title, raw_feedback, user_id) "
                     "VALUES ('Synthetic', 'Test', 1)")
        self.report = conn.execute("SELECT max(id) FROM app_feedback_reports").fetchone()[0]
        self.build = self.builds.start(
            ChatStore(self.db).create("c")["id"], "work", report_id=self.report, area="chat")
        self.builds._set(self.build["id"], status="replied", pull_request=700, builder_lane="codex")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_224_failed_current_review_requeues_report_with_open_pr(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.submit(700, SHA, "duet", "fail", ["diff"], "Needs a correction.")

        self.assertTrue(self.builds.report_eligible(self.report))

    def test_studio_224_old_failed_review_does_not_requeue_corrected_open_pr(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.submit(700, SHA, "duet", "fail", ["diff"], "Needs a correction.")
        self.reviews.check(700, SHA2, "high")

        self.assertFalse(self.builds.report_eligible(self.report))


class Studio224ReviewerCapacityTests(_Setup):
    def allowance(self, **changes):
        value = {"availability": "current", "remaining_percent": 70,
                 "reserve_percent": 20, "review_used_percent": 0}
        value.update(changes)
        return value

    def test_studio_224_review_claim_is_separate_atomic_and_provider_limited(self):
        self.reviews.check(700, SHA, "high")
        first = self.reviews.claim("duet", "reviewer-a", self.allowance())
        self.assertEqual(700, first["task"]["pr"])
        self.assertEqual("anthropic", first["task"]["provider"])
        blocked = self.reviews.claim("claude", "reviewer-b", self.allowance())
        self.assertIsNone(blocked["task"])
        self.assertIn("already active", blocked["reason"])
        self.assertFalse(self.reviews.claim("codex", "builder-provider", self.allowance())["task"])

    def test_studio_224_review_claim_fails_closed_for_allowance_and_reserve(self):
        self.reviews.check(700, SHA, "high")
        cases = [
            self.allowance(availability="stale"),
            self.allowance(remaining_percent=20, reserve_percent=20),
            self.allowance(review_used_percent=10),
        ]
        for number, allowance in enumerate(cases):
            result = self.reviews.claim("duet", f"worker-{number}", allowance)
            self.assertIsNone(result["task"])

    def test_studio_224_review_lease_renews_recovers_and_expires_with_head(self):
        now = [1000.0]
        self.reviews.clock = lambda: now[0]
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a", self.allowance())["task"]
        self.assertTrue(self.reviews.renew("duet", 700, SHA, "reviewer-a", task["lease_token"]))
        self.assertTrue(self.reviews.release("duet", 700, SHA, "reviewer-a", task["lease_token"], "runner failed"))
        self.assertIn("backoff", self.reviews.claim("duet", "reviewer-b", self.allowance())["reason"])
        now[0] += 61
        recovered = self.reviews.claim("duet", "reviewer-b", self.allowance())["task"]
        self.assertEqual(2, recovered["attempts"])
        self.reviews.check(700, SHA2, "high")
        now[0] += self.reviews.REVIEW_LEASE_SECONDS + 1
        newest = self.reviews.claim("duet", "reviewer-c", self.allowance())["task"]
        self.assertEqual(SHA2, newest["head_sha"])

    def test_studio_224_capacity_is_visible_without_counting_coding_slots(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.claim("duet", "reviewer-a", self.allowance())
        visible = self.reviews.capacity("duet")
        self.assertEqual(1, visible["waiting"])
        self.assertEqual("reviewer-a", visible["active"]["worker_id"])
        self.assertEqual(10, visible["share_percent"])


    def test_studio_224_review_claim_skips_a_head_in_backoff_for_the_next_one(self):
        # review 71: one head in retry backoff must not idle the review lane while another head waits
        self.reviews.check(700, SHA, "high")
        first = self.reviews.claim("duet", "reviewer-a", self.allowance())["task"]
        self.reviews.release("duet", 700, SHA, "reviewer-a", first["lease_token"], "runner failed")
        self.now[0] += 1
        self.db.connect().execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) "
                                  "VALUES (704, 'codex', ?)", (self.report,))
        self.db._commit()
        self.reviews.check(704, SHA2, "high")
        nxt = self.reviews.claim("duet", "reviewer-b", self.allowance())
        self.assertEqual(704, nxt["task"]["pr"])
        self.reviews.release("duet", 704, SHA2, "reviewer-b", nxt["task"]["lease_token"], "runner failed")
        blocked = self.reviews.claim("duet", "reviewer-c", self.allowance())
        self.assertIsNone(blocked["task"])
        self.assertEqual(2, len(blocked["skipped"]))  # names every head it skipped
        self.assertIn("#700", blocked["reason"])
        self.assertIn("#704", blocked["reason"])

    def test_studio_224_clean_exit_without_a_recorded_review_goes_back_for_retry(self):
        # review 71: exit 0 alone must not count as a review
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a", self.allowance())["task"]
        out = self.reviews.finish("duet", 700, SHA, "reviewer-a", task["lease_token"], self.allowance())
        self.assertEqual({"recorded": False, "released": True}, out)
        self.assertIn("backoff", self.reviews.claim("duet", "reviewer-b", self.allowance())["reason"])

    def test_studio_224_clean_exit_with_a_recorded_review_counts(self):
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a", self.allowance())["task"]
        self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.", reviewer_id="reviewer-a")
        out = self.reviews.finish("duet", 700, SHA, "reviewer-a", task["lease_token"], self.allowance())
        self.assertEqual({"recorded": True, "released": False}, out)
        self.assertFalse(self.reviews.finish("duet", 700, SHA, "someone-else", task["lease_token"])["recorded"])

    def test_studio_224_review_share_is_measured_not_assumed(self):
        # review 71: review_used_percent was hardcoded 0, so the 10% share could never close
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a",
                                  self.allowance(remaining_percent=70, observed_at=900))["task"]
        self.assertEqual(self.reviews.REVIEW_ESTIMATE_PERCENT, self.reviews.review_used_percent("duet", 0))  # held
        self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.", reviewer_id="reviewer-a")
        self.reviews.finish("duet", 700, SHA, "reviewer-a", task["lease_token"],
                            self.allowance(remaining_percent=58, observed_at=950))
        used = self.reviews.review_used_percent("duet", 0)
        self.assertEqual(12.0, used)
        self.reviews.check(704, SHA2, "high")
        self.db.connect().execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) "
                                  "VALUES (704, 'codex', ?)", (self.report,))
        self.db._commit()
        refused = self.reviews.claim("duet", "reviewer-b", self.allowance(review_used_percent=used))
        self.assertIsNone(refused["task"])
        self.assertIn("10%", refused["reason"])
        self.assertEqual(0.0, self.reviews.review_used_percent("duet", self.now[0] + 1))  # outside the window


    def test_studio_224_a_review_on_the_same_cached_reading_is_not_free(self):
        # ChatGPT, review of 38ee6ba: finishing against the reading taken at claim counted 0
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a", self.allowance(observed_at=900))["task"]
        self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.", reviewer_id="reviewer-a")
        self.reviews.finish("duet", 700, SHA, "reviewer-a", task["lease_token"], self.allowance(observed_at=900))
        self.assertEqual(self.reviews.REVIEW_ESTIMATE_PERCENT, self.reviews.review_used_percent("duet", 0))

    def test_studio_224_a_failed_review_is_charged_when_released(self):
        # ChatGPT, review of 38ee6ba: release neither collected nor charged usage
        self.reviews.check(700, SHA, "high")
        task = self.reviews.claim("duet", "reviewer-a", self.allowance(remaining_percent=70, observed_at=900))["task"]
        self.reviews.release("duet", 700, SHA, "reviewer-a", task["lease_token"], "runner failed",
                             self.allowance(remaining_percent=65, observed_at=990))
        self.assertEqual(5.0, self.reviews.review_used_percent("duet", 0))
        self.now[0] += 61
        again = self.reviews.claim("duet", "reviewer-b", self.allowance(observed_at=1000))["task"]
        self.reviews.release("duet", 700, SHA, "reviewer-b", again["lease_token"], "timed out")  # no reading
        self.assertEqual(5.0 + self.reviews.REVIEW_ESTIMATE_PERCENT, self.reviews.review_used_percent("duet", 0))

    def test_studio_224_a_review_whose_worker_vanished_keeps_its_charge(self):
        self.reviews.check(700, SHA, "high")
        self.reviews.claim("duet", "reviewer-a", self.allowance(observed_at=900))
        self.now[0] += self.reviews.REVIEW_LEASE_SECONDS + 1  # never released or finished
        again = self.reviews.claim("duet", "reviewer-b", self.allowance(observed_at=1000))["task"]
        self.assertEqual(2, again["attempts"])
        self.assertEqual(2 * self.reviews.REVIEW_ESTIMATE_PERCENT, self.reviews.review_used_percent("duet", 0))


    def test_studio_224_review_claim_counts_the_estimate_against_reserve_and_share(self):
        # ChatGPT, re-review of 4215ec1: the 2% a review holds must fit inside both limits before it starts
        self.reviews.check(700, SHA, "high")
        estimate = self.reviews.REVIEW_ESTIMATE_PERCENT
        tight_reserve = self.allowance(remaining_percent=20 + estimate, reserve_percent=20)
        self.assertIn("reserve", self.reviews.claim("duet", "a", tight_reserve)["reason"])
        near_share = self.allowance(review_used_percent=self.reviews.REVIEW_SHARE_PERCENT - estimate + 0.5)
        self.assertIn("10%", self.reviews.claim("duet", "b", near_share)["reason"])
        self.assertTrue(self.reviews.claim("duet", "c", self.allowance())["task"])

    def test_studio_224_worker_claim_skips_a_head_its_company_wrote_for_the_next_one(self):
        # ChatGPT, re-review of 4215ec1: the laptop's claim path leased mixed-provider heads that submit refuses
        self.db.connect().execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) "
                                  "VALUES (704, 'codex', ?)", (self.report,))
        self.db._commit()
        self.reviews.check(700, SHA, "high")
        self.now[0] += 1
        self.reviews.check(704, SHA2, "high")
        written = {700: {"anthropic"}, 704: set()}
        with mock.patch.dict(routes._setup, {"db": self.db}), \
                mock.patch.object(routes.chat_builds, "token_ok", return_value=True), \
                mock.patch.object(routes, "_review_allowance", return_value=self.allowance()), \
                mock.patch.object(pr_review_connector, "_author_providers",
                                  side_effect=lambda pr, sha: written[pr]):
            out = routes.reviewer_claim("anthropic", {"worker_id": "laptop/review"}, "token")
        self.assertEqual(704, out["task"]["pr"])
        skipped = self.db.connect().execute(
            "SELECT count(*) FROM dieter_pr_review_tasks WHERE pr=700").fetchone()[0]
        self.assertEqual(0, skipped)  # no attempt counted on the head it can't review

    def test_studio_224_review_claim_skips_a_head_whose_authors_cant_be_read(self):
        self.reviews.check(700, SHA, "high")
        out = self.reviews.claim("duet", "a", self.allowance(), authors=lambda pr, sha: None)
        self.assertIsNone(out["task"])
        self.assertIn("couldn't read who wrote", out["reason"])
        out = self.reviews.claim("duet", "a", self.allowance(), authors=lambda pr, sha: {"anthropic"})
        self.assertIn("anthropic wrote part of it", out["reason"])


class Studio224BuilderProvenanceTests(_Setup):
    """Coord #211: who built a pull request must not flip, and must survive Update branch."""

    def test_studio_224_a_later_build_that_only_names_the_pr_does_not_take_it(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) VALUES (701, 'codex', ?)",
                     (self.report,))  # like Codex build 782 naming #590 after Duet opened it
        self.db._commit()
        self.assertEqual(("claude_duet", self.report), self.reviews.builder(701, SHA))
        self.reviews.check(701, SHA, "high")
        queued = next(item for item in self.reviews.queue() if item["pr"] == 701)
        self.assertIn("chatgpt", queued["may_review"])
        self.assertNotIn("duet", queued["may_review"])

    def test_studio_224_registration_carries_across_a_conflict_free_merge_of_main(self):
        self.reviews.check(702, SHA, "high", diff_fingerprint=FINGERPRINT)
        self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        merged = self.reviews.check(702, SHA2, "high", diff_fingerprint=FINGERPRINT, parents=["e" * 40, SHA])
        self.assertEqual("claude", merged["builder_lane"])
        self.assertEqual(("claude", self.report), self.reviews.builder(702, SHA2))
        self.reviews.submit(702, SHA2, "chatgpt", "pass", ["diff"], "Fine.")
        self.assertTrue(self.reviews.check(702, SHA2, "high")["ok"])

    def test_studio_224_a_changed_diff_needs_fresh_builder_evidence(self):
        self.reviews.check(702, SHA, "high", diff_fingerprint=FINGERPRINT)
        self.reviews.register_builder(702, SHA, "claude", "scheduled-claude", self.report, "anthropic")
        self.reviews.check(702, SHA2, "high", diff_fingerprint="f" * 64, parents=["e" * 40, SHA])
        self.assertEqual(("", None), self.reviews.builder(702, SHA2))
        self.reviews.check(702, SHA3, "high", diff_fingerprint=FINGERPRINT, parents=[SHA])  # not a merge
        self.assertEqual(("", None), self.reviews.builder(702, SHA3))


    def test_studio_224_a_pr_written_by_two_companies_fails_closed(self):
        # ChatGPT, review of 38ee6ba: #591 was opened by Codex, then Duet wrote its head
        self.reviews.check(700, SHA, "high")  # builder: codex (openai)
        with self.assertRaises(Refused):
            self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.", author_providers={"anthropic"})
        with self.assertRaises(Refused):
            self.reviews.submit(700, SHA, "chatgpt", "pass", ["diff"], "Fine.", author_providers={"anthropic"})
        self.assertFalse(self.reviews.check(700, SHA, "high")["ok"])
        self.reviews.submit(700, SHA, "duet", "pass", ["diff"], "Fine.", author_providers=set())  # Codex alone
        self.assertTrue(self.reviews.check(700, SHA, "high")["ok"])

    def test_studio_224_connector_refuses_a_review_when_authorship_cannot_be_read(self):
        pr_review_connector._state["reviews"] = self.reviews
        old_coord = dict(coord._state)
        coord._state["db"] = self.db
        app = connector_app.set("Claude")
        try:
            self.reviews.check(700, SHA, "high")
            with mock.patch.object(pr_review_connector, "_author_providers", return_value=None):
                with self.assertRaises(ToolError):
                    pr_review_connector.submit({"role": "duet", "pr": 700, "head_sha": SHA, "verdict": "pass",
                                                "checked": ["diff"], "notes": "Fine."})
            with mock.patch.object(pr_review_connector, "_author_providers", return_value={"anthropic"}):
                self.assertEqual([], pr_review_connector.queue({"role": "duet"})["waiting"])
                with self.assertRaises(ToolError):
                    pr_review_connector.submit({"role": "duet", "pr": 700, "head_sha": SHA, "verdict": "pass",
                                                "checked": ["diff"], "notes": "Fine."})
            self.assertEqual([], self.reviews.reviews(700, SHA))
        finally:
            connector_app.reset(app)
            coord._state.clear()
            coord._state.update(old_coord)
            pr_review_connector._state["reviews"] = None

    def test_studio_224_author_providers_reads_every_commit_on_the_exact_head(self):
        class Client:
            def __init__(self, head, logins):
                self.head, self.logins = head, logins

            def get(self, url, **kwargs):
                if url.endswith("/commits"):
                    return _Response([{"author": {"login": login}} for login in self.logins])
                return _Response({"head": {"sha": self.head}})
        with mock.patch.dict("os.environ", {"DIETER_GITHUB_TOKEN": "t"}):
            mixed = Client(SHA, ["DrEaston", "claude", "DrEaston"])
            self.assertEqual({"anthropic"}, pr_review_connector._author_providers(702, SHA, mixed))
            self.assertEqual(set(), pr_review_connector._author_providers(702, SHA, Client(SHA, ["DrEaston"])))
            self.assertIsNone(pr_review_connector._author_providers(702, SHA, Client(SHA2, ["claude"])))
        with mock.patch.dict("os.environ", {"DIETER_GITHUB_TOKEN": ""}):
            self.assertIsNone(pr_review_connector._author_providers(702, SHA, mixed))

    def test_studio_224_unknown_workflow_bot_authorship_fails_closed(self):
        # A GitHub workflow can push code for either provider, so its generic account is not proof of independence.
        class Client:
            def get(self, url, **kwargs):
                if url.endswith("/commits"):
                    return _Response([{"author": {"login": "github-actions[bot]"}}])
                return _Response({"head": {"sha": SHA}})

        with mock.patch.dict("os.environ", {"DIETER_GITHUB_TOKEN": "t"}):
            self.assertIsNone(pr_review_connector._author_providers(702, SHA, Client()))


class Studio224ReviewLinkTests(_Setup):
    """ChatGPT's review of PR #526 was filed on #217: a released #217 build's reason said "PR #526"."""

    def test_studio_224_released_build_does_not_take_a_reviews_report(self):
        conn = self.db.connect()
        conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN status TEXT DEFAULT 'replied'")
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id, status) "
                     "VALUES (700, 'claude_duet', 9999, 'failed')")
        self.db._commit()
        self.assertEqual(("codex", self.report), self.reviews.builder(700))
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id, status) "
                     "VALUES (703, 'claude_duet', 9999, 'failed')")
        self.db._commit()
        self.assertEqual(("claude_duet", 9999), self.reviews.builder(703))  # only a released build names it

    def test_studio_224_release_reason_does_not_claim_a_pull_request(self):
        from core.chat import builds as chat_builds
        from core.chat.store import ChatStore

        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.db.connect().execute("DROP TABLE dieter_chat_builds")
        self.db._commit()
        builds = chat_builds.Builds(self.db, ChatStore(self.db), dispatch=lambda *a: None, pr_state=lambda w: "open")
        conn = builds._conn()
        conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,status,created_at,updated_at,report_id) "
                     "VALUES (1,1,'working',1,1,217)")
        self.db._commit()
        build_id = conn.execute("SELECT max(id) FROM dieter_chat_builds").fetchone()[0]
        builds.add_progress(build_id, "Released: waits behind #216 (PR #526, under review)")
        self.assertIsNone(builds._row(build_id)["pull_request"])
        builds.add_progress(build_id, "Opened pull request #530")
        self.assertEqual(530, builds._row(build_id)["pull_request"])


class Studio224MergeCheckTests(_Setup):
    def setUp(self):
        super().setUp()
        self.old_setup = dict(routes._setup)
        self.old_notify = dict(notify_routes._state)
        routes.configure(self.db, lambda request: None)
        notify_routes.configure(self.db)
        notify_routes.store().after_post = lambda: None
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.env = mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "secret"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        routes._setup.clear()
        routes._setup.update(self.old_setup)
        notify_routes._state.clear()
        notify_routes._state.update(self.old_notify)
        super().tearDown()

    def post(self, body, token="secret"):
        return self.client.post("/chat/api/pr-merge-check", json=body, headers={"X-Dieter-Build": token})

    def test_studio_224_merge_check_requires_build_token(self):
        self.assertEqual(self.post({"pr": 700, "head_sha": SHA, "risk": "low"}, token="wrong").status_code, 401)

    def test_studio_224_merge_check_answers_by_risk(self):
        self.assertTrue(self.post({"pr": 700, "head_sha": SHA, "risk": "low"}).json()["ok"])
        answer = self.post({"pr": 700, "head_sha": SHA2, "risk": "high", "reasons": ["core/chat/x.py"]}).json()
        self.assertFalse(answer["ok"])
        self.assertEqual(self.post({"pr": 700, "head_sha": "zz", "risk": "high"}).status_code, 422)

    def test_studio_224_overdue_review_alerts_once(self):
        routes_reviews = mock.patch("core.coordination.pr_reviews.time.time", side_effect=lambda: self.now[0])
        routes_reviews.start()
        try:
            self.post({"pr": 700, "head_sha": SHA, "risk": "high"})
            self.now[0] += OVERDUE + 1
            for _ in range(2):
                self.assertTrue(self.post({"pr": 700, "head_sha": SHA, "risk": "high"}).json()["overdue"])
        finally:
            routes_reviews.stop()
        conn = self.db.connect()
        alerts = conn.execute("SELECT count(*) FROM coord_messages WHERE dedup_key=?",
                              (f"pr-review-overdue:700:{SHA}",)).fetchone()[0]
        self.assertEqual(alerts, 1)


def _gate_module():
    spec = importlib.util.spec_from_file_location("risk_gate", ROOT / ".github" / "scripts" / "risk_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeGh:
    """Records gh calls and answers the few reads the gate makes."""

    def __init__(self, diff="", labels=None, comments="", pulls=None, run_id="99"):
        self.calls, self.diff, self.labels, self.comments = [], diff, labels or [], comments
        self.pulls, self.run_id = pulls or [], run_id

    def __call__(self, *args, stdin=None):
        self.calls.append(args)
        if args[:2] == ("pr", "diff"):
            return 0, self.diff
        if args[:2] == ("pr", "view"):
            return 0, json.dumps(self.labels)
        if args[:2] == ("pr", "list"):
            return 0, json.dumps(self.pulls)
        if args[0] == "api" and "/comments" in args[1]:
            return 0, self.comments
        if args[0] == "api" and "ci.yml/runs" in args[1]:
            return 0, self.run_id
        return 0, ""

    def did(self, *prefix):
        return [call for call in self.calls if call[:len(prefix)] == prefix]


DOCS_DIFF = "diff --git a/docs/a.md b/docs/a.md\n+hello\n"
CHAT_DIFF = "diff --git a/core/chat/builds.py b/core/chat/builds.py\n+x = 1\n"


class Studio224GateTests(unittest.TestCase):
    def setUp(self):
        self.gate = _gate_module()

    def test_studio_224_docs_only_merges_on_green_with_low_label(self):
        fake = _FakeGh(diff=DOCS_DIFF)
        ok, reason = self.gate.check(5, SHA, run=fake, ask=lambda *a: {"ok": True, "reason": "low risk"})
        self.assertTrue(ok)
        self.assertIn("low", reason)
        self.assertTrue(any("risk-low" in call for call in fake.did("pr", "edit")))

    def test_studio_224_high_waits_and_comments_once_per_commit(self):
        waiting = {"ok": False, "reason": "high risk: waiting for an independent review"}
        fake = _FakeGh(diff=CHAT_DIFF, labels=["risk-normal"])
        ok, _ = self.gate.check(6, SHA, run=fake, ask=lambda *a: waiting)
        self.assertFalse(ok)
        edit = fake.did("pr", "edit")[0]
        self.assertIn("risk-high", edit)
        self.assertIn("--remove-label", edit)
        self.assertEqual(len(fake.did("pr", "comment")), 1)
        again = _FakeGh(diff=CHAT_DIFF, labels=["risk-high"], comments=self.gate.MARKER.format(sha=SHA))
        self.gate.check(6, SHA, run=again, ask=lambda *a: waiting)
        self.assertEqual(again.did("pr", "comment"), [])
        self.assertEqual(again.did("pr", "edit"), [])

    def test_studio_224_high_merges_after_passing_review(self):
        fake = _FakeGh(diff=CHAT_DIFF)
        ok, _ = self.gate.check(6, SHA, run=fake, ask=lambda *a: {"ok": True, "reason": "passed review by duet"})
        self.assertTrue(ok)

    def test_studio_224_diff_fingerprint_survives_only_metadata_changes(self):
        before = CHAT_DIFF.replace("+x = 1", "@@ -1 +1 @@\n-x = 0\n+x = 1")
        after = before.replace("@@ -1 +1 @@", "@@ -8 +8 @@")
        changed = after.replace("+x = 1", "+x = 2")
        self.assertEqual(self.gate.diff_fingerprint(before), self.gate.diff_fingerprint(after))
        self.assertNotEqual(self.gate.diff_fingerprint(before), self.gate.diff_fingerprint(changed))

    def test_studio_224_passing_review_triggers_ci_without_waiting_for_schedule(self):
        client = mock.Mock()
        client.get.return_value = mock.Mock(status_code=200, json=lambda: {"workflow_runs": [{"id": 91}]})
        client.post.return_value = mock.Mock(status_code=201)
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "token"}):
            self.assertTrue(pr_review_connector._rerun_ci(SHA, client=client))
        client.post.assert_called_once()
        self.assertIn("/actions/runs/91/rerun", client.post.call_args.args[0])

    def test_studio_224_saved_review_survives_ci_rerun_failure(self):
        client = mock.Mock()
        client.get.side_effect = RuntimeError("GitHub unavailable")
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "token"}):
            self.assertFalse(pr_review_connector._rerun_ci(SHA, client=client))

    def test_studio_224_unreachable_dieter_holds_only_high(self):
        self.assertEqual(self.gate.decide("high", None)[0], False)
        self.assertEqual(self.gate.decide("normal", None)[0], True)
        self.assertEqual(self.gate.decide("low", None)[0], True)

    def test_studio_224_unreadable_diff_never_gets_a_carryover_fingerprint(self):
        class DiffFailure(_FakeGh):
            def __call__(self, *args, stdin=None):
                if args[:2] == ("pr", "diff"):
                    self.calls.append(args)
                    return 1, ""
                return super().__call__(*args, stdin=stdin)

        seen = {}
        def ask(*args):
            seen["args"] = args
            return {"ok": False, "reason": "waiting"}

        ok, reason = self.gate.check(6, SHA, run=DiffFailure(), ask=ask)
        self.assertFalse(ok)
        self.assertIn("high risk", reason)
        self.assertEqual(seen["args"][4], "")

    def test_studio_224_recheck_reruns_ci_only_for_reviewed_high(self):
        pulls = [{"number": 7, "headRefOid": SHA, "isDraft": False, "labels": [{"name": "risk-high"}]},
                 {"number": 8, "headRefOid": SHA2, "isDraft": False, "labels": [{"name": "risk-high"}]},
                 {"number": 9, "headRefOid": SHA, "isDraft": False, "labels": [{"name": "hold"}]}]
        fake = _FakeGh(pulls=pulls)
        rerun = self.gate.recheck(run=fake, ask=lambda pr, *a: {"ok": pr == 7})
        self.assertEqual(rerun, [7])
        self.assertEqual(len([call for call in fake.calls if "-X" in call]), 1)

    def test_studio_224_automerge_runs_the_gate_and_rechecks(self):
        workflow = (ROOT / ".github" / "workflows" / "automerge.yml").read_text(encoding="utf-8")
        self.assertIn("python .github/scripts/risk_gate.py check \"$n\" \"$SHA\"", workflow)
        self.assertIn("python .github/scripts/risk_gate.py recheck", workflow)
        self.assertIn("issues: write", workflow)
        self.assertIn("BUILD_SYSTEM: '^\\.github/workflows/(deploy|undo|automerge)\\.yml$'", workflow)
        gate = workflow.index("risk_gate.py check")
        self.assertLess(workflow.index("merge_gate.py"), gate)
        self.assertLess(gate, workflow.index("gh pr merge"))

    def test_studio_224_risk_is_labelled_and_review_queued_while_ci_runs(self):
        workflow = (ROOT / ".github" / "workflows" / "risk-label.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request:", workflow)
        self.assertNotIn("pull_request_target", workflow)
        self.assertIn("types: [opened, reopened, synchronize]", workflow)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", workflow)
        self.assertIn("ref: main", workflow)
        self.assertIn("risk_gate.py check", workflow)

    def test_studio_224_clean_main_refresh_explicitly_runs_ci_and_automerge(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        automerge = (ROOT / ".github" / "workflows" / "automerge.yml").read_text(encoding="utf-8")
        refresh = (ROOT / ".github" / "workflows" / "refresh-prs.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", ci)
        self.assertIn("workflow_dispatch", automerge)
        self.assertIn("actions: write", refresh)

    def test_studio_224_rules_are_in_claude_md(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        for needle in ("risk-high", "pr_review_submit", "merge_risk.py", "different provider"):
            self.assertIn(needle, text)



class Studio224SignedOutReachTests(unittest.TestCase):
    """Live check, Dec 13: the automerge risk gate got "Dieter unreachable" on every pull request because the sign-in
    check stopped the workflow (no session cookie) before the route could check DIETER_BUILD_TOKEN."""

    @classmethod
    def setUpClass(cls):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def test_studio_224_workflow_endpoints_reach_their_token_check_without_a_session(self):
        client = TestClient(self.api.app)
        client.cookies.clear()
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "workflow-secret"}):
            for path in ("/chat/api/pr-merge-check", "/chat/api/main-test-failure"):
                wrong = client.post(path, json={}, headers={"X-Dieter-Build": "nope"}, follow_redirects=False)
                self.assertEqual(401, wrong.status_code, path)  # the route's own token check, not the sign-in page
                right = client.post(path, json={}, headers={"X-Dieter-Build": "workflow-secret"},
                                    follow_redirects=False)
                self.assertEqual(422, right.status_code, path)  # past the token check: the empty body is refused


if __name__ == "__main__":
    unittest.main()
