# deeter.ai connection and legacy URL plan (Studio #325)

This plan connects `deeter.ai` to the existing Deeter service without changing DNS, Cloud Run, providers, or
production routes until Curtis approves the exact step. It builds on the domain phases in Studio #264 and the
unpublished public-site work in Studio #324. It does not itself publish the product site.

## Verified state (December 20, 2026)

- Google Public DNS returns `dns1.registrar-servers.com` and `dns2.registrar-servers.com` as the authoritative
  nameservers for `deeter.ai`. That confirms Namecheap BasicDNS, rather than a separate DNS host, is active.
- The apex is a Namecheap URL redirect to `http://www.deeter.ai/`; `www` is a CNAME to
  `parkingpage.namecheap.com`. The domain is parked, not attached to Deeter, and HTTPS is not ready for the app.
- Mail uses Namecheap Email Forwarding. Public DNS has five `eforward*.registrar-servers.com` MX records and the
  apex SPF TXT record `v=spf1 include:spf.efwd.registrar-servers.com ~all`. These records must remain untouched.
- The `recipes-442702` Cloud Run service `dieter` is ready in `us-central1`. Its only custom-domain mapping is
  `askdieter.ai`; the mapping and managed certificate are ready. There is no `deeter.ai` mapping.
- The existing `askdieter.ai` mapping currently requires four apex A records (`216.239.32.21`,
  `216.239.34.21`, `216.239.36.21`, `216.239.38.21`) and four apex AAAA records
  (`2001:4860:4802:32::15`, `2001:4860:4802:34::15`, `2001:4860:4802:36::15`,
  `2001:4860:4802:38::15`). These are evidence about the existing mapping, not permission to copy them into
  `deeter.ai`: Cloud Run must first create the new mapping and return its required records.
- Production still registers the Strava and Spotify callbacks on `askdieter.ai`. The connector is
  `https://askdieter.ai/mcp`. Existing links, callbacks, cookies, push subscriptions, and connector tokens depend
  on that origin continuing to work.

## Non-negotiable compatibility rules

1. Keep `askdieter.ai` mapped and serving indefinitely. Do not remove its DNS, mapping, certificate, or provider
   registrations during this migration.
2. Preserve every MX and TXT record at Namecheap. The connection changes only the parking redirect and parking
   CNAME after the Cloud Run mapping supplies verified replacement values.
3. Do not redirect API, MCP, OAuth callback, webhook, signed-share, invite, calendar-feed, service-worker, or
   non-GET requests. A later browser-page redirect must be path-preserving and start as temporary.
4. Treat the two domains as separate origins. Existing host-only sessions, OAuth tokens, service workers, and push
   subscriptions do not automatically move. No shared parent cookie is possible across two different domains.
5. Keep production `/` behavior unchanged until Studio #324's publication gate is separately approved. Connecting
   a hostname and publishing the public homepage are separate releases.
6. No password, secret, provider credential, purchase, DNS edit, or Cloud Run mutation belongs in chat or in this
   plan pull request.

## Phases and approval gates

### 1. `verified_inventory` — complete

Record authoritative DNS, the Namecheap host records, mail records, the current Cloud Run service/mapping, and
origin-sensitive integrations. This document is the rollback checklist: before every later phase, export or
screenshot the full Namecheap Advanced DNS table and record the current Cloud Run mapping status.

### 2. `parallel_mapping` — explicit approval required

After Curtis approves this phase, add `deeter.ai` as a second custom-domain mapping to the existing `dieter`
service in `us-central1`. Do not alter `askdieter.ai`. Capture the new mapping's `status.resourceRecords` and wait
until Cloud Run reports what DNS it requires; do not infer them from the old domain.

Then make only the following Namecheap Advanced DNS edits:

1. Leave Mail Settings, all MX records, the locked SPF TXT record, and any other TXT records exactly as they are.
2. Replace the `@` URL Redirect record with the exact apex A/AAAA records returned by the new Cloud Run mapping.
3. Replace the `www` parking CNAME with the exact `www.deeter.ai` mapping target returned by Cloud Run. If Cloud
   Run does not return a supported `www` target, leave `www` parked until a separate mapping is created and ready.
4. Use Namecheap's existing 30-minute TTL during validation. Do not enable DNSSEC or Dynamic DNS as part of this
   change.

The worker performing this phase must put the generated record table (Type, Host, Value, TTL) in the Studio note
before the DNS edit. Curtis approves that exact table, not this plan's description. Verify through at least two
public resolvers, then wait for Cloud Run's `DomainRoutable`, `CertificateProvisioned`, and `Ready` conditions.

Rollback: restore the saved `@` URL Redirect and `www -> parkingpage.namecheap.com` records. Leave the mail records
alone. The new mapping can remain harmlessly pending until DNS is restored; remove it only with separate approval.

### 3. `dual_host_validation` — no canonical switch

With both domains serving the same revision, keep `askdieter.ai` canonical and test `deeter.ai` directly:

- HTTPS certificate, HTTP-to-HTTPS behavior, signed-in and signed-out `/`, login/logout, expired sessions, and CSRF;
- Studio #324 product routes only in the environment where they have separately been approved for publication;
- legacy deep links and signed recipe/share/invite/calendar URLs on `askdieter.ai`;
- `/mcp`, OAuth discovery/authorization/token routes, and existing connectors on `askdieter.ai`;
- Strava, Spotify, COROS, Google sign-in/calendar, and webhook callbacks without changing their old registrations;
- CSP, CORS, allowed-host/origin checks, Kitchen PC helper origins, static assets, manifests, service-worker scope,
  push subscription behavior, and installability on each origin;
- privacy/terms/contact links, canonical tags, robots and sitemap behavior, and no accidental indexing before the
  publication approval.

Use a new sign-in on `deeter.ai`; never promise that an `askdieter.ai` session transfers. Check recent production
errors after the smoke test. A failure rolls back DNS as described above while `askdieter.ai` remains available.

### 4. `canonical_switch` — separate approval after #324 publication readiness

Only after dual-host validation passes and Curtis approves the public homepage release may application-generated
browser links use `deeter.ai`. Add new OAuth callback/provider URLs beside the old URLs and prove each one before
changing defaults. Add a new MCP connector separately; keep `https://askdieter.ai/mcp` working and registered.

If browser redirects are desired, start with a path-and-query-preserving 302/307 allowlist for ordinary GET/HEAD
pages. Exclude `/mcp`, OAuth and provider callback paths, webhooks, signed and invite URLs, feeds, service-worker
assets, manifests, APIs, and every non-GET request. Do not replace this with a blanket domain redirect. Move
canonical tags, sitemap and indexing only with the separately approved Studio #324 publication change.

Rollback: stop emitting the new canonical host and remove only the new page redirect rule. Old provider URLs,
connectors, DNS, Cloud Run mapping, and `askdieter.ai` service remain intact, so clients can immediately return to
the old origin.

## Completion criteria

This planning report is complete when Curtis has the verified inventory, phased approvals, exact method for
obtaining (rather than guessing) Namecheap records, compatibility tests, and rollback. The live migration is
complete only after all four phases pass, both domains remain healthy, approved public routes are live, production
errors are clean, and the legacy domain and origin-sensitive endpoints are still verified.
