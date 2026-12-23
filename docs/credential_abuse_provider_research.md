# Provider-native credential abuse safeguards

Studio #360, phase 3. Observed 2026-12-22. This is a public, provider-level research artifact; it contains no
account identifiers, secret values, private log records, or raw configuration output. The configuration states below
come from the separately recorded, authorized inventory. “Unverified” means that the setting was not readable in
that inventory, not that it is disabled.

## Short threat model

The primary event is a production credential copied from a developer machine, agent environment, prompt, log,
repository, build worker, runtime, or Secret Manager reader. The attacker calls the issuer directly while Dieter is
unavailable or compromised. Dieter's admission limits and request ledger therefore cannot block the calls. The
useful independent controls are, in order: an issuer-enforced scope boundary, an issuer-enforced spending or usage
ceiling, issuer usage or audit evidence, an alert path outside Dieter, and issuer-side revocation.

The protected assets are API credit and billing, private provider data, GitHub source and workflows, Google Cloud
resources, and the ability to deploy or recover Dieter. The highest-impact credentials are those that combine broad
scope, a long lifetime, weak attribution, and no enforced ceiling. Secret Manager reduces accidental disclosure but
does not contain a credential after a permitted reader retrieves it. A missing or delayed usage feed is an
observability failure, never evidence of zero abuse.

Consumer ChatGPT or Claude subscriptions are a different trust boundary. Their sessions and plan allowances are not
API keys, API budgets, or transferable provider controls. They require their own session review and logout/revocation
procedures and are not used to support any API-spend conclusion here.

## What the official documentation establishes

### OpenAI API

- Projects separate keys, members, model access, usage, and limits. Keys can have restricted endpoint permissions;
  project and organization owners can manage model rate limits.
- Spend alerts are notifications only. Current documentation also describes enforceable monthly limits at the
  project and organization levels. Requests fail after enforcement takes effect, but enforcement is not
  instantaneous and recorded spend can exceed the configured amount.
- Usage and cost reporting can be filtered by project and API key. Recent activity can take time to appear, filters
  are not supported for every capability, and a shared project or key can prevent attribution to one client.
- Suspected compromise response is issuer-side key deletion, followed by usage review and replacement. Removing a
  value from Dieter's runtime alone is not revocation.

