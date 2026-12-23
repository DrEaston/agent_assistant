import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from core.credential_abuse import (
    MockCredentialRegistry,
    OBSERVATION_PENDING,
    RECONCILED,
    SUSPECTED_DIRECT_USE,
    TELEMETRY_UNAVAILABLE,
    UsageObservation,
    apply_spend_control,
    deduplicate_alerts,
    reconcile,
)


UTC = timezone.utc


class CredentialAbuseTabletopTests(unittest.TestCase):
    def observation(self, **overrides):
        values = {
            "provider": "Invented AI",
            "window_end": datetime(2030, 1, 1, 10, 5, tzinfo=UTC),
            "upstream_total": Decimal("12"),
            "ledger_total": Decimal("5"),
            "publication_grace": timedelta(minutes=10),
            "upstream_as_of": datetime(2030, 1, 1, 10, 5, tzinfo=UTC),
        }
        values.update(overrides)
        return UsageObservation(**values)

    def test_direct_upstream_use_absent_from_ledger_is_suspected_after_grace(self):
        result = reconcile(self.observation(), evaluated_at=datetime(2030, 1, 1, 10, 15, tzinfo=UTC))
        self.assertEqual(SUSPECTED_DIRECT_USE, result.status)
        self.assertEqual(Decimal("7"), result.unexplained_total)

    def test_clock_boundary_waits_until_publication_window_closes(self):
        before = reconcile(self.observation(), evaluated_at=datetime(2030, 1, 1, 10, 14, 59, tzinfo=UTC))
        at = reconcile(self.observation(), evaluated_at=datetime(2030, 1, 1, 10, 15, tzinfo=UTC))
        self.assertEqual(OBSERVATION_PENDING, before.status)
        self.assertEqual(SUSPECTED_DIRECT_USE, at.status)

    def test_retries_provider_correction_and_other_authorized_client_avoid_false_positive(self):
        observation = self.observation(
            upstream_total=Decimal("14"),
            ledger_total=Decimal("8"),
            retries_or_adjustments=Decimal("2"),
            authorized_other_clients=Decimal("4"),
            authorized_other_clients_source="invented approved-client register",
        )
        result = reconcile(observation, evaluated_at=datetime(2030, 1, 1, 10, 20, tzinfo=UTC))
        self.assertEqual(RECONCILED, result.status)
        self.assertEqual(Decimal("0"), result.unexplained_total)

    def test_missing_stale_or_unattributable_upstream_data_is_not_zero_use(self):
        evaluated = datetime(2030, 1, 1, 10, 20, tzinfo=UTC)
        cases = [
            self.observation(upstream_total=None),
            self.observation(attribution_available=False),
            self.observation(upstream_as_of=datetime(2030, 1, 1, 10, 4, tzinfo=UTC)),
        ]
        for case in cases:
            with self.subTest(case=case):
                result = reconcile(case, evaluated_at=evaluated)
                self.assertEqual(TELEMETRY_UNAVAILABLE, result.status)
                self.assertIsNone(result.unexplained_total)

    def test_upstream_below_ledger_or_unnamed_other_client_is_not_reconciled(self):
        evaluated = datetime(2030, 1, 1, 10, 20, tzinfo=UTC)
        cases = [
            self.observation(upstream_total=Decimal("4"), ledger_total=Decimal("5")),
            self.observation(authorized_other_clients=Decimal("2")),
        ]
        for case in cases:
            with self.subTest(case=case):
                result = reconcile(case, evaluated_at=evaluated)
                self.assertEqual(TELEMETRY_UNAVAILABLE, result.status)
                self.assertIsNone(result.unexplained_total)

    def test_hard_ceiling_rejects_but_soft_alert_continues_spend(self):
        hard = apply_spend_control(control="hard_ceiling", spent=Decimal("9"),
                                   request_cost=Decimal("2"), threshold=Decimal("10"))
        soft = apply_spend_control(control="soft_alert", spent=Decimal("9"),
                                   request_cost=Decimal("2"), threshold=Decimal("10"))
        self.assertFalse(hard.accepted)
        self.assertTrue(hard.alert)
        self.assertTrue(soft.accepted)
        self.assertTrue(soft.alert)

    def test_alerts_are_deduplicated_by_source_kind_and_window(self):
        event = {"source": "Invented AI", "kind": "spend", "window": "2030-01"}
        other = {"source": "Invented Git", "kind": "token", "window": "2030-01"}
        self.assertEqual([event, other], deduplicate_alerts([event, dict(event), other]))

    def test_revocation_is_scoped_and_unrelated_identity_keeps_working(self):
        registry = MockCredentialRegistry(["invented-production", "invented-recovery"])
        registry.revoke("invented-production")
        self.assertFalse(registry.can_authenticate("invented-production"))
        self.assertTrue(registry.can_authenticate("invented-recovery"))


if __name__ == "__main__":
    unittest.main()

