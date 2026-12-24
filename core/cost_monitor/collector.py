import calendar
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from .adapters import BigQueryActuals, BudgetSource, SourceError
from .store import CostStore


def _money(value):
    return format(Decimal(str(value or "0")), "f")


class CostCollector:
    def __init__(self, store, actuals=None, budgets=None, now=None):
        self.store = store
        self.actuals = actuals or BigQueryActuals()
        self.budgets = budgets or BudgetSource()
        self.now = now or (lambda: datetime.now(timezone.utc))

    def collect(self, user_id):
        started = self.now()
        try:
            rows, query_bytes = self.actuals.query(started.date())
            budget = self.budgets.read()
            payload = self._normalize(rows, budget, query_bytes, started)
            self.store.save(user_id, "current", payload, started.timestamp())
            return payload
        except SourceError as exc:
            payload = {"source_status": exc.status, "message": str(exc), "observed_through": ""}
            self.store.save(user_id, exc.status, payload, started.timestamp())
            return payload

    @staticmethod
    def _normalize(rows, budget, query_bytes, collected):
        daily, services = defaultdict(Decimal), defaultdict(Decimal)
        gross = credits = Decimal("0")
        currencies, invoice_months = set(), set()
        for row in rows:
            row_gross, row_credits = Decimal(row["gross_cost"] or "0"), Decimal(row["credits"] or "0")
            net = row_gross + row_credits
            daily[str(row["usage_date"])] += net
            services[str(row.get("service") or "Uncategorized")] += net
            gross += row_gross
            credits += row_credits
            currencies.add(str(row.get("currency") or ""))
            invoice_months.add(str(row.get("invoice_month") or ""))
        if len(currencies) > 1 or len(invoice_months) > 1:
            raise SourceError("source_error", "The billing result mixed currencies or invoice months.")
        currency = next(iter(currencies), budget.get("currency", ""))
        if budget.get("currency") and currency != budget["currency"]:
            raise SourceError("source_error", "The budget and actual costs use different currencies.")
        net, amount = gross + credits, Decimal(budget["amount"])
        complete_days = [v for day, v in daily.items() if day < collected.date().isoformat()]
        estimate = None
        if len(complete_days) >= 2:
            elapsed = max(1, collected.day - 1)
            estimate = net / elapsed * calendar.monthrange(collected.year, collected.month)[1]
        return {"source_status": "current", "currency": currency,
                "invoice_month": next(iter(invoice_months), collected.strftime("%Y%m")),
                "time_zone": "America/Phoenix", "gross_cost": _money(gross), "credits": _money(credits),
                "net_cost": _money(net), "budget": dict(budget, remaining=_money(amount - net)),
                "estimate": _money(estimate) if estimate is not None else None,
                "estimate_complete_days": len(complete_days),
                "daily": [{"date": day, "net_cost": _money(value), "partial": day >= collected.date().isoformat()}
                          for day, value in sorted(daily.items())],
                "services": [{"service": name, "net_cost": _money(value)}
                             for name, value in sorted(services.items(), key=lambda item: item[1], reverse=True)],
                "query_bytes": query_bytes, "observed_through": max(daily, default=""),
                "collected_at_iso": collected.isoformat(), "data_latency_label": "Billing data may be delayed"}


def collect_if_due(db, user_id, now=None):
    """Called by the hourly clock, but runs at most daily and never disrupts Now."""
    now = float(now if now is not None else time.time())
    store = CostStore(db)
    jitter = (int(user_id) * 1543) % 3600
    if now - store.last_attempt_at(user_id) < 86400 + jitter:
        return None
    return CostCollector(store).collect(user_id)
