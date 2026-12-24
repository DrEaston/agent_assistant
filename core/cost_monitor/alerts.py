from decimal import Decimal
from statistics import median


ALIAS = "google-cloud"
URL = "/apps/issues/now#cloud-costs"
THRESHOLDS = (50, 75, 90, 100)


def _decimal(value):
    return Decimal(str(value or "0"))


def _key(month, kind, identity):
    return f"cloud-cost:{ALIAS}:{month}:{kind}:{identity}"


def _services(snapshot):
    names = [row.get("service") for row in snapshot.get("services", [])[:3] if row.get("service")]
    return ", ".join(names)


def _post(notify, user_id, key, title, body):
    notify.post(user_id, "studio", key, title, url=URL, body=body,
                kind="cloud_cost", push=True, owner="curtis")


def evaluate_cost_alerts(store, notify, user_id, now=None):
    """Reconcile cost conditions with For you; repeated runs update stable keys."""
    view = store.view(user_id, now)
    current = view.get("snapshot")
    if not current:
        return []
    month = current.get("invoice_month") or "unknown"
    currency = current.get("currency") or ""
    emitted = []

    if current.get("freshness") == "stale":
        key = _key(month, "stale", "48h")
        _post(notify, user_id, key, "Google Cloud cost data is stale",
              f"The last successful refresh is {current.get('age_hours', 0)} hours old. "
              "Check the billing export and Google Cloud Billing before relying on the totals.")
        emitted.append(key)
        return emitted
    else:
        notify.done(user_id, _key(month, "stale", "48h"))

    history = [row for row in store.successful(user_id, 2)
               if row.get("invoice_month") == month]
    previous = history[1] if len(history) > 1 else None
    actual = _decimal(current.get("net_cost"))
    budget = _decimal((current.get("budget") or {}).get("amount"))
    prior_actual = _decimal(previous.get("net_cost")) if previous else Decimal("0")
    if budget > 0:
        for threshold in THRESHOLDS:
            boundary = budget * Decimal(threshold) / Decimal("100")
            if actual >= boundary and prior_actual < boundary:
                key = _key(month, "budget", str(threshold))
                _post(notify, user_id, key, f"Google Cloud cost crossed {threshold}% of budget",
                      f"Month-to-date net cost is {currency} {actual} against the {currency} {budget} budget. "
                      "Check Google Cloud Billing for the same observed-through window.")
                emitted.append(key)
        estimate = current.get("estimate")
        prior_estimate = previous.get("estimate") if previous else None
        if (estimate is not None and _decimal(estimate) >= budget
                and (prior_estimate is None or _decimal(prior_estimate) < budget)):
            key = _key(month, "forecast", "100")
            _post(notify, user_id, key, "Google Cloud forecast crossed the monthly budget",
                  f"The current daily pace estimates {currency} {estimate} by month end versus a "
                  f"{currency} {budget} budget. Check Google Cloud Billing; this is a Dieter estimate.")
            emitted.append(key)

    complete = [(row.get("date"), _decimal(row.get("net_cost")))
                for row in current.get("daily", []) if not row.get("partial")]
    if len(complete) >= 2:
        day, amount = complete[-1]
        baseline = Decimal(str(median([value for _, value in complete[-8:-1]])))
        if baseline > 0 and amount >= baseline * 2 and amount - baseline >= Decimal("2"):
            key = _key(month, "daily-spike", day)
            drivers = _services(current)
            detail = f" Leading services this month: {drivers}." if drivers else ""
            _post(notify, user_id, key, f"Google Cloud daily cost increased on {day}",
                  f"The complete-day net cost was {currency} {amount}, versus a recent median of "
                  f"{currency} {baseline}.{detail} Check Google Cloud Billing for that day.")
            emitted.append(key)
    return emitted
