"""Validation and conservative calculations for usage readings."""

import math
import time

from .store import UsageStore

PERIODS = {"rolling", "weekly", "credits"}
AVAILABILITY = {"current", "unavailable"}
SOURCES = {"manual_web", "manual_cli"}
STALE_AFTER = {"rolling": 6 * 3600, "weekly": 24 * 3600, "credits": 24 * 3600}


class InvalidSnapshot(ValueError):
    pass


def _text(value, name, length=100):
    value = " ".join(str(value or "").split())
    if not value or len(value) > length:
        raise InvalidSnapshot(f"{name} is required and must be at most {length} characters.")
    return value


def _number(value, name, low=None, high=None):
    if value is None:
        return None
    if isinstance(value, bool):
        raise InvalidSnapshot(f"{name} must be a number.")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidSnapshot(f"{name} must be a number.") from exc
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise InvalidSnapshot(f"{name} is out of range.")
    return value


class UsageMonitor:
    def __init__(self, db, clock=time.time, notifier=None):
        self.store, self.clock, self.notifier = UsageStore(db), clock, notifier

    def record_snapshot(self, user_id, snapshot):
        now = self.clock()
        reading = self._validate(snapshot, now)
        user_id = int(user_id)
        previous = self.store.history(user_id, reading["provider"], reading["product_pool"],
                                      reading["period_kind"], limit=1)
        saved = self.store.add(user_id, reading, now)
        result = self._decorate(saved, now, previous[0] if previous else None)
        self._warn(user_id, result, previous[0] if previous else None, now)
        return result

    def history(self, user_id, provider, product_pool=None, period_kind=None, limit=100):
        if not 1 <= int(limit) <= 500:
            raise InvalidSnapshot("limit must be between 1 and 500.")
        rows = self.store.history(int(user_id), _text(provider, "provider"), product_pool, period_kind, int(limit))
        return self._with_comparisons(rows, self.clock())

    def current(self, user_id, provider):
        rows = self.store.history(int(user_id), _text(provider, "provider"), limit=500)
        latest = {}
        for row in rows:
            latest.setdefault((row["product_pool"], row["period_kind"]), row)
        return self._with_comparisons(list(latest.values()), self.clock(), full_history=rows)

    def configure_warnings(self, user_id, provider, period_kind, settings):
        provider = _text(provider, "provider", 50).lower()
        if period_kind not in PERIODS:
            raise InvalidSnapshot("period_kind must be rolling, weekly or credits.")
        if not isinstance(settings, dict) or not settings:
            raise InvalidSnapshot("warning settings must contain at least one threshold.")
        clean = {}
        for threshold, enabled in settings.items():
            try:
                threshold = int(threshold)
            except (TypeError, ValueError) as exc:
                raise InvalidSnapshot("warning thresholds must be whole percentages.") from exc
            if threshold < 1 or threshold > 100 or not isinstance(enabled, bool):
                raise InvalidSnapshot("warning thresholds must be 1-100 and enabled must be true or false.")
            clean[threshold] = enabled
        return self.store.configure_warnings(int(user_id), provider, period_kind, clean)

    def _warn(self, user_id, reading, previous, now):
        """Post each enabled allowance threshold once in a reset window."""
        if (self.notifier is None or reading["period_kind"] == "credits"
                or reading["freshness"] != "current" or reading["availability"] != "current"
                or not previous or previous["window_identity"] != reading["window_identity"]):
            return
        before, after = previous.get("remaining_percent"), reading.get("remaining_percent")
        if before is None or after is None or after >= before:
            return
        configured = self.store.warning_settings(user_id, reading["provider"])
        for threshold in (50, 25, 10):
            if not configured.get((reading["period_kind"], threshold), True):
                continue
            if before > threshold >= after:
                key = (f"usage:{reading['provider']}:{reading['period_kind']}:"
                       f"{reading['window_identity']}:{threshold}")
                posted = self.notifier.post(
                    user_id, "assistant", key,
                    f"{reading['product_pool']} is at {after:g}%",
                    url="/apps/assistant/usage",
                    body=f"It crossed your {threshold}% {reading['period_kind']} warning.",
                    kind="usage_warning", push=True,
                )
                if posted is not None:
                    self.store.warning_sent(user_id, reading, threshold, now)

    def _validate(self, raw, now):
        if not isinstance(raw, dict):
            raise InvalidSnapshot("snapshot must be an object.")
        provider = _text(raw.get("provider"), "provider", 50).lower()
        source = raw.get("source_kind")
        if source not in SOURCES:
            raise InvalidSnapshot("source_kind must be manual_web or manual_cli.")
        period = raw.get("period_kind")
        if period not in PERIODS:
            raise InvalidSnapshot("period_kind must be rolling, weekly or credits.")
        availability = raw.get("availability", "current")
        if availability not in AVAILABILITY:
            raise InvalidSnapshot("availability must be current or unavailable.")
        observed = _number(raw.get("observed_at", now), "observed_at", 0)
        if observed > now + 300:
            raise InvalidSnapshot("observed_at cannot be in the future.")
        remaining = _number(raw.get("remaining_percent"), "remaining_percent", 0, 100)
        balance = _number(raw.get("credit_balance"), "credit_balance", 0)
        reset = _number(raw.get("reset_at"), "reset_at", 0)
        reason = " ".join(str(raw.get("unavailable_reason") or "").split())[:300]
        if availability == "unavailable" and not reason:
            raise InvalidSnapshot("unavailable readings need a reason.")
        if period == "credits":
            if remaining is not None or reset is not None:
                raise InvalidSnapshot("credits cannot contain an allowance percentage or reset time.")
            unit = _text(raw.get("credit_unit"), "credit_unit", 30) if balance is not None else None
        else:
            if balance is not None or raw.get("credit_unit") is not None:
                raise InvalidSnapshot("allowance readings cannot contain a credit balance.")
            unit = None
        if availability == "current" and (balance if period == "credits" else remaining) is None:
            raise InvalidSnapshot("a current reading needs its displayed value.")
        pool = _text(raw.get("product_pool"), "product_pool", 100)
        identity = f"reset:{reset:.3f}" if reset is not None else f"open:{period}"
        normalized = {"schema_version": 1, "provider": provider, "source_kind": source,
                      "product_pool": pool, "period_kind": period, "remaining_percent": remaining,
                      "reset_at": reset, "credit_balance": balance, "credit_unit": unit,
                      "availability": availability, "unavailable_reason": reason, "observed_at": observed}
        return dict(normalized, window_identity=identity, payload=normalized)

    def _with_comparisons(self, rows, now, full_history=None):
        history = full_history or rows
        decorated = []
        for row in rows:
            previous = next((old for old in history if old["id"] != row["id"]
                             and old["product_pool"] == row["product_pool"]
                             and old["period_kind"] == row["period_kind"]
                             and old["observed_at"] < row["observed_at"]), None)
            decorated.append(self._decorate(row, now, previous))
        return decorated

    def _decorate(self, row, now, previous=None):
        item = dict(row)
        age = max(0, now - item["observed_at"])
        item["freshness"] = "unavailable" if item["availability"] == "unavailable" else (
            "stale" if age > STALE_AFTER[item["period_kind"]] else "current")
        item["age_seconds"] = age
        item["reset_detected"] = bool(previous and previous["window_identity"] != item["window_identity"])
        item["change"] = None
        item["projection"] = None
        field = "credit_balance" if item["period_kind"] == "credits" else "remaining_percent"
        if previous and previous["window_identity"] == item["window_identity"]:
            before, after = previous[field], item[field]
            if before is not None and after is not None:
                item["change"] = after - before
                elapsed = item["observed_at"] - previous["observed_at"]
                if (item["freshness"] == "current" and item["availability"] == "current"
                        and elapsed > 0 and after < before and after > 0):
                    rate = (before - after) / elapsed
                    exhaustion = item["observed_at"] + after / rate
                    item["projection"] = {"kind": "estimate", "exhaustion_at": exhaustion,
                                          "earliest_at": item["observed_at"] + after / (rate * 1.25),
                                          "latest_at": item["observed_at"] + after / (rate * .75)}
        return item
