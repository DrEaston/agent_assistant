# Credential theft, abuse detection, and spend containment

Studio #360. This is a read-only security audit and research project. It asks a narrower question than Dieter's
application safeguards: if an attacker obtains a credential and calls its issuer directly, what independent control
detects, contains, and ends that use? No phase may expose a credential, make a paid probe, simulate abuse against a
live provider, alter billing or IAM, rotate a live secret, or delay the urgent work in Studio #355.

## Fit and relationship to existing work

This belongs with Dieter's shared security and operating controls, not in an app. It extends #246's trust-boundary
inventory and synthetic compromised-worker drill to provider credentials; consumes #323's upstream cost telemetry
when available; and audits the secret, identity, and deployment boundaries in #285 and #355 without changing them.
Application admission limits, Dieter's request ledger, and subscription usage displays are evidence sources, not
provider-enforced containment. Consumer subscription authentication is inventoried separately and is never described
as an API key, transferable entitlement, or upstream API spending control.

## Safety and evidence rules

- Inspect only authorized metadata: resource kind, scope, status, age, restriction type, alert configuration, log
  availability, and redacted timestamps or counts. Never read secret payloads, raw tokens, private identity strings,
  complete account or billing identifiers, or private log records into a public file or Studio note.
- Store the reusable method, official links, invented fixtures, and pass/fail criteria in this repository. Store
  sanitized findings in one private Studio note: provider or system, evidence date, safeguard state, severity,
  recommendation, residual risk, effort, owner action, and evidence location. Do not store raw configuration output.
- Use five evidence states only: **verified implemented**, **implemented but unverified** (configuration evidence
  exists but could not be independently confirmed), **unknown: not readable** (no configuration evidence was
  available), **missing**, and **not supported by provider**. A documentation claim is not configuration evidence;
  an absent permission is not proof that a control is off; missing telemetry is not zero use.
- Discovering a likely active exposure is an incident: stop ordinary research, report it privately and promptly,
  and propose containment. Do not investigate by using the credential or make an account change under this report.
- Any recommendation that costs money, changes an account, alters logging/IAM/billing, or rotates/revokes a live
  credential becomes a separate explicit decision or incident task. Work and personal credentials remain isolated.

## Threat model and audit inventory

The primary scenario is exfiltration from a developer machine, agent environment, log, prompt, repository, build
artifact, runtime, or Secret Manager reader. The attacker bypasses Dieter and calls OpenAI, Anthropic, Google AI or
Google Cloud, GitHub, or a worker endpoint directly. Secondary scenarios are an over-privileged workload identity,
a long-lived key that outlives its host, a leaked subscription session, and a compromised alert path.

For each currently configured credential or credential class, inventory without values:

1. issuer, purpose, environment, owner class, and separation from work or other projects;
2. authentication form, creation/last-rotation evidence, expiry, revocation unit, and recovery dependency;
3. effective scope, project or service-account boundary, restrictions, and whether short-lived/workload identity is
   supported and practical;
4. provider-native rate, quota, budget, prepaid balance, or spend control, explicitly classified as hard rejection,
   soft alert, delayed report, or unsupported;
5. independent usage, audit, anomaly, secret-scan, email, and push signals, including typical/documented latency,
   recipient independence, retention, gaps, and likely false positives;
6. Dieter ledger fields that can reconcile to upstream usage by provider/project/key and the expected time window,
   rounding, retries, cached usage, delayed corrections, and missing-telemetry state; and
7. immediate revoke, dependent-service recovery, replacement, verification, and post-incident review steps.

The final matrix must distinguish provider enforcement from Dieter controls. A budget notification is not a hard
ceiling; a quota may limit throughput while still allowing material spend; deleting an application secret does not
necessarily revoke it at the issuer; and Secret Manager storage does not protect a credential after retrieval.

## Official-source map

Research uses current first-party documentation and records an `observed on` date beside each conclusion. Minimum
sources include:

- OpenAI: project API keys and service accounts, project budgets/rate limits, usage/cost reporting, audit logs where
  the account tier supports them, key safety, and key deletion;
- Anthropic: Console workspaces/keys, spend and rate limits, usage/cost reporting, organization controls, and key
  disablement or deletion;
