# Credential-abuse safeguard roadmap

Studio #360, phase 5. This roadmap orders the smallest follow-ups by independent exposure reduction, then effort and
cost. It authorizes nothing: every live account, billing, IAM, logging, credential, or infrastructure change belongs
in a separate report after its named decision.

## Order of work

1. **Verify hard boundaries and revocation metadata (free, read-only).** An authorized account owner checks whether
   the configured OpenAI key/project/organization and Anthropic key/workspace/organization have enforced spend
   limits, rate limits, separate attribution, and a known disable/delete path. Record only state, scope, and redacted
   timestamps. This closes the most important evidence gap without changing an account.
2. **Choose and configure provider-enforced containment (account change).** If a hard boundary is absent or too high,
   create one follow-up for explicit project/organization or workspace/organization values, permissions, expected
   overage, rollback, and recovery capacity. OpenAI documents enforced project/organization limits. Anthropic documents workspace and
   organization limiters, but exact behavior must be confirmed for the current organization. Do not substitute an
   email threshold or rate limit for a dollar boundary.
3. **Verify independent alerts and reporting (free, read-only).** Confirm one recipient outside Dieter for provider
   spend/security alerts; confirm usage/cost attribution and its observed publication lag. If alert configuration is
   missing, ask separately before changing recipients or notification rules.
4. **Verify GitHub and runtime blast radius (free, read-only).** Record the worker/build credential type, repository
   scope, permissions, expiry, and revocation owner; inspect effective Cloud Run service-account roles and whether
   deploy/build cloud authentication already uses OIDC. Do not rotate tokens or alter IAM in the audit. Also check
   Cloud Run spend-cap eligibility and current scoped usage; any cap requires a separate cost, interruption, and
   recovery decision.
5. **Choose short-lived replacements where practical (auth/IAM change).** Prefer a GitHub App or built-in workflow
   token over a long-lived personal token, and GitHub Actions OIDC over a stored Google Cloud credential. Preserve
   every deploy, safety-workflow, human-approval, and recovery gate. This is medium effort and requires a staged,
   reversible implementation report.
6. **Choose Secret Manager Data Access evidence (possible recurring cost).** If secret-read events are not currently
   logged, estimate log volume, retention, reader access, and alert delivery before asking to enable them. Scope the
   proposal to Secret Manager and keep the private-log viewer role narrow. This detects reads, not later direct use.
7. **Add reconciliation only after telemetry is proven (small application change).** Reuse the provider-neutral model
   in `core/credential_abuse.py`; supply sanitized usage observations from #323 and preserve `telemetry_unavailable`.
   Do not build a second billing system or claim real-time detection without a measured provider publication window.
8. **Exercise and maintain the response path (free tabletop).** Run the invented scenario after each relevant
   provider or credential-class change. A live revoke drill or paid probe is outside this report.

## Decision register

### D1 — Provider-enforced API spend containment

- **Scope:** the currently configured production OpenAI and Anthropic API credential boundaries only.
- **Decision (Curtis, 2026-12-23):** require enforced provider limits for both OpenAI and Anthropic in the separate
  follow-up work. This selects the scope, not the limit values and not permission to change either account.
- **Cost:** no new service is expected; an undersized limit can interrupt Dieter, while an oversized limit weakens
  containment. Exact values require read-only current-usage evidence before a change is proposed.
- **Permission:** an authorized organization/project/workspace owner. Dieter runtime access is insufficient.
- **Rollback:** raise or disable the provider limit through the same owner control; document who can recover service.
- **Implementation gate:** first verify the current limits and normal usage without changing either account. Then
  propose exact values sized from normal usage plus a recovery margin, with lower alerts and
  one-production-project-per-key or workspace isolation where supported. The follow-up must preserve a named recovery owner and must
  obtain Curtis's approval for the exact values before changing a provider setting.
- **Evidence:** `docs/credential_abuse_provider_research.md`, especially the P0 matrix rows.

### D2 — Independent alert recipients

Ask only after D1 and the read-only recipient inventory. Recommend at least one owner-controlled email or push path
that does not rely on Dieter, its cloud runtime, or the credential being monitored. No recipient is named in public.

### D3 — GitHub/worker credential modernization

Ask only after the token-type/scope inventory. Recommend the narrowest supported short-lived or app identity while
preserving deploy recovery and protected-workflow gates. This is an auth/build change, not part of this research PR.

### D4 — Secret Manager Data Access logging

Ask only after current logging state and estimated volume are known. Enabling it can create recurring log charges and
requires private-log access; recommend it only with a bounded scope, retention plan, and independent alert purpose.

### D5 — Google Cloud runtime spend containment

Ask only after Cloud Run spend-cap eligibility and normal scoped usage are known. A cap can interrupt service and may
not stop every persistent-resource charge, so propose it only with an expected-overage bound, recovery owner, rollback
path, and explicit cost/billing approval.

The fresh independent Claude review remains phase 6 and must review the exact final research head plus the sanitized
private evidence. It does not approve any of these account changes and cannot replace Curtis's decisions.
