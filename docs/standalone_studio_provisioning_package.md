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
| 1 | Operator ingress rule | TCP 22 only from Google's IAP TCP-forwarding range `35.235.240.0/20`; never public SSH |
| 1 | Backup bucket | At most 5 GiB, uniform access, versioning/retention fixed to the pilot record |
| 1 | Audit sink and bucket | Pilot-only, 256 MiB enforced upload ceiling, redaction and retention configured; no public-request logs enter cloud logging |
| 3 | Service identities | One backup/audit writer, one restore reader, and one teardown verifier; no broad project role |
| 4 | Monitoring alerts | Unexpected inventory, forecast above $20, admission stop, and service/backup failure |

Disallowed APIs and resources include GPUs, managed databases, load balancers, instance groups, autoscaling, Cloud
NAT, functions, model endpoints, Artifact Registry writes, additional VMs/disks/addresses, and every link to a Dieter
production identity, network, secret, database, bucket, domain session, OAuth client, log sink, or deploy workflow.
Quotas are lowered where Google Cloud supports it: one VM, zero GPUs, one address, 20 GiB standard disk, and no
autoscaling. If a required quota or allowlist cannot be enforced closely enough to bound plausible exposure to $25,
the result is **no-go** and the local loopback demo remains the fallback.

## Identity and permission matrix

No default Compute Engine service account is attached to the VM. The web process and runner are separate unprivileged
OS users and neither has a cloud credential. The VM has no attached service account and cannot mint a cloud token.
For each backup/audit export, the named operator uses IAP to start a root-owned one-shot uploader and impersonates the
backup/audit writer to mint an OAuth access token with a maximum 15-minute lifetime. The token is passed over the
existing IAP session through a root-readable anonymous pipe, never an environment variable or persistent file, and
the uploader erases its process state when it exits. The writer can create objects in only the two named buckets; it
cannot read, overwrite, delete, list, administer IAM, or access another bucket. Failure to upload and verify the
object generation before token expiry blocks the pilot. The teardown verifier can list the pilot project's inventory
and billing configuration but cannot create or modify resources.

Human operator access is fixed to IAP TCP forwarding to TCP 22 with OS Login. The named operator must use a
phishing-resistant MFA identity and a session no longer than 30 minutes. The firewall admits TCP 22 only from
`35.235.240.0/20`; port 22 is denied from every other source and the VM has no reusable SSH key in project or
instance metadata. The operator receives `iap.tunnelInstances.accessViaIAP`, `compute.instances.get`,
`compute.instances.use`, `compute.projects.get`, and OS Login's `compute.osLogin` permissions for host access. On the
backup/audit-writer service account, the same identity receives only `iam.serviceAccounts.getAccessToken` (the
permission behind Service Account Token Creator), so it can mint the specified 15-minute token but cannot change the
service account, its policy, or its keys. That binding is recorded before apply and is removed at admission stop,
emergency stop, or teardown; a policy read-back must prove removal before the pilot can close. Root elevation is
through one reviewed sudo command allowlist for install, backup/restore, recovery, evidence export, and teardown; it
does not grant a general root shell. Recovery uses the same IAP/OS Login path with a separately named incident owner,
not a serial console, public SSH, shared key, or pilot-owner session.

| Principal | May do | Explicitly may not do |
|---|---|---|
| Pilot owner | Authenticate to Studio and operate the one workspace after invitation approval | Cloud console, operator route, secrets, other workspace, merge, deploy, paid provider |
| Studio OS user | Read/write the fresh pilot database and bind loopback | Cloud API, runner files, backup credential, inbound internet |
| Runner OS user | Read the one registered disposable checkout and its job worktrees | Cloud API, Studio database, sibling paths, inbound port, unrestricted egress |
| Backup/audit writer | Create encrypted objects in the named backup and log buckets using a 15-minute impersonated token | Read/list/overwrite/delete objects, IAM, production resources |
| Teardown verifier | List inventory, quotas, alerts, IAM bindings, and billing attachment | Create/update/delete resources |
| Named operator | IAP/OS Login, `iam.serviceAccounts.getAccessToken` on only the backup/audit writer, and the reviewed sudo command allowlist for installation, recovery, export, and teardown | Service-account policy/key changes, public SSH, serial console, shared key/login, application owner session, silent scope expansion |
| Restore reader | Read only the seven predeclared immutable objects `backup/day-1.sqlite.enc` through `backup/day-7.sqlite.enc` through a token no longer than 15 minutes | List the bucket, read any other object name, write/delete objects, or administer IAM |
| Incident owner | IAP/OS Login and `iam.serviceAccounts.getAccessToken` on only the restore reader | Bucket-policy changes, service-account policy/key changes, object listing, direct object access, or scope expansion |