- Google AI and Google Cloud: API-key restrictions and quotas, budgets and alerts, service-account key guidance,
  Workload Identity Federation, Secret Manager IAM and
  [audit logging](https://cloud.google.com/secret-manager/docs/audit-logging), Cloud Audit Logs, and key disablement;
- GitHub: fine-grained tokens or Apps, Actions OIDC, audit log and token revocation, supported
  [secret-scanning patterns](https://docs.github.com/en/code-security/reference/secret-security/supported-secret-scanning-patterns),
  and [push protection](https://docs.github.com/en/code-security/concepts/secret-security/push-protection); and
- official subscription documentation for the consumer products actually in use, limited to authentication,
  revocation, session visibility, and provider-reported allowance. It stays separate from API-billing conclusions.

If official documentation is silent or account-tier-specific, record `unknown` or `not verified`; do not fill the
gap from marketing pages, memory, or another provider's behavior.

## Synthetic tabletop and mock evidence

Use invented provider names, keys, identities, costs, and timestamps. The tabletop starts with a fictitious API key
copied at 10:00 and used directly against its issuer while Dieter is unavailable. It walks this sequence:

1. provider accepts or rejects calls according to a synthetic restriction/rate/quota fixture;
2. upstream usage increases while Dieter's request ledger does not;
3. reconciliation labels the difference `suspected direct use` only after the provider's documented observation
   window, and labels absent/stale upstream data `telemetry unavailable` rather than an anomaly;
4. independent provider email/push/audit signals arrive on their separate modeled latencies;
5. the responder disables or revokes the invented credential, verifies rejection without a real request, replaces
   dependent configuration in a mock, and confirms unrelated credentials remain usable; and
6. the record captures time to observe, alert, contain, revoke, recover, gaps, false-positive causes, and residual
   spend exposure under hard, soft-only, and unsupported-control variants.

Automated tests must cover direct upstream use absent from Dieter's ledger, retries and delayed usage, clock/window
boundaries, provider correction, missing data, attribution unavailable by key, false positives from non-Dieter
authorized clients, alert deduplication, a hard ceiling rejection, a soft alert that does not stop spend, scoped
revocation, and continued operation of an unrelated invented identity. Mocks prove classification and runbook
behavior, not that a live provider setting exists.

## Phases and gates

### 1. `plan` — boundaries, evidence contract, and source map

This document. Agree on the threat model, redaction rules, control vocabulary, phase order, synthetic proof, and the
fresh independent-review gate. It changes no account or live behavior.

### 2. `inventory` — authorized read-only configuration evidence

From a connector/PC session with the existing authorized CLIs and consoles, identify only currently relevant
credentials and collect the sanitized metadata above. Reuse #246/#285 evidence instead of re-reading secret data.
Record inaccessible controls as unverified and list the exact read-only permission or owner check needed. Do not ask
for employer credentials or cross the work/personal boundary.

### 3. `provider_research` — threat model and safeguard matrix

Verify first-party documentation for each in-scope provider and produce the short threat model plus prioritized
matrix. For every finding include evidence, severity, mitigation, residual risk, effort, owner action, support status,
and expected containment/alert latency. Identify hard ceilings separately from rate limits, prepaid balances, budget
alerts, and delayed usage views. Reconcile the recommendations with #323 and #355 without expanding either report.

### 4. `tabletop` — synthetic scenario, reconciliation, and revocation runbook

Add a reusable provider-neutral model and automated tests for the scenario above, plus a concise incident runbook.
The implementation accepts sanitized observations only and never connects to a provider, reads an environment
credential, or performs a live revoke. Another credential class can reuse it by supplying its observation latency,
control type, ledger totals, upstream totals, alert events, and revocation scope.

### 5. `decisions` — minimal roadmap and owner choices

Order recommendations by exposure reduction, independence, effort, and cost. Separate free/read-only verification
from account changes. Ask Curtis one standalone question per real choice, with exact provider/account scope, cost,
permission, rollback, recommendation, and review links. No recommendation is implemented under this report.

### 6. `independent_review` — fresh Claude review of the exact evidence

A fresh Claude session that did not author the research reviews the current head and sanitized private evidence for
source accuracy, unsupported claims, provider-vs-application distinctions, gaps, false positives, priorities, and
runbook safety. Record its written findings and disposition. If Claude allowance is unavailable, preserve all work,
state that plainly, keep the report in progress, and wait without a metered fallback or substitute review claim.

## Definition of done

The report is done when the current credential inventory is sanitized and dated; every relevant class has a
five-state safeguard matrix and official evidence; hard ceilings and soft signals are unambiguously separated; the
synthetic direct-use scenario and mock tests pass; observation gaps, false positives, worst credible containment
latency, and revocation/recovery steps are recorded; the minimal roadmap and all cost/permission decisions are in
Curtis's queue; and the requested fresh Claude review is written and resolved. No live key, account, billing,
logging, permission, or infrastructure setting changes as part of this report.
