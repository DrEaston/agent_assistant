"""Validation and conservative calculations for usage readings."""

import math
import time

from .store import UsageStore
from .capabilities import CAPABILITIES, provider_capabilities

PERIODS = {"rolling", "daily", "weekly", "monthly", "credits"}
USAGE_KINDS = {"allowance", "purchased_credits", "credit_spend", "api_spend"}
AVAILABILITY = {"current", "unavailable"}
SOURCES = {"manual_web", "manual_quick", "manual_cli", "connector_agent", "codex_session_log",
           "claude_statusline", "claude_oauth_usage"}
WINDOW_SECONDS = {"rolling": 5 * 3600, "daily": 24 * 3600, "weekly": 7 * 24 * 3600}
BUILD_RUNNERS = {"codex_local", "claude_local", "claude_cloud"}
BUILD_AVAILABILITY = {"current", "unavailable"}
BUILD_SOURCES = {"codex_app_server", "claude_runner", "runner_unavailable"}


class InvalidSnapshot(ValueError):
    pass


CLAUDE_FRESH_SECONDS = 2 * 3600


def _pool_label(provider, product, usage_kind, label):
    """Retire the old per-client labels for Anthropic's shared plan (Studio #216)."""
    if provider == "anthropic" and product in {"claude_chat", "claude_code"} \
            and usage_kind == "allowance":
        return "Claude plan"
    return label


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
        candidates = self.store.history(user_id, reading["provider"], reading["product_pool"],
                                        reading["period_kind"], limit=100)
        previous = [row for row in candidates if row["product"] == reading["product"]
                    and row["usage_kind"] == reading["usage_kind"]][:1]
        saved = self.store.add(user_id, reading, now)
        result = self._decorate(saved, now, previous[0] if previous else None)
        self._warn(user_id, result, previous[0] if previous else None, now)
        if reading["availability"] == "current":
            try:  # a meter that went quiet and has now reported clears its alert (Studio #216)
                from .records import UsageRecords
                UsageRecords(self.store.db, clock=self.clock).reading_arrived(
                    user_id, reading["provider"], reading["source_kind"], self.notifier)
            except Exception as exc:
                print(f"Warning: the silent-meter alert could not be cleared: {type(exc).__name__}")
        return result

    def record_refresh_failure(self, user_id, provider, source_kind, reason):
        """A usage refresh failed: keep the reason (short, no provider text) and leave the last good reading alone."""
        provider = _text(provider, "provider", 50).lower()
        if provider not in CAPABILITIES or source_kind not in SOURCES:
            raise InvalidSnapshot("source_kind is not supported.")
        reason = " ".join(str(reason or "").split())[:200] or "refresh failed"
        self.store.note_failed_attempt(int(user_id), provider, source_kind, reason, self.clock())

    def claude_code_status(self, user_id):
        """What Assistant says about the Claude Code reading: its age and, when it is old, why (Studio #213)."""
        now = self.clock()
        rows = [r for r in self.current(user_id, "anthropic") if r["product"] == "claude_code"
                and r["usage_kind"] == "allowance" and r.get("remaining_percent") is not None]
        newest = max((r["observed_at"] for r in rows), default=None)
        source = next((s for s in self.store.sources(int(user_id), "anthropic")
                       if s["source_kind"] == "claude_oauth_usage"), None)
        age = None if newest is None else max(0, now - newest)
        fresh = age is not None and age <= CLAUDE_FRESH_SECONDS
        reason = ""
        if not fresh:
            if source and source["unavailable_reason"]:
                reason = source["unavailable_reason"]
            elif newest is None:
                reason = "No Claude Code reading has arrived yet."
            else:
                reason = "No new reading has arrived; the refresh on the PC may not be running."
        return {"fresh": fresh, "age_seconds": age, "last_reading_at": newest,
                "last_attempt_at": source["last_attempt"] if source else None, "reason": reason}

    def record_build_usage(self, user_id, build_id, payload):
        """Validate and upsert one session's cumulative token counters."""
        if not isinstance(payload, dict):
            raise InvalidSnapshot("build usage must be an object.")
        allowed = {"provider", "runner", "session_id", "model", "started_at", "ended_at",
                   "duration_seconds", "outcome", "input_tokens", "cached_input_tokens",
                   "cache_write_tokens", "output_tokens", "reasoning_tokens", "source_kind",
                   "availability", "unavailable_reason"}
        extra = set(payload) - allowed
        if extra:
            raise InvalidSnapshot(f"unsupported build usage field: {sorted(extra)[0]}.")
        availability = payload.get("availability", "current")
        if availability not in BUILD_AVAILABILITY:
            raise InvalidSnapshot("availability is not supported.")
        runner = _text(payload.get("runner"), "runner", 30).lower()
        if runner not in BUILD_RUNNERS:
            raise InvalidSnapshot("runner is not supported.")
        source_kind = _text(payload.get("source_kind"), "source_kind", 40).lower()
        if source_kind not in BUILD_SOURCES:
            raise InvalidSnapshot("source_kind is not supported.")
        counts = {}
        for name in ("input_tokens", "cached_input_tokens", "cache_write_tokens",
                     "output_tokens", "reasoning_tokens"):
            value = payload.get(name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise InvalidSnapshot(f"{name} must be a non-negative whole number.")
            counts[name] = value
        reason = " ".join(str(payload.get("unavailable_reason") or "").split())
        if len(reason) > 200 or (availability == "unavailable" and not reason):
            raise InvalidSnapshot("unavailable_reason is required and must be at most 200 characters.")

        def optional_text(name, length):
            value = payload.get(name)
            if value is None or value == "":
                return None
            return _text(value, name, length)

        reading = dict(
            provider=_text(payload.get("provider"), "provider", 30).lower(), runner=runner,
            session_id=optional_text("session_id", 160) or "", model=optional_text("model", 100),
            outcome=optional_text("outcome", 40), source_kind=source_kind,
            availability=availability, unavailable_reason=reason, **counts,
        )
        for name in ("started_at", "ended_at", "duration_seconds"):
            reading[name] = _number(payload.get(name), name, low=0)
        if reading["started_at"] is not None and reading["ended_at"] is not None \
                and reading["ended_at"] < reading["started_at"]:
            raise InvalidSnapshot("ended_at cannot be before started_at.")
        return self.store.upsert_build_usage(int(user_id), int(build_id), reading, self.clock())

    def build_usage(self, user_id, build_id):
        return self.store.build_usage(int(user_id), int(build_id))

    def history(self, user_id, provider, product_pool=None, period_kind=None, limit=100):
        if not 1 <= int(limit) <= 500:
            raise InvalidSnapshot("limit must be between 1 and 500.")
        rows = self.store.history(int(user_id), _text(provider, "provider"), product_pool, period_kind, int(limit))
        return self._with_comparisons(rows, self.clock())

    def current(self, user_id, provider):
        rows = self.store.history(int(user_id), _text(provider, "provider"), limit=500)
        latest = {}
        for row in rows:
            latest.setdefault((row["product"], row["usage_kind"], row["product_pool"], row["period_kind"]), row)
        return self._with_comparisons(list(latest.values()), self.clock(), full_history=rows)

    def capabilities(self, provider=None):
        return provider_capabilities(provider)

    def provider_summary(self, user_id, provider):
        """Return the tightest fresh allowance without mixing unrelated values."""
        rows = self.current(user_id, provider)
        allowances = [row for row in rows if row["usage_kind"] == "allowance"
                      and row["freshness"] == "current" and row["remaining_percent"] is not None]
        tightest = min(allowances, key=lambda row: row["remaining_percent"], default=None)
        return {"provider": provider.lower(), "tightest_allowance": tightest,
                "readings": rows, "capabilities": provider_capabilities(provider.lower())}

    def configure_warnings(self, user_id, provider, period_kind, settings,
                           product="shared_agent_pool", product_pool="*", usage_kind="allowance"):
        provider = _text(provider, "provider", 50).lower()
        if period_kind not in PERIODS:
            raise InvalidSnapshot("period_kind is not supported.")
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
        product = _text(product, "product", 50).lower()
        pool = product_pool if product_pool == "*" else _text(product_pool, "product_pool")
        if usage_kind != "allowance":
            raise InvalidSnapshot("warnings are only supported for allowances.")
        return self.store.configure_warnings(int(user_id), provider, period_kind, clean,
                                             product, pool, usage_kind)

    def _warn(self, user_id, reading, previous, now):
        """Post each enabled allowance threshold once in a reset window."""
        if (self.notifier is None or reading["period_kind"] == "credits"
                or reading["freshness"] != "current" or reading["availability"] != "current"
                or not previous or previous["window_identity"] != reading["window_identity"]):
            return
        before, after = previous.get("remaining_percent"), reading.get("remaining_percent")
        if before is None or after is None or after >= before:
            return
        configured = self.store.warning_settings(user_id, reading["provider"], reading["product"],
                                                 reading["product_pool"], reading["usage_kind"])
        for threshold in (50, 25, 10):
            if not configured.get((reading["period_kind"], threshold), True):
                continue
            if before > threshold >= after:
                key = (f"usage:{reading['provider']}:{reading['product']}:{reading['product_pool']}:"
                       f"{reading['usage_kind']}:{reading['period_kind']}:"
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
        if provider not in CAPABILITIES:
            raise InvalidSnapshot("provider is not supported.")
        source = raw.get("source_kind")
        if source not in SOURCES:
            raise InvalidSnapshot("source_kind is not supported.")
        period = raw.get("period_kind")
        if period not in PERIODS:
            raise InvalidSnapshot("period_kind is not supported.")
        product = _text(raw.get("product", "shared_agent_pool" if provider == "openai" else ""),
                        "product", 50).lower()
        usage_kind = raw.get("usage_kind") or ("purchased_credits" if period == "credits" else "allowance")
        if usage_kind not in USAGE_KINDS:
            raise InvalidSnapshot("usage_kind is not supported.")
        capability = CAPABILITIES[provider]["products"].get(product)
        if not capability or usage_kind not in capability["usage_kinds"] or period not in capability["periods"]:
            raise InvalidSnapshot("product, usage kind and period are not supported together.")
        availability = raw.get("availability", "current")
        if availability not in AVAILABILITY:
            raise InvalidSnapshot("availability must be current or unavailable.")
        observed = _number(raw.get("observed_at", now), "observed_at", 0)
        if observed > now + 300:
            raise InvalidSnapshot("observed_at cannot be in the future.")
        remaining = _number(raw.get("remaining_percent"), "remaining_percent", 0, 100)
        balance = _number(raw.get("credit_balance"), "credit_balance", 0)
        spend = _number(raw.get("spend_amount"), "spend_amount", 0)
        reset = _number(raw.get("reset_at"), "reset_at", 0)
        weekly_reset = _number(raw.get("weekly_reset_at"), "weekly_reset_at", 0)
        reason = " ".join(str(raw.get("unavailable_reason") or "").split())[:300]
        if availability == "unavailable" and not reason:
            raise InvalidSnapshot("unavailable readings need a reason.")
        currency = None
        if usage_kind == "purchased_credits":
            if remaining is not None or reset is not None:
                raise InvalidSnapshot("credits cannot contain an allowance percentage or reset time.")
            unit = _text(raw.get("credit_unit"), "credit_unit", 30) if balance is not None else None
            if period != "credits" or spend is not None:
                raise InvalidSnapshot("purchased credits need the credits period and cannot contain API spend.")
        elif usage_kind in {"credit_spend", "api_spend"}:
            if remaining is not None or balance is not None or raw.get("credit_unit") is not None:
                raise InvalidSnapshot("Spending cannot contain allowance or credit balance values.")
            if usage_kind == "api_spend" and reset is not None:
                raise InvalidSnapshot("API spending cannot contain a reset time.")
            currency = _text(raw.get("currency"), "currency", 10).upper() if spend is not None else None
            unit = None
        else:
            if balance is not None or raw.get("credit_unit") is not None:
                raise InvalidSnapshot("allowance readings cannot contain a credit balance.")
            unit = None
        value = balance if usage_kind == "purchased_credits" else spend if usage_kind in {
            "credit_spend", "api_spend"} else remaining
        if availability == "current" and value is None:
            raise InvalidSnapshot("a current reading needs its displayed value.")
        pool = _pool_label(provider, product, usage_kind,
                           _text(raw.get("product_pool"), "product_pool", 100))
        identity = f"reset:{reset:.3f}" if reset is not None else f"open:{period}"
        normalized = {"schema_version": 2, "provider": provider, "source_kind": source,
                      "product": product, "usage_kind": usage_kind, "product_pool": pool,
                      "period_kind": period, "remaining_percent": remaining,
                      "reset_at": reset, "weekly_reset_at": weekly_reset,
                      "credit_balance": balance, "credit_unit": unit,
                      "spend_amount": spend, "currency": currency,
                      "availability": availability, "unavailable_reason": reason, "observed_at": observed}
        return dict(normalized, window_identity=identity, payload=normalized)

    def _with_comparisons(self, rows, now, full_history=None):
        history = full_history or rows
        decorated = []
        for row in rows:
            previous = next((old for old in history if old["id"] != row["id"]
                             and old["product"] == row["product"] and old["usage_kind"] == row["usage_kind"]
                             and old["product_pool"] == row["product_pool"]
                             and old["period_kind"] == row["period_kind"]
                             and old["observed_at"] < row["observed_at"]), None)
            decorated.append(self._decorate(row, now, previous))
        return decorated

    def _decorate(self, row, now, previous=None):
        item = dict(row)
        item["product_pool"] = _pool_label(item["provider"], item["product"], item["usage_kind"],
                                             item["product_pool"])
        age = max(0, now - item["observed_at"])
        stale_after = CAPABILITIES[item["provider"]]["freshness"].get(item["period_kind"], 24 * 3600)
        reset_expired = item.get("reset_at") is not None and item["reset_at"] <= now
        item["freshness"] = "unavailable" if item["availability"] == "unavailable" else (
            "stale" if age > stale_after or reset_expired else "current")
        item["age_seconds"] = age
        item["reset_seconds"] = max(0, item["reset_at"] - now) if item.get("reset_at") else None
        item["pace"] = None
        duration = WINDOW_SECONDS.get(item["period_kind"])
        if (duration and item["freshness"] == "current" and item["usage_kind"] == "allowance"
                and item.get("remaining_percent") is not None and item.get("reset_at") is not None):
            elapsed_percent = max(0, min(100, 100 * (now - (item["reset_at"] - duration)) / duration))
            consumed_percent = 100 - item["remaining_percent"]
            item["pace"] = {"consumed_percent": consumed_percent, "elapsed_percent": elapsed_percent,
                            "difference": consumed_percent - elapsed_percent}
        item["reset_detected"] = bool(previous and previous["window_identity"] != item["window_identity"])
        item["change"] = None
        item["projection"] = None
        field = ("credit_balance" if item["usage_kind"] == "purchased_credits" else
                 "spend_amount" if item["usage_kind"] in {"credit_spend", "api_spend"}
                 else "remaining_percent")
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