Every grant is created explicitly. Primitive project-wide Owner, Editor, and Viewer roles are forbidden. The
reviewer must compare the planned IAM bindings with this table and record every underlying permission.

Restore authority requires no runtime IAM edit. At apply time, the saved plan creates a restore-reader service
identity whose conditional bucket binding permits `storage.objects.get` only when `resource.name` equals the fixed
allowlist of `backup/day-1.sqlite.enc` through `backup/day-7.sqlite.enc`. The condition is the explicit OR of those
seven full resource names, not a prefix, wildcard, runtime substitution, or operator-selected name. The incident
owner receives only
`iam.serviceAccounts.getAccessToken` on that identity, bounded by the pilot start and admission-stop timestamps, and
can mint a token no longer than 15 minutes. Neither identity has `storage.buckets.getIamPolicy`,
`storage.buckets.setIamPolicy`, service-account policy administration, or key creation, so neither can expand its
own access. The binding cannot restrict an object generation; the restore request supplies the separately recorded
generation and verifies it as described below.

The saved IAM policy `etag` is used only for concurrency-safe review and teardown of the whole preplanned binding;
it is never called an object generation or used as an object precondition. Admission stop, emergency stop, and
teardown disable token minting and remove the preplanned bindings through the separately reviewed teardown apply,
then read back the policy by `etag`. Until that proof succeeds, services remain stopped. An unavailable incident
owner, token failure, changed policy `etag`, failed teardown, or broader effective permission is a blocker; it never
authorizes project Owner, Editor, Storage Admin, a service-account key, a bucket-policy edit by the incident owner,
or a broader restore binding. The independent review must expand the restore reader and incident owner's exact
permissions.

## Network and process boundary

Only TCP 443 is public. The reverse proxy terminates HTTPS and forwards to the Studio process on loopback. The direct
application port, database, runner, metrics, operator health route, and SSH are not public. The Studio process can
reach only loopback and the backup handoff. The runner has default-deny egress and no inbound port. DNS, package
download, GitHub, provider, email, SMS, merge, and deploy traffic are disabled. The one disposable repository is
installed by the operator from reviewed content before the runner is enabled.

The firewall plan must show an effective-rule export proving there is no `0.0.0.0/0` ingress except TCP 443 and no
route, peering, identity, or destination to Dieter production. Any implicit default network or rule is deleted before
the VM starts.

### HTTPS certificate and renewal

The endpoint uses a pilot-only private certificate authority created offline by the named operator. Its 14-day leaf
certificate contains the static external IPv4 address as an IP subject alternative name and is installed in the
reverse proxy; no DNS name, public certificate service, ACME traffic, or extra cloud resource is used. The CA private
key stays offline and never enters the VM, repository, plan, state, logs, or evidence bundle. The pilot owner imports
the CA certificate through a separately authenticated, out-of-band transfer and verifies its recorded SHA-256
fingerprint with the operator before first use. The readiness probe must reject plaintext HTTP, a wrong CA, a wrong
IP SAN, and an expired certificate.

The leaf expires after the seven-day pilot, so normal renewal is deliberately disabled. If internal verification
consumes the validity window, the operator generates and installs one replacement leaf through the same reviewed IAP
procedure, records its fingerprint and expiry, and reruns TLS and route probes before invitation. Extending the CA,
adding DNS, ACME, or continuing beyond seven days requires a new package review and approval.

### Public-response traffic ceiling

Billing alerts are not the response-traffic control. Before TCP 443 is enabled, the host installs a boot-persistent
`nftables` output quota that permits at most 1 GiB of cumulative non-IAP internet response bytes for the entire pilot.
The counter is persisted after every 16 MiB and restored fail-closed; a missing, stale, unreadable, or reset counter
leaves TCP 443 disabled. At the quota the host drops public responses, disables admission, records the event locally,
and requires teardown or a newly reviewed package. The reverse proxy also caps request bodies at 1 MiB, responses at
10 MiB, and each source at 30 requests per minute, but those are defense in depth and do not replace the byte quota.
IAP operator traffic and the two bucket uploads are separately allowlisted and capped at 1 GiB combined. The saved
plan and verification evidence must show both byte ceilings and a worst-case transfer calculation within the $25
ceiling; inability to enforce either counter is a no-go.

### Public-request logging ceiling

