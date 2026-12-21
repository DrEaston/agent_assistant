# Standalone Studio isolated hosting design (Studio #311)

This is a design and cost proposal, not permission to provision anything. It creates no cloud resource, account,
credential, domain, invitation, or network access and incurs no cost. Provisioning and inviting the pilot user remain
separate Curtis approvals after independent review.

## Recommendation

Use one new Google Cloud project containing one small Compute Engine VM in `us-central1`, with a fresh service
identity, standard persistent disk, backup bucket, log sink, firewall policy, and billing budget. Run the existing
single-process Studio profile and SQLite database on that VM. Do not reuse Dieter's project, VPC, database, buckets,
secrets, OAuth client, domain, service account, GitHub installation, provider account, logs, or deployment workflow.

A VM is the smallest reversible match for the code already proved locally: it provides a durable filesystem for
SQLite and a fixed host boundary for the local runner. Cloud Run would require replacing that persistence model or
adding a managed database before the pilot proves it needs either. A multi-node service, load balancer, managed SQL,
Kubernetes cluster, and second production pipeline are deliberately excluded.

The pilot is one workspace, one disposable repository, one dedicated runner, fake provider, zero provider spend,
no merge, no deploy, and default-deny egress. The web process and runner are separate OS users. The runner receives
only a short-lived signed job for the registered repository and writes only its disposable worktree. It has no cloud
service-account credential and no inbound port.

## Proposed boundary

```text
one approved pilot user
        |
  HTTPS + pilot-only authentication
        |
new pilot project / firewall / VM
  |-- reverse proxy: only 443 public
  |-- Studio process: loopback, unprivileged OS user
  |-- fresh SQLite file: owner-only permissions
  |-- append-only audit export
  `-- dedicated runner: no inbound port, disposable worktrees
        |
  allowlisted source checkout only; all other egress denied

separate pilot backup bucket + log sink

NO ROUTE OR IDENTITY TO DIETER PRODUCTION
```

The direct VM application port, SSH, database, runner, metrics, and admin endpoints are never public. Operator access
uses an independently reviewed administrative path with named identities and short sessions; it is not shared with
the pilot user. The service starts only after the route inventory proves that household and operational endpoints are
absent. Authentication, session expiry, rate limiting, owner recovery, emergency stop, export/removal, backup restore,
and credential scans must pass in this exact environment before an invitation.

The backup contains the pilot database and audit evidence only. It uses its own bucket, encryption boundary,
retention rule, and restore identity. Teardown deletes the VM, disk, snapshots, bucket objects after the approved
retention window, service identities, firewall rules, and access grants, then records an empty inventory. No teardown
is automatic until export and evidence preservation have been verified.

## Capacity and cost proposal

The sizing basis is one `e2-small` VM (2 shared vCPU, 2 GiB memory), one 20 GiB standard persistent disk, at most
5 GiB of backups, and low-volume logs and traffic. The pilot does not enable a paid model, GitHub write access, email,
SMS, merge, deploy, or other usage-priced application integration.

| Item | Quantity | Conservative monthly allowance |
|---|---:|---:|
| `e2-small` VM | 730 hours | $12.23 |
| Standard persistent disk | 20 GiB | $0.80 |
| In-use external IPv4 address | 730 hours | $3.65 |
| Backup storage and operations | up to 5 GiB | $0.50 |
| Logs | less than 1 GiB | $0.00 within current free allotment |
| Network transfer | less than 5 GiB | $1.00 reserve |
| Price movement/rounding reserve | — | $6.82 |
| **Maximum approved monthly ceiling proposed** | | **$25.00** |

The VM estimate uses Google's published on-demand `e2-small` rate of $0.016752855/hour. The disk estimate uses the
published US standard persistent-disk rate of $0.04/GiB-month. The address estimate uses $0.005/hour. Google currently
includes a logging allotment and network free tiers, but the proposal does not rely on credits for the fixed compute,
disk, or address. Sources and prices must be rechecked and a calculator estimate attached to the go/no-go record on
the day of any provisioning approval:

- [Compute Engine VM pricing](https://cloud.google.com/products/compute/pricing)
- [Compute Engine disk pricing](https://cloud.google.com/compute/disks-image-pricing)
- [VPC network and address pricing](https://cloud.google.com/vpc/network-pricing)
- [Cloud Storage pricing](https://cloud.google.com/storage/pricing)
- [Google Cloud Observability pricing](https://cloud.google.com/products/observability/pricing)

The proposed pilot execution window is seven days, with a **$10 operating target** and the same **$25 absolute
calendar-month approval ceiling**. A longer pilot or any resource outside the allowlist requires another approval.
Credits and free tiers reduce the invoice but never expand the ceiling.

## Making the ceiling meaningful

A normal Google Cloud budget is an alert, not a guaranteed hard cap, and cost reporting is delayed. Compute Engine is
not currently listed among the services eligible for spend-cap budgets. Therefore a budget alert alone is not
accepted as enforcement. See [Google Cloud budget behavior](https://cloud.google.com/billing/docs/how-to/budgets).

Before provisioning approval, the independent reviewer must verify all of these controls:

- A dedicated pilot billing project has alerts at $5, $10, $20, and $25, sent to Curtis and the incident owner.
- An infrastructure allowlist rejects every SKU except one `e2-small`, one 20 GiB standard disk, one address, the
  named backup bucket, and the named log sink. No API can create GPUs, managed databases, load balancers, NAT,
  functions, model endpoints, or additional VMs.
- Organization/project quotas are reduced where supported: one VM, zero GPUs, no autoscaling, minimal address and
  disk quotas, and constrained network transfer. Default-deny egress prevents the runner from generating traffic.
- A daily inventory and cost check activates Studio emergency stop and pages the incident owner on any unexpected
  resource, SKU, identity, destination, or forecast above $20. Stopping the app is not evidence that billing stopped;
  the owner verifies inventory and tears down unauthorized resources.
- The seven-day timer stops admission and access. Continuing requires a new recorded approval; otherwise the owner
  performs the reviewed export, retention, and teardown procedure.

If the platform cannot enforce the allowlist and quotas closely enough to keep plausible exposure within $25, the
hosted pilot is a no-go. The fallback is the already proved loopback-only local demo, at zero hosting cost.

## Provisioning and invitation gates

Provisioning remains blocked until Curtis approves this exact architecture and ceiling, the current commit passes an
independent security review, the authentication design is implemented and tested, and the reviewer signs the
resource/identity/data-flow inventory. Provisioning approval permits setup and internal verification only; it does
not permit an invitation.

Invitation remains blocked until the provisioned environment passes the full checklist in
`docs/standalone_studio_pilot_readiness.md`, including route and household probes, two-workspace negative tests,
runner escape tests, restore, revocation, emergency stop, export/removal, logging and backup scans, and a teardown
rehearsal. The invitation decision records the pilot user, disposable repository, seven-day window, $10 target,
$25 ceiling, incident owner, retention window, and stop criteria.

Public signup, a second user, real providers, provider credentials, paid operations, GitHub write access, merge,
deploy, production launch, more capacity, or a longer window are not implied by either approval.

## Go/no-go evidence added by this design

The independent-review packet must now include the dated price calculation, resource and SKU allowlist, quotas,
billing-alert recipients, seven-day timer, authentication and operator-access design, network policy, backup/restore
evidence, teardown transcript, and an estimate of worst plausible overage caused by billing-reporting delay. Any
unbounded or unexplained cost path is a blocking finding.

