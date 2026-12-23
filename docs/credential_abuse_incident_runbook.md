# Synthetic credential-abuse tabletop and incident runbook

Studio #360, phase 4. This exercise is offline. Use only invented identities, totals, timestamps, and alert events.
Never paste a credential, call a provider, read an environment secret, make a paid probe, or revoke a live identity
while running it.

## Tabletop

At 10:00 UTC, an invented production API key is copied and used directly at its fictional issuer while Dieter is
unavailable. The fixture has a five-minute usage window and a ten-minute provider publication grace period.

1. At 10:01, apply the fixture's control. A hard-ceiling variant rejects a request that would cross its threshold;
   a soft-alert variant records an alert but accepts the same request; an unsupported variant accepts it silently.
2. At 10:05, record invented upstream and Dieter-ledger totals. Do not classify the difference yet.
3. Before 10:15, classification is `observation_pending`. At or after 10:15, subtract documented retries,
   corrections, and authorized non-Dieter clients only when the client and amount come from a named approved-client
   register and scoped telemetry. A positive remainder is `suspected_direct_use`.
4. If an upstream total is missing, stale, or cannot be attributed at the required scope, classification is
   `telemetry_unavailable`, never zero use.
5. Add fictional email, push, and audit events at their modeled arrival times and deduplicate them by source, kind,
   and observation window. Record “unknown” when the provider publishes no alert-latency promise.
6. Revoke only `invented-production` in the mock registry. Confirm it can no longer authenticate and that
   `invented-recovery` still can. Replace the dependency only in a mock configuration.
7. Record time to observe, alert, contain, revoke, and recover; maximum accepted overage; gaps; false-positive
   causes; and residual risk for the hard, soft-only, and unsupported variants.

The automated fixture is `tests/test_credential_abuse.py`. It covers direct upstream use, retries and adjustments,
publication boundaries, missing/stale data, unavailable attribution, authorized-client false positives, alert
deduplication, hard rejection, soft-alert continuation, scoped revocation, and an unrelated identity continuing to
operate.

## Real incident runbook

This is a response checklist, not authorization to alter an account. A likely active exposure is handled privately
and promptly by the credential/account owner.

1. **Declare and bound.** Record the issuer, credential class, affected environment and service, first/last suspected
   time, and evidence location without copying the secret. Preserve relevant sanitized timestamps and identifiers.
2. **Contain at the issuer.** The authorized owner disables the specific credential first where the provider permits
   reversible disablement, then permanently deletes it after its identity and dependencies are confirmed. Otherwise,
   revoke the narrow, confirmed credential. Removing it from Dieter or Secret Manager alone is insufficient. If the
   scope is uncertain, stop and escalate rather than deleting broader identities.
3. **Verify without a paid probe.** Confirm disabled/revoked state through provider metadata, audit evidence, or the
   documented control plane. Do not send a real API request with the suspect value.
4. **Check independent signals and persistence.** Review provider usage/cost, security or audit events, hard-limit
   state, alert delivery, and GitHub secret alerts for the bounded interval. List keys, members, service accounts,
   tokens, role changes, and other durable access created or changed during that window; disable and then revoke any
   unauthorized additions through the owning provider's approved incident process. Mark missing or delayed feeds as
   telemetry gaps and do not close the incident while persistence is unaccounted for.
5. **Recover narrowly.** Create a replacement only with owner approval, minimum scope, an explicit limit where
   supported, independent alerting, and a recorded revocation owner. Update dependent configuration through its
   normal protected workflow; verify unrelated identities were not disturbed.
6. **Reconcile.** After the provider's observation window, compare scoped upstream usage with Dieter's ledger and
   known authorized clients. Keep corrections and attribution limits visible. Report the maximum credible exposure,
   not only the observed difference.
7. **Close and learn.** Record containment and recovery times, root exposure path, affected data/resources, residual
   risk, false positives, and separate approved follow-ups. Rotate other co-located secrets only when their exposure
   is plausible and an owner authorizes it.

For OpenAI, Anthropic, Google Cloud, and GitHub control-specific evidence and limitations, use
`docs/credential_abuse_provider_research.md`. This provider-neutral model can be reused for another credential class
by supplying only sanitized control type, publication grace, scoped totals, alert events, and invented revocation
identities.