Sources: [projects, keys, limits, and alerts](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform),
[usage and cost reporting](https://help.openai.com/en/articles/10478918-reviewing-api-usage-and-costs),
[limit error semantics](https://help.openai.com/en/articles/6614457-troubleshooting-api-usage-and-spend-limits), and
[compromise response](https://help.openai.com/en/articles/8304786-keeping-your-openai-account-secure).

### Anthropic API

- Console workspaces separate API resources and can scope keys, rate limits, spend limits, usage, and cost. Anthropic
  evaluates applicable workspace and organization limiters on every request. The default workspace has constraints
  that differ from non-default workspaces, so configuration must be checked rather than inferred.
- Workspace spend notifications are separate from the monthly limit. Official guidance does not give an alert or
  usage-publication SLA; detection latency must therefore remain “provider reporting latency, not guaranteed” until
  account evidence or a documented SLA exists.
- A key can be disabled or permanently deleted in Console. Anthropic's incident guidance says to revoke a suspected
  key immediately and check every workspace and organization to find its revocation unit.
- Usage and cost are visible in Console, including spend by key, but this research found no official promise that a
  normal API key supports IP restrictions or automatic expiry. Those controls must be recorded as unsupported or
  unknown for the actual key type, not borrowed from another provider.

Sources: [workspaces, limits, notifications, usage, and key revocation](https://support.claude.com/en/articles/9796807-create-and-manage-workspaces-in-the-claude-console),
[key safety and monitoring](https://support.claude.com/en/articles/9767949-api-key-best-practices-keep-your-keys-safe-and-secure),
[roles and permissions](https://support.claude.com/en/articles/10186004-claude-console-roles-and-permissions), and
[compromised-key response](https://support.claude.com/en/articles/8384961-what-should-i-do-if-i-suspect-my-api-key-has-been-compromised).

### Google Cloud, Secret Manager, and Google AI

- Cloud Run's attached service account uses short-lived platform credentials; a user-managed service-account key is
  unnecessary for that runtime. For workloads outside Google Cloud, Workload Identity Federation exchanges an
  external identity for short-lived access and avoids a persistent service-account key.
- API keys support API restrictions and application restrictions such as IP, website, or application binding.
  Unrestricted keys can be usable anywhere against every accepting API. Quotas usually reject usage above a set
  request/resource limit, but are not a universal dollar ceiling and can have enforcement latency.
- Alerts-only Cloud Billing budgets do not cap spending. Spend cap budgets are an enforceable control only for
  eligible services and scopes; enforcement is not instant, overage remains billable, and persistent resources can
  continue accruing cost. Eligibility must be checked for the exact service before recommending it as a hard cap.
- Secret Manager administrative writes are logged, while secret reads are Data Access events. Data Access audit logs
  are disabled by default for most services and can add logging cost, so their configuration and reader permissions
  require an explicit later decision. The audit trail detects access to the stored secret, not direct reuse after
  exfiltration.

Sources: [API-key restrictions](https://docs.cloud.google.com/docs/authentication/api-keys),
[API quota caps and latency](https://docs.cloud.google.com/apis/docs/capping-api-usage),
[service-account keys and federation](https://docs.cloud.google.com/iam/docs/keys-create-delete),
[alerts-only budgets](https://docs.cloud.google.com/billing/docs/how-to/budgets),
[spend cap budgets and limitations](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps),
[Data Access defaults](https://docs.cloud.google.com/logging/docs/audit/configure-data-access), and
[Secret Manager event categories](https://docs.cloud.google.com/secret-manager/docs/audit-logging).

### GitHub and build/worker credentials

- Fine-grained personal access tokens can be limited to one owner, selected repositories, named permissions, and an
  expiry. GitHub recommends a GitHub App for long-lived integrations and the built-in `GITHUB_TOKEN` for workflows.
- An expired or revoked token no longer authenticates. GitHub automatically revokes supported valid tokens found in
  a public repository or gist, but that is reactive and does not cover every leak location or secret type.
- Secret scanning and push protection cover supported provider patterns, with documented gaps for legacy versions,
  large pushes, paired values, and unsupported/generic formats. They prevent or detect repository disclosure, not
  theft from a machine, agent prompt, runtime, or logs.
- GitHub Actions OIDC exchanges workflow identity for a job-scoped, short-lived cloud token and removes the need for
  a long-lived cloud secret in GitHub. Trust conditions must restrict which repository, workflow, branch, tag, or
  environment may receive it.
- Personal security logs cover 90 days; organization audit logs cover 180 days and are owner-only. Audit or webhook
  availability is an observation channel, not a spending ceiling.

Sources: [fine-grained tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens),
[expiration and revocation](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/token-expiration-and-revocation),
[push protection](https://docs.github.com/en/code-security/concepts/secret-security/push-protection),
[detection scope and gaps](https://docs.github.com/en/code-security/reference/secret-security/secret-scanning-scope),
[Actions OIDC](https://docs.github.com/en/actions/concepts/security/openid-connect), and
[organization audit logs](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/reviewing-the-audit-log-for-your-organization).

## Prioritized safeguard matrix

`Latency` is the worst defensible expectation from public documentation, not a measured promise. “At enforcement”
allows provider processing lag and possible overage. “After publication” has no documented SLA.

| Priority | Credential class | Independent safeguard | Inventory state | Control and latency | Finding, mitigation, and residual risk | Owner action / effort |
|---|---|---|---|---|---|---|
| P0 | OpenAI production API key | Dedicated production project plus project/org enforced spend limits | Unknown: not readable | Hard rejection after provider enforcement; possible overage | **Critical.** Verify project and organization limits are enforced and sized for recovery. Use one production project per key as the containment unit; alerts or rate limits alone do not cap dollars, and enforcement lag remains. | Yes: read-only verification, then a separate billing-setting decision / low |
| P0 | Anthropic production API key | Workspace/org spend and rate limits; disable/delete key | Unknown: not readable | Provider rejection at applicable limiter; exact lag undocumented | **Critical.** Verify key scope, workspace, monthly limit, auto-reload/credit behavior, and separate notification. Shared/default workspace or undocumented lag can enlarge exposure. | Yes: read-only verification, then a separate billing-setting decision / low |
| P0 | GitHub build/worker credential | Fine-grained scope, expiry, issuer revocation | Unknown: not readable | Immediate after issuer processes revoke; no public SLA | **High.** Verify token type, repositories, permissions, expiry, and revocation owner; prefer a GitHub App or built-in token where practical. Machine/prompt theft remains until expiry or revoke. | Yes: metadata verification, then separate auth change / medium |
| P0 | Every configured external key | Independent alert recipient outside Dieter | Unknown: not readable | After provider threshold/reporting; no documented SLA | **High.** Verify at least one email/push route that does not depend on Dieter, its runtime, or its credential. Alert compromise and provider delay remain. | Yes: read-only verification, then notification decision / low |
| P1 | OpenAI production API key | Separate project/key and usage reconciliation by key | Unknown: not readable | After usage publication; recent data may lag | **High.** Use a dedicated production key/project and compare provider usage with Dieter's ledger after a grace window. Shared keys and unsupported filters can make attribution unavailable. | Yes: verify metadata and reporting access / low |
| P1 | Anthropic production API key | Separate workspace/key and usage/cost by key | Unknown: not readable | After usage publication; no SLA found | **High.** Reconcile only after a configured grace window and label stale/missing upstream data `telemetry unavailable`. Other authorized clients can create false positives. | Yes: verify metadata and reporting access / low |
| P1 | Secret Manager secrets | Data Access audit events plus least-privilege readers | Unknown: not readable | Logging ingestion latency; no alert SLA | **High.** Verify Data Access logging and enumerate reader roles without reading payloads. Enabling it can cost money; a read event does not prove later direct use or identify where a copied value went. | Yes: read-only check; logging change needs permission/cost decision / medium |
| P1 | Google Cloud runtime identity | Attached service account, no user-managed key, least privilege | Verified implemented for key absence; permissions unverified | Short-lived platform token; IAM revoke/role change processing | **High.** Preserve keyless runtime identity and verify its effective roles separately. Compromise of the running workload can still exercise every granted permission. | Yes: read-only role review / medium |
| P1 | GitHub repository | Secret scanning and push protection | Verified implemented | Push-time block or post-commit alert | **Medium.** Preserve both and review bypass/alert routing. Supported patterns do not cover all formats or non-repository theft. | No immediate change; periodic verification / low |
| P1 | GitHub Actions cloud access | OIDC with narrow trust conditions | Unknown: not readable | Job-scoped cloud token expires automatically | **High.** Verify whether deploy/build paths use OIDC and constrain subject/audience. OIDC prevents stored cloud keys but a malicious permitted workflow can still mint a token. | Yes: read-only workflow/IAM review; any change is separate / medium |
| P2 | Google/Gemini API key | API/application restrictions, quota, eligible spend cap | Not currently configured for Dieter | Reject on restriction/quota/cap; lag varies | **Low now.** Do not create a key merely to test controls. If introduced, isolate it by project and apply restrictions before first use. | No while absent / none |
| P2 | Google Cloud runtime/deploy identity | Eligible Cloud Run spend cap | Unknown: not readable | Reject after provider enforcement; possible overage and persistent-resource cost | **Medium.** Check whether the service and billing scope are eligible and estimate interruption/recovery effects. This is a candidate hard boundary, not a universal cap. | Yes: read-only eligibility and usage evidence, then a separate cost/billing decision / medium |
| P2 | OpenAI/Anthropic keys | Automatic expiry or provider-native IP binding | Not supported or not established by cited docs for the current key types | None established | **Medium.** Do not claim these safeguards. Compensate with one-purpose keys, enforced spend/rate limits, monitoring, and a tested revoke path. | No setting identified; reassess if provider adds support / low |
| Separate | Consumer subscription sessions | Session review, logout, account recovery | Unknown: not readable | Provider session revocation; separate from API | **Medium.** Review as an authentication task, never as API spend containment or reconciliation evidence. Work and personal accounts stay isolated. | Yes, but outside API-control changes / low |

## Reconciliation contract for phase 4

Provider totals and Dieter's ledger should be compared only within the same provider, project/workspace, key where
supported, capability, currency/unit, and UTC interval. The comparison needs a provider-specific publication grace
window. Retries, failed requests, cached-token accounting, batch processing, rounding, credits, and provider
corrections are explicit adjustments. Authorized non-Dieter usage may be excluded only when it comes from a named,
approved-client register and matching scoped telemetry. A positive difference becomes `suspected direct use` only
after the grace window and after those clients are excluded. Missing permission, unsupported attribution, a stale
timestamp, a failed provider query, or an upstream total below Dieter's ledger and documented adjustments becomes
`telemetry unavailable`. It must never become zero or a clean reconciliation.

No current official source provides a guaranteed end-to-end alert time for every in-scope provider. The tabletop
must therefore report detection as a range: immediate only for synchronous restriction or limit rejection; otherwise
provider publication time plus reconciliation schedule, or unknown when no SLA is published.

## Phase conclusion

The current inventory shows good foundations—managed runtime secret references, a keyless Cloud Run identity, and
GitHub scanning—but it does not yet prove the controls that cap or independently alert on direct provider use. The
highest-value next evidence is read-only confirmation of enforced OpenAI and Anthropic spend boundaries, separate
alert recipients, key/workspace/project attribution, GitHub token scope/expiry, Secret Manager Data Access logging,
and effective runtime IAM. None of those settings is changed by this phase.

Phase 4 can now implement the provider-neutral synthetic tabletop and tests using these control types and latency
rules. Phase 5 will turn the remaining unverified items into a minimal set of owner decisions; it must not implement
them under this report.
