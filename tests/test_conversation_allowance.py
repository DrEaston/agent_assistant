"""Studio #355 Phase 3: disabled, scoped included-API accounting."""

import tempfile
import threading
import types
import unittest
from unittest import mock

from core.conversation import AllowanceDenied, IncludedAllowance
from core.conversation.included_provider import API_KEY_ENV, IncludedProvider, MODEL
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

    def test_provider_stays_disabled_when_api_key_is_set(self):
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "configured"}):
            provider = IncludedProvider(
                self.db,
                client_factory=lambda: self.fail("disabled provider must not create a client"),
                clock=lambda: self.now[0],
            )
            self.assertFalse(provider.available)
            with self.assertRaisesRegex(AllowanceDenied, "disabled"):
                provider.answer(1, {"capability": "kitchen.assistance"},
                                [{"role": "user", "text": "Help with dinner"}])

    def test_shared_openai_key_never_makes_pilot_available(self):
        provider = IncludedProvider(self.db, enabled=True, clock=lambda: self.now[0])
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "shared"}, clear=True):
            self.assertFalse(provider.available)

    def _enabled_provider(self, response):
        completion = mock.Mock()
        completion.chat.completions.create.return_value = response
        provider = IncludedProvider(
            self.db, enabled=True, client_factory=lambda: completion,
            clock=lambda: self.now[0],
        )
        return provider, completion

    @staticmethod
    def _response(*, model=MODEL, text="A bounded answer", input_tokens=100,
                  output_tokens=20, usage=True):
        return types.SimpleNamespace(
            model=model,
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text))],
            usage=(types.SimpleNamespace(prompt_tokens=input_tokens,
                                         completion_tokens=output_tokens)
                   if usage else None),
        )

    def test_enabled_provider_uses_server_model_and_reconciles_rounded_cost(self):
        provider, client = self._enabled_provider(self._response(input_tokens=1, output_tokens=1))
        with mock.patch.dict("os.environ", {API_KEY_ENV: "configured"}):
            result = provider.answer(1, {"capability": "kitchen.assistance"},
                                     [{"role": "user", "text": "Help with dinner"}])
        self.assertEqual(MODEL, result["model"])
        call = client.chat.completions.create.call_args.kwargs
        self.assertEqual(MODEL, call["model"])
        self.assertEqual(1, provider._cost(1, 1))
        row = self.db.connect().execute(
            "SELECT actual_units,status FROM conversation_allowance_reservations"
        ).fetchone()
        self.assertEqual((1, "reconciled"), tuple(row))

    def test_missing_credential_fails_before_reserving_allowance(self):
        provider, client = self._enabled_provider(self._response())
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(AllowanceDenied, "unavailable"):
                provider.answer(1, {"capability": "kitchen.assistance"},
                                [{"role": "user", "text": "Help"}])
        client.chat.completions.create.assert_not_called()
        table = self.db.connect().execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='conversation_allowance_reservations'"
        ).fetchone()
        self.assertIsNone(table)

    def test_wrong_model_missing_usage_and_malformed_usage_consume_full_reservation(self):
        cases = (
            self._response(model="unapproved-model"),
            self._response(usage=False),
            self._response(input_tokens="not-a-number"),
        )
        with mock.patch.dict("os.environ", {API_KEY_ENV: "configured"}):
            for index, response in enumerate(cases, start=1):
                with self.subTest(index=index):
                    provider, _ = self._enabled_provider(response)
                    with self.assertRaises(AllowanceDenied):
                        provider.answer(index, {"capability": "kitchen.assistance"},
                                        [{"role": "user", "text": "Help"}])
        rows = self.db.connect().execute(
            "SELECT actual_units,status FROM conversation_allowance_reservations ORDER BY user_id"
        ).fetchall()
        self.assertEqual([(650, "consumed_uncertain")] * 3,
                         [tuple(row) for row in rows])

    def test_status_reports_personal_shared_reset_and_uncertain_usage(self):
        service = self.allowance(per_user_units=100, aggregate_units=200, max_turn_units=10,
                                 max_output_units=10, period_seconds=1000)
        service.reserve("known", 4, "kitchen.assistance", input_chars=1,
                        requested_output_units=10, model=MODEL)
        service.reconcile("known", 3)
        service.reserve("unknown", 4, "kitchen.assistance", input_chars=1,
                        requested_output_units=10, model=MODEL)
        service.reconcile("unknown", outcome="timeout")
        status = service.status(4)
        self.assertEqual(87, status["personal_remaining"])
        self.assertEqual(187, status["aggregate_remaining"])
        self.assertTrue(status["unknown_usage"])
        self.assertTrue(status["reset_at"].endswith("Z"))

    def test_usage_over_reserved_max_fails_closed_at_full_reservation(self):
        provider, _ = self._enabled_provider(
            self._response(input_tokens=4_000, output_tokens=501)
        )
        with mock.patch.dict("os.environ", {API_KEY_ENV: "configured"}):
            with self.assertRaisesRegex(AllowanceDenied, "exceeded"):
                provider.answer(1, {"capability": "trainer.assistance"},
                                [{"role": "user", "text": "Help"}])
        row = self.db.connect().execute(
            "SELECT actual_units,status FROM conversation_allowance_reservations"
        ).fetchone()
        self.assertEqual((650, "consumed_uncertain"), tuple(row))


if __name__ == "__main__":
    unittest.main()