Public traffic cannot create an unbounded cloud-log charge. Firewall logging is disabled on the public TCP 443 rule,
the reverse proxy does not emit per-request access logs, and rejected packets are not copied to a cloud log sink.
Security events use fixed-size local counters rather than one event per request. The application, reverse proxy,
system journal, and security-event files share a boot-persistent 64 MiB local quota with rotation and no remote
forwarder. Reaching 48 MiB disables admission; reaching 64 MiB installs a higher-priority host rule that drops new
and established public TCP 443 traffic before the reverse proxy and application, while leaving IAP recovery access.
A missing, stale, unreadable, reset, or over-limit log counter leaves public TCP 443 disabled at boot.

Only closed audit segments—not firewall, proxy, application-request, or system logs—may enter the pilot audit
bucket. The one-shot uploader has a separate boot-persistent 256 MiB cumulative counter, refuses the next object
that would exceed it, and triggers admission stop. A missing or invalid upload counter prevents token minting. Thus
continuous or distributed requests can consume at most 1 GiB of response traffic, 64 MiB of local logs, and zero
request-generated cloud-log ingestion; audit uploads can consume at most 256 MiB. The saved plan must price those
maxima plus the separately capped backup traffic and fixed resources at worst published regional rates. If their
sum, including billing-reporting delay through automatic stop, is not at or below $25, the apply is no-go.

## Data flow and storage

```text
pilot owner -> HTTPS -> reverse proxy -> loopback Studio process -> fresh SQLite file
                                                |                    |
                                                |                    `-> encrypted backup handoff
                                                `-> signed short job -> dedicated runner -> disposable worktree

append-only audit export -> pilot-only log bucket
backup handoff -> write-only backup identity -> pilot-only backup bucket
```

The application writes an append-only, hash-chained audit spool to a root-owned handoff directory. The same one-shot
uploader described in the identity matrix sends closed audit segments to the pilot log bucket with the 15-minute
backup/audit-writer token. It never gives the Studio or runner process a cloud credential. A segment is retained
locally until its exact object generation and SHA-256 digest are verified; an upload or verification failure blocks
admission rather than dropping audit history.

Backups use seven predeclared immutable slots, one for each possible pilot day:
`backup/day-1.sqlite.enc` through `backup/day-7.sqlite.enc`. The reviewed upload command derives the slot from the
integer pilot day in the fixed pilot record, rejects every name outside that exact allowlist, and sends
`ifGenerationMatch=0`. A successful create therefore cannot overwrite an existing slot; a repeated backup for that
day fails closed, because the writer has neither object-delete nor object-overwrite permission. Before admission on
the following day, the operator records the created object's exact allowlisted name, numeric generation, SHA-256
digest, and pilot-day number in the root-owned backup manifest. Missing a day's slot is a blocking backup failure,
not permission to reuse another name. This gives the seven-day pilot up to seven restorable backups without a
mutable object name, listing permission, wildcard restore grant, or runtime IAM change.

Restore is a recorded, incident-owner-only recovery action while Studio and the runner are stopped. The backup
manifest supplies one exact name from the seven-name allowlist, its integer pilot day, exact numeric object
generation, and SHA-256 digest. The reviewed restore command rejects duplicate day entries, a name/day mismatch,
anything outside the allowlist, and any slot not already recorded by the successful create evidence. The incident
owner mints the restore reader's 15-minute token and makes a media-download request for that exact name with its exact
`generation` query parameter and the same value as an `ifGenerationMatch` precondition. The command rejects a missing
or nonnumeric generation, an HTTP precondition failure, response metadata whose name or generation does not equal the
manifest, or a digest mismatch. Thus the predeclared IAM condition bounds the possible object names, while the
manifest, request, and verification select one immutable backup; the policy `etag` is never used for object selection.

The encrypted object is streamed into the reviewed restore command, scanned, restored to a new file, and the token
and temporary input are erased before services restart. Services remain stopped until the token expires and a
permission probe proves that neither human identity can directly read or alter the bucket policy. The independent
review must expand and compare the writer, restore-reader, token-creation, IAP, OS Login, and verifier permissions;
any persistent key, VM cloud credential, runtime IAM edit, or restore identity able to expand its own access is a
blocker.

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
5. The 1 GiB public-response ceiling, 1 GiB combined operator/backup ceiling, 64 MiB local-log ceiling, 256 MiB audit
   upload ceiling, zero public-request cloud-log ingestion, and worst plausible cost during billing-reporting delay
   remain within $25 even if the HTTPS endpoint is continuously attacked.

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
7. Create day 1's immutable backup with `ifGenerationMatch=0`, prove a second write to that slot fails, restore it
   only through its recorded name/generation/digest manifest, credential-scan and household-data-scan it, and test
   workspace and audit export/removal.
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
