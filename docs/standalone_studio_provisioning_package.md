# Standalone Studio no-apply provisioning package (Studio #311)

This is the reviewable resource, identity, network, data-flow, and teardown specification for the approved isolated
seven-day pilot. It intentionally contains **no executable provisioning**, changes no cloud setting, creates no
resource or secret, accepts no credential, and incurs no cost. Applying it remains a human cloud action after an
independent reviewer signs the exact package. Provisioning still does not authorize an invitation.

The package implements the boundary and $25 calendar-month ceiling in
`docs/standalone_studio_hosting_design.md`. Any value not fixed below is a blocker, not an operator choice made while
applying it.

## Fixed pilot record

Before an apply, the operator copies this table into the private go/no-go record and replaces every `REQUIRED` value.
Names must be new, pilot-only, and must not identify a person.

| Field | Required value |
|---|---|
| Reviewed application commit | `REQUIRED` 40-character commit; no later code change |
| Reviewed package commit | `REQUIRED` 40-character commit containing this file |
| Independent reviewer and dated result | `REQUIRED`; no unresolved blocking finding |
| New Google Cloud project ID and number | `REQUIRED`; never Dieter's production project |
| Billing account approved for this project | `REQUIRED`; project budget ceiling remains $25 |
| Region and zone | `REQUIRED`; one US region and one zone |
| Pilot start and automatic admission-stop time | `REQUIRED`; at most seven days apart |
| Operator and incident owner | `REQUIRED`; named human identities |
| Backup retention and deletion time | `REQUIRED`; no indefinite retention |
| Price-calculator evidence | `REQUIRED`; dated and at or below the approved allowances |

## Complete resource and SKU allowlist

The apply is rejected if its plan contains anything outside this list or more than the stated quantity.

| Quantity | Resource | Fixed constraint |
|---:|---|---|
| 1 | Google Cloud project | New pilot-only project; billing budget alerts at $5, $10, $20, and $25 |
| 1 | Compute Engine VM | `e2-small`, no GPU, no autoscaling, Shielded VM, secure boot, no service-account scope |
| 1 | Boot/data disk | 20 GiB standard persistent disk; no extra disk or snapshot schedule |
| 1 | Static external IPv4 address | HTTPS endpoint only; released during teardown |
| 1 | VPC and 1 subnet | Pilot-only; no peering, VPN, shared VPC, Cloud NAT, or production route |
| 1 | Ingress firewall rule | TCP 443 from the internet to the reverse proxy only |
| 1 | Operator ingress rule | Named operator source and reviewed short-session admin path; never public SSH |
| 1 | Backup bucket | At most 5 GiB, uniform access, versioning/retention fixed to the pilot record |
| 1 | Log sink and bucket | Pilot-only, less than 1 GiB target, redaction and retention configured |
| 2 | Service identities | One application backup writer and one teardown verifier; no broad project role |
| 4 | Monitoring alerts | Unexpected inventory, forecast above $20, admission stop, and service/backup failure |

Disallowed APIs and resources include GPUs, managed databases, load balancers, instance groups, autoscaling, Cloud
NAT, functions, model endpoints, Artifact Registry writes, additional VMs/disks/addresses, and every link to a Dieter
production identity, network, secret, database, bucket, domain session, OAuth client, log sink, or deploy workflow.
Quotas are lowered where Google Cloud supports it: one VM, zero GPUs, one address, 20 GiB standard disk, and no
autoscaling. If a required quota or allowlist cannot be enforced closely enough to bound plausible exposure to $25,
the result is **no-go** and the local loopback demo remains the fallback.

## Identity and permission matrix

No default Compute Engine service account is attached to the VM. The web process and runner are separate unprivileged
OS users and neither has a cloud credential. The backup writer receives a short-lived credential only in the backup
job and can create objects in the one backup bucket; it cannot read, delete, administer IAM, or access another
bucket. The teardown verifier can list the pilot project's inventory and billing configuration but cannot create or
modify resources. Human operator access uses an individually named identity, phishing-resistant MFA, short sessions,
and the reviewed operator path; it is never shared with the pilot owner.

| Principal | May do | Explicitly may not do |
|---|---|---|
| Pilot owner | Authenticate to Studio and operate the one workspace after invitation approval | Cloud console, operator route, secrets, other workspace, merge, deploy, paid provider |
| Studio OS user | Read/write the fresh pilot database and bind loopback | Cloud API, runner files, backup credential, inbound internet |
| Runner OS user | Read the one registered disposable checkout and its job worktrees | Cloud API, Studio database, sibling paths, inbound port, unrestricted egress |
| Backup writer | Write encrypted pilot backup objects only | Read/delete objects, IAM, logs, production resources |
| Teardown verifier | List inventory, quotas, alerts, IAM bindings, and billing attachment | Create/update/delete resources |
| Named operator | Reviewed installation, recovery, export, and teardown steps | Shared login, application owner session, silent scope expansion |

