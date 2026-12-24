import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from database import Database
from core.cost_monitor.adapters import SourceError
from core.cost_monitor.adapters import BigQueryActuals, MAX_BYTES
from core.cost_monitor.collector import CostCollector
from core.cost_monitor.store import CostStore


class Actuals:
    def query(self, today):
        return ([
            {"invoice_month": "202612", "usage_date": "2026-12-01", "service": "Run", "currency": "USD",
             "gross_cost": "3.00", "credits": "-1.00"},
            {"invoice_month": "202612", "usage_date": "2026-12-02", "service": "Build", "currency": "USD",
             "gross_cost": "4.00", "credits": "-0.50"},
            {"invoice_month": "202612", "usage_date": "2026-12-03", "service": "Run", "currency": "USD",
             "gross_cost": "1.00", "credits": "0"},
        ], 2_200_398)


class Budget:
    def read(self):
        return {"name": "Monthly budget", "amount": "40", "currency": "USD", "scope": {"projects": ["safe"]}}


class FailingActuals:
    def query(self, today):
        raise SourceError("permission_denied", "The restricted view cannot be read.")


class CloudCostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "dieter.db")
        self.store = CostStore(self.db)
        self.now = lambda: datetime(2026, 12, 4, 12, tzinfo=timezone.utc)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        self.temp.cleanup()

    def test_collects_exact_net_credits_budget_forecast_and_query_evidence(self):
        result = CostCollector(self.store, Actuals(), Budget(), self.now).collect(7)
        self.assertEqual((result["gross_cost"], result["credits"], result["net_cost"]), ("8.00", "-1.50", "6.50"))
        self.assertEqual(result["budget"]["remaining"], "33.50")
        self.assertEqual(result["query_bytes"], 2_200_398)
        self.assertIsNotNone(result["estimate"])
        self.assertEqual(sum(float(s["net_cost"]) for s in result["services"]), 6.5)

    def test_failure_keeps_last_good_snapshot_and_is_owner_scoped(self):
        CostCollector(self.store, Actuals(), Budget(), self.now).collect(7)
        CostCollector(self.store, FailingActuals(), Budget(), self.now).collect(7)
        current = self.store.current(7)
        self.assertEqual(current["snapshot"]["net_cost"], "6.50")
        self.assertEqual(current["latest_attempt"]["status"], "permission_denied")
        self.assertIsNone(self.store.current(8)["snapshot"])

    def test_no_rows_are_real_zero_not_an_invented_unavailable_value(self):
        class Empty:
            def query(self, today): return [], 0
        result = CostCollector(self.store, Empty(), Budget(), self.now).collect(7)
        self.assertEqual(result["net_cost"], "0")
        self.assertEqual(result["source_status"], "current")

    def test_view_marks_old_success_stale_without_hiding_it(self):
        CostCollector(self.store, Actuals(), Budget(), self.now).collect(7)
        view = self.store.view(7, self.now().timestamp() + 49 * 3600)
        self.assertEqual(view["snapshot"]["freshness"], "stale")
        self.assertEqual(view["snapshot"]["net_cost"], "6.50")

    @mock.patch("core.cost_monitor.adapters._request")
    def test_bigquery_query_is_current_month_parameterized_and_bounded(self, request):
        request.return_value = {"jobComplete": True, "totalBytesProcessed": "2200398",
                                "schema": {"fields": []}, "rows": []}
        rows, size = BigQueryActuals("project", "project.views.costs").query(self.now().date())
        body = request.call_args.args[2]
        self.assertEqual(body["maximumBytesBilled"], str(MAX_BYTES))
        self.assertEqual(body["queryParameters"][0]["parameterValue"]["value"], "202612")
        self.assertNotIn("SELECT *", body["query"])
        self.assertEqual((rows, size), ([], 2_200_398))

    def test_now_card_has_honest_unavailable_and_delayed_labels(self):
        template = (Path(__file__).parents[1] / "apps/issues/templates/studio_now.html").read_text()
        self.assertIn("Cost data unavailable", template)
        self.assertIn("Estimated at current daily pace", template)
        self.assertIn("data_latency_label", template)


if __name__ == "__main__":
    unittest.main()
