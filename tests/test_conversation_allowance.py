"""Studio #355 Phase 3: disabled, scoped included-API accounting."""

import tempfile
import threading
import unittest
from unittest import mock

from core.conversation import AllowanceDenied, IncludedAllowance
from core.conversation.included_provider import IncludedProvider, MODEL
from database import Database


class IncludedAllowanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name + "/allowance.db")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self._close_db)
        self.now = [1000]

    def _close_db(self):
        if self.db.conn is not None:
            self.db.conn.close()
            self.db.conn = None

    def allowance(self, **changes):
        settings = dict(enabled=True, allowed_capabilities={"kitchen.assistance", "trainer.assistance"},
                        per_user_units=200, aggregate_units=300, max_turn_units=100,
                        max_input_chars=1000, max_output_units=100, requests_per_window=10,
                        max_concurrent=2, clock=lambda: self.now[0])
        settings.update(changes)
        return IncludedAllowance(self.db, **settings)

    def test_default_is_disabled_with_empty_allowlist_and_zero_budget(self):
        with self.assertRaisesRegex(AllowanceDenied, "disabled"):
            IncludedAllowance(self.db).reserve("r1", 1, "kitchen.assistance",
                                               input_chars=10, requested_output_units=10)

    def test_kitchen_and_trainer_are_configurable_but_every_other_scope_is_denied(self):
        service = self.allowance()
        service.reserve("k", 1, "kitchen.assistance", input_chars=10, requested_output_units=20,
                        model="cheap-kitchen")
        service.reserve("t", 2, "trainer.assistance", input_chars=10, requested_output_units=20,
                        model="cheap-trainer")
        for index, scope in enumerate(("general.ask", "studio.development", "build.code", "music.assistance")):
            with self.subTest(scope=scope), self.assertRaises(AllowanceDenied):
                service.reserve(f"denied-{index}", 3, scope, input_chars=10, requested_output_units=20)

    def test_forged_labels_mixed_context_and_every_subpath_revalidate_scope(self):
        service = self.allowance()
        for index, operation in enumerate(("send", "retry", "model_switch", "transfer", "voice")):
            with self.assertRaises(AllowanceDenied):
                service.reserve(f"forged-{index}", 1, "general.ask", operation=operation,
                                context_capabilities=("kitchen.assistance",), input_chars=10,
                                requested_output_units=10)
        with self.assertRaisesRegex(AllowanceDenied, "Mixed"):
            service.reserve("mixed", 1, "kitchen.assistance",
                            context_capabilities=("kitchen.assistance", "studio.development"),
                            input_chars=10, requested_output_units=10)
        for operation in ("action", "tool"):
            with self.assertRaisesRegex(AllowanceDenied, "Actions and tools"):
                service.reserve(operation, 1, "kitchen.assistance", operation=operation,
                                input_chars=10, requested_output_units=10)

    def test_only_lowest_cost_approved_model_can_be_reserved(self):
        service = self.allowance(approved_models={
            "kitchen.assistance": ("cheap-kitchen", "large-kitchen"),
        })
        with self.assertRaisesRegex(AllowanceDenied, "lowest-cost"):
            service.reserve("large", 1, "kitchen.assistance", input_chars=10,
                            requested_output_units=10, model="large-kitchen")
        service.reserve("cheap", 1, "kitchen.assistance", input_chars=10,
                        requested_output_units=10, model="cheap-kitchen")

    def test_hard_user_aggregate_rate_concurrency_and_size_limits(self):
        service = self.allowance(per_user_units=100, aggregate_units=150, requests_per_window=2, max_concurrent=1)
        service.reserve("one", 1, "kitchen.assistance", input_chars=10, requested_output_units=80)
        with self.assertRaisesRegex(AllowanceDenied, "already in progress"):
            service.reserve("parallel", 1, "kitchen.assistance", input_chars=10, requested_output_units=10)
        service.reconcile("one", 70)
        with self.assertRaisesRegex(AllowanceDenied, "exhausted"):
            service.reserve("user-cap", 1, "kitchen.assistance", input_chars=10, requested_output_units=40)
        service.reserve("other", 2, "trainer.assistance", input_chars=10, requested_output_units=80)
        service.reconcile("other", 80)
        rate = self.allowance(per_user_units=1000, aggregate_units=1000, requests_per_window=1,
                              max_concurrent=2)
        rate.reserve("rate-one", 3, "kitchen.assistance", input_chars=10, requested_output_units=10)
        with self.assertRaisesRegex(AllowanceDenied, "rate limit"):
            rate.reserve("rate-two", 3, "kitchen.assistance", input_chars=10, requested_output_units=10)
        with self.assertRaises(AllowanceDenied):
            self.allowance().reserve("large", 4, "kitchen.assistance", input_chars=1001,
                                     requested_output_units=10)

    def test_duplicate_reserve_and_reconcile_are_idempotent_but_conflicts_fail(self):
        service = self.allowance()
        first = service.reserve("same", 1, "kitchen.assistance", input_chars=10, requested_output_units=50)
        again = service.reserve("same", 1, "kitchen.assistance", input_chars=10, requested_output_units=50)
        self.assertEqual(first, again)
        settled = service.reconcile("same", 23)
        self.assertEqual(settled, service.reconcile("same", 23))
        with self.assertRaisesRegex(AllowanceDenied, "already reconciled"):
            service.reconcile("same", 24)
        with self.assertRaisesRegex(AllowanceDenied, "conflicts"):
            service.reserve("same", 2, "trainer.assistance", input_chars=10, requested_output_units=50)

    def test_timeout_failure_or_missing_usage_never_releases_reservation_unsafely(self):
        service = self.allowance(per_user_units=100)
        service.reserve("timeout", 1, "kitchen.assistance", input_chars=10, requested_output_units=100)
        result = service.reconcile("timeout", outcome="timeout")
        self.assertEqual("consumed_uncertain", result.status)
        with self.assertRaisesRegex(AllowanceDenied, "exhausted"):
            service.reserve("after", 1, "kitchen.assistance", input_chars=10, requested_output_units=1)

    def test_concurrent_reservations_cannot_cross_aggregate_ceiling(self):
        service = self.allowance(per_user_units=100, aggregate_units=100, max_concurrent=1)
        outcomes = []

        def reserve(index):
            try:
                service.reserve(f"r{index}", index, "kitchen.assistance", input_chars=10,
                                requested_output_units=80)
                outcomes.append("reserved")
            except AllowanceDenied:
                outcomes.append("denied")

        threads = [threading.Thread(target=reserve, args=(index,)) for index in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(["reserved", "denied"], outcomes)

    def test_calendar_period_resets_turn_and_money_caps(self):
        service = self.allowance(per_user_units=20, aggregate_units=100, max_turn_units=10,
                                 max_turns_per_user=2, period_start=lambda now: 0 if now < 2000 else 2000)
        for index in range(2):
            service.reserve(f"old-{index}", 1, "kitchen.assistance", input_chars=10,
                            requested_output_units=10)
            service.reconcile(f"old-{index}", 10)
        with self.assertRaisesRegex(AllowanceDenied, "turn allowance"):
            service.reserve("blocked", 1, "kitchen.assistance", input_chars=10,
                            requested_output_units=1)
        self.now[0] = 2000
        service.reserve("new-period", 1, "kitchen.assistance", input_chars=10,
                        requested_output_units=10)

    def test_approved_pilot_policy_has_exact_hard_limits(self):
        provider = IncludedProvider(self.db, client_factory=lambda: None, clock=lambda: self.now[0])
        policy = provider.allowance
        self.assertEqual({"kitchen.assistance", "trainer.assistance"}, policy.allowed_capabilities)
        self.assertEqual((MODEL,), policy.approved_models["kitchen.assistance"])
        self.assertEqual(50, policy.max_turns_per_user)
        self.assertEqual(50_000, policy.per_user_units)
        self.assertEqual(1_000_000, policy.aggregate_units)
        self.assertEqual(4_000, policy.max_input_chars)

    def test_status_reports_authoritative_remaining_allowance_and_reset(self):
        service = self.allowance(per_user_units=100, aggregate_units=500, max_turn_units=20,
                                 max_turns_per_user=5, period_start=lambda now: 0 if now < 2000 else 2000)
        service.reserve("shown", 1, "kitchen.assistance", input_chars=10,
                        requested_output_units=20)
        status = service.status(1)
        self.assertEqual(80, status["remaining_units"])
        self.assertEqual(4, status["remaining_turns"])
        self.assertEqual(2000, status["reset_at"])

    def test_provider_does_not_clamp_reported_cost_above_reservation(self):
        class Usage:
            prompt_tokens = 0
            completion_tokens = 1000
        class Response:
            usage = Usage()
            choices = [type("Choice", (), {"message": type("Message", (), {"content": "answer"})()})()]
        class Client:
            chat = type("Chat", (), {"completions": type("Completions", (), {
                "create": staticmethod(lambda **kwargs: Response())})()})()
        provider = IncludedProvider(self.db, client_factory=Client, clock=lambda: self.now[0])
        provider.answer(1, {"capability": "kitchen.assistance"},
                        [{"role": "user", "text": "Help with dinner ingredients"}], "Kitchen page")
        row = self.db.connect().execute(
            "SELECT actual_units,status FROM conversation_allowance_reservations").fetchone()
        self.assertEqual(900, row["actual_units"])
        self.assertEqual("overage_recorded", row["status"])

    def test_provider_context_is_server_derived_and_pilot_has_kill_switch(self):
        kitchen = IncludedProvider._messages([{"role": "user", "text": "hello"}],
                                             "kitchen.assistance", "Authorized recipe page")
        self.assertIn("cooking, recipes, meals, and shopping", kitchen[0]["content"])
        self.assertIn("Authorized recipe page", kitchen[0]["content"])
        provider = IncludedProvider(self.db, client_factory=lambda: object())
        with mock.patch.dict("os.environ", {"INCLUDED_API_PILOT_ENABLED": "0"}):
            self.assertFalse(provider.available)

    def test_relabelled_development_request_is_denied_before_provider_call(self):
        provider = IncludedProvider(self.db, client_factory=lambda: self.fail("provider must not run"))
        with self.assertRaisesRegex(AllowanceDenied, "Kitchen or Trainer"):
            provider.answer(1, {"capability": "kitchen.assistance"},
                            [{"role": "user", "text": "Debug my code and deploy this build"}])

    def test_mixed_and_relabelled_tasks_fail_before_any_paid_call(self):
        provider = IncludedProvider(self.db, client_factory=lambda: self.fail("provider must not run"))
        for prompt in ("Write software for my recipe collection",
                       "Create a Python script that organizes my recipes",
                       "Design an algorithm that organizes my recipes",
                       "Explain quantum mechanics"):
            with self.subTest(prompt=prompt), self.assertRaises(AllowanceDenied):
                provider.answer(1, {"capability": "kitchen.assistance"},
                                [{"role": "user", "text": prompt}], "Kitchen page")

    def test_bounded_follow_up_is_allowed_but_development_follow_up_is_not(self):
        thread = {"capability": "trainer.assistance"}
        history = [{"role": "user", "text": "Help with my running pace"},
                   {"role": "assistant", "text": "Start a little slower."}]
        IncludedProvider.admit(thread, history, "How much slower for my run?")
        with self.assertRaises(AllowanceDenied):
            IncludedProvider.admit(thread, history, "Now write software for it")
        with self.assertRaises(AllowanceDenied):
            IncludedProvider.admit(thread, history, "Explain quantum mechanics")
        with self.assertRaises(AllowanceDenied):
            IncludedProvider.admit(thread, history, "Draft a legal contract")

    def test_missing_provider_usage_consumes_reservation_fail_closed(self):
        class Response:
            usage = None
            choices = [type("Choice", (), {"message": type("Message", (), {"content": "answer"})()})()]
        class Client:
            chat = type("Chat", (), {"completions": type("Completions", (), {
                "create": staticmethod(lambda **kwargs: Response())})()})()
        provider = IncludedProvider(self.db, client_factory=Client, clock=lambda: self.now[0])
        with self.assertRaisesRegex(RuntimeError, "billing data"):
            provider.answer(1, {"capability": "kitchen.assistance"},
                            [{"role": "user", "text": "Help with dinner"}], "Kitchen page")
        row = self.db.connect().execute(
            "SELECT actual_units,status FROM conversation_allowance_reservations").fetchone()
        self.assertEqual(650, row["actual_units"])
        self.assertEqual("consumed_uncertain", row["status"])


if __name__ == "__main__":
    unittest.main()