Every grant is created explicitly. Primitive project-wide Owner, Editor, and Viewer roles are forbidden. The
reviewer must compare the planned IAM bindings with this table and record every underlying permission.

## Network and process boundary

Only TCP 443 is public. The reverse proxy terminates HTTPS and forwards to the Studio process on loopback. The direct
application port, database, runner, metrics, operator health route, and SSH are not public. The Studio process can
reach only loopback and the backup handoff. The runner has default-deny egress and no inbound port. DNS, package
download, GitHub, provider, email, SMS, merge, and deploy traffic are disabled. The one disposable repository is
installed by the operator from reviewed content before the runner is enabled.

The firewall plan must show an effective-rule export proving there is no `0.0.0.0/0` ingress except TCP 443 and no
route, peering, identity, or destination to Dieter production. Any implicit default network or rule is deleted before
the VM starts.

## Data flow and storage

```text
pilot owner -> HTTPS -> reverse proxy -> loopback Studio process -> fresh SQLite file
                                                |                    |
                                                |                    `-> encrypted backup handoff
                                                `-> signed short job -> dedicated runner -> disposable worktree

append-only audit export -> pilot-only log bucket
backup handoff -> write-only backup identity -> pilot-only backup bucket
```

The SQLite database, audit export, logs, and backups contain only the pilot workspace. The repository contains no
personal or production data. Secret verifiers are injected during installation, never committed or written to the
database, logs, backups, diffs, fixtures, or review bundle. Encryption at rest uses the project's isolated default
encryption boundary for this pilot; introducing a customer-managed key would add a resource and identity and needs a
new reviewed package.

## Deterministic apply review

The eventual implementation must be declarative and produce a saved, machine-readable plan before applying. The
reviewer checks that plan against this document and records:

1. Exactly the allowlisted resource counts, types, sizes, region, APIs, quotas, alerts, and retention settings.
2. The full IAM permission expansion and effective firewall routes, with no default or inherited production access.
3. No secret values, personal names, production identifiers, or credentials in source, state, plan, or logs.
4. A destroy preview that removes every listed resource after evidence export and the approved retention window.
5. The worst plausible cost during billing-reporting delay remains within $25.

State and plan artifacts are private operational evidence and must never be committed to this public repository. An
apply is permitted only for the reviewed digests. Drift, a changed commit, a changed plan digest, or a missing field
in the fixed pilot record returns to independent review. No coding agent performs the apply, changes billing, creates
secrets, or accepts credentials.

## Ordered internal-verification runbook

After the human operator applies the exact reviewed plan, but before any invitation:

1. Export resource, API, quota, billing-alert, IAM, firewall, route, service-identity, disk, bucket, and log inventory.
2. Prove the mounted route inventory contains no household or operational route and probe Dieter identifiers as absent.
3. Exercise authentication, short session expiry, failed-login throttling, owner recovery, and the separate operator path.
4. Run every `test_studio_311_*` test at the reviewed application commit and preserve its exact-commit evidence.
5. Attempt sibling paths, traversal, symlink escape, replay, revoked runner, egress, spend, merge, and deploy; all fail
   without side effects and with correctly scoped audit evidence.
6. Revoke and reissue the runner; turn on emergency stop and prove it blocks admission, claims, callbacks, provider
   invocation, and new/existing sessions.
7. Create, restore, credential-scan, and household-data-scan one backup; test workspace and audit export/removal.
8. Execute a teardown dry run and verify the inventory checker reports precisely the allowlisted resources as pending
   deletion. Record the seven-day stop timer and test its alert path.

Any unexpected resource, identity, route, destination, data, credential, cost path, or failed denial is a blocking
finding. Activate emergency stop, revoke the runner and application access, preserve evidence, and do not invite or
resume until a fresh independent review passes the corrected exact commit and package.

## Teardown and zero-inventory proof

At the end of seven days, or immediately on a stop condition, the operator stops admission and access, exports the
workspace and audit evidence, revokes sessions and the runner, verifies the backup, and records the retained-object
deadline. Then the reviewed destroy operation removes the VM, disk, address, firewall rules, VPC/subnet, log sink and
bucket after its retention, backup objects and bucket after their retention, service identities and IAM bindings,
alerts, billing attachment, and finally the pilot project.

Two checks close teardown: the private inventory shows no surviving resource, identity, binding, route, secret,
bucket object, disk, address, alert, or billing attachment; and the cost view shows no continuing SKU. A stopped VM
or an empty application is not teardown. Any retained evidence has a named owner and deletion timestamp.

## Gates that remain separate

Approval of this package permits a human to apply only the isolated infrastructure and run internal verification
within the approved $25 ceiling. It does not invite a user or enable a real provider, credentials, paid operations,
GitHub write access, public signup, merge, deploy, a second workspace, a longer window, or production launch. The
invitation decision happens only after the provisioned evidence passes the readiness checklist and independent review.
