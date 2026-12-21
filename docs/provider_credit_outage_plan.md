# Provider credit outage plan (Studio #322)

1. **Classify at the shared edge.** Recognize only explicit provider billing or exhausted-credit rejections. Keep
   rate limits, personal allowances, global limits, timeouts, and credential failures on their existing paths.
2. **Protect the cook and their allowance.** Return the reserved personal request for a definite pre-work rejection
   and raise one friendly message that manual Kitchen features remain available. Do not refund ambiguous failures.
3. **Treat repeated failures as one incident.** Persist one active incident per provider and post one actionable
   owner notification linking to the existing member/usage management page. Never expose provider response data.
4. **Recover from normal traffic.** The first later successful provider call closes the incident and notification;
   there is no balance API, polling, live depletion test, auto-reload, provider switch, or extra paid probe.

The shared helper is reusable by any provider adapter: reserve with `check()`, pass explicit rejections to
`provider_rejected()`, and call `record()` after success.
