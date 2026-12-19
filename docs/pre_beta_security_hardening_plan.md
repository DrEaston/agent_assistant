# Pre-beta security hardening

Studio report #285 (Dec 18, 2026). Before external Kitchen beta users are invited, close the known production,
preview, server-side fetching, and AI-output security gaps without increasing cloud spend or interrupting the
existing Strava, Spotify, or Codex integrations.

## Intake and boundaries

This is hardening of shared infrastructure, not a new app. Shared network and AI-output protections belong in
`core/`; deployment and preview controls stay in their existing scripts and workflows. Kitchen should only need to
call the shared helpers. Another app reuses URL protection by calling the same validated fetcher and reuses safe
AI rendering by passing model output through the shared sanitizer.

The work uses the existing Google Cloud project and Secret Manager. It does not create a paid service, change
usage-credit settings, expose secret values in logs or fixtures, or put production user data in a public preview.
Cloud observations and secret values remain private; the public repository records only names, intended bindings,
and synthetic test evidence.

The deploy, undo, and automerge workflows remain safety-critical. Any pull request changing one of them is labelled
`hold` and waits for Curtis to say `merge <number>`. Other high-risk phases require the existing independent review
for their exact head commit and merge through `automerge`, never directly by their builder.

## Verified repository findings

- Production deploy currently preserves the Cloud Run service's existing identity and secret configuration rather
  than explicitly pinning the runtime service account. The PowerShell deploy helper has a runtime-service-account
  parameter but the GitHub production workflow does not pass one.
- The preview workflow describes its data as a read-only copy of live data and deploys tagged revisions on the
  shared `dieter-preview` service. Read-only prevents writes; it does not make personal production data safe to
  publish on a publicly invocable URL.
- `scripts/deploy_cloud_run.ps1` copies `DEMO_MODE` into a deployment when it is present in the caller's environment.
  Production therefore needs an explicit false/unset rule instead of inheriting workstation or workflow state.
- `core/media/fetch.py` already validates DNS results, rejects non-global addresses, checks every redirect manually,
  limits size, and uses a timeout. It is a good starting point, but the repository has other server-side URL clients;
  every user-controlled fetch entry point must be inventoried and routed through one policy rather than assuming the
  media helper covers recipe import.
- Preview and production workflows currently use source deploys. Preview isolation must therefore cover both the
  database/bootstrap variables and the preview runtime identity, not only remove one bucket name from a command.

## Security invariants

1. A production revision explicitly runs as
   `dieter-prod-runtime@recipes-442702.iam.gserviceaccount.com` and receives the three named credentials only through
   Secret Manager references.
2. A rollout never configures the same environment variable as both plaintext and a secret reference. The migration
   first verifies the secret version and runtime access, then updates secrets while removing plaintext variables in
   the same Cloud Run update, and verifies all three integrations before deleting or disabling anything old.
3. Production explicitly removes `DEMO_MODE`; authentication and ownership tests prove that setting it accidentally
   cannot create a bypass. Demo behavior, if retained for local synthetic tests, is fail-closed outside that context.
4. A public preview contains invented seed records only, uses a preview-only bucket/database and runtime identity,
   and has no production data-bucket access. Preview OAuth/integration credentials remain absent.
5. User-controlled outbound fetches accept only HTTP or HTTPS according to the caller's need, resolve every host,
   reject every non-global result (including loopback, private, link-local, IPv6 local ranges and cloud metadata),
   re-check every redirect hop, cap redirects, time, and bytes, and fail closed on mixed public/private DNS answers.
6. Non-owner AI use stops before a provider call when the configured shared daily cap is exhausted. Owner use and
   existing per-user caps remain separately visible; an unavailable meter fails closed for non-owners.
7. Rendered AI markdown never causes a browser request to an arbitrary model-supplied image URL. External image
   syntax and equivalent raw HTML are stripped or rendered as inert text while ordinary links and Dieter-owned media
   continue under an explicit allowlist.

## Phases

### 1. `plan` — agree on boundaries and rollout order

This document. It records the observed code paths, invariants, phase ownership, tests, rollback points, and live
checks. No account, workflow, or runtime setting changes in this phase.

### 2. `deploy-secrets-demo` — pin production and migrate secrets safely

- Add the explicit production runtime service account to every production deploy path, including the GitHub workflow
  and PowerShell helper. Add static tests that fail if a production path omits or changes it.
- Teach the deploy helper to require existing Secret Manager versions for `CODEX_WORKER_TOKEN`,
  `STRAVA_CLIENT_SECRET`, and `SPOTIFY_CLIENT_SECRET`, grant only the runtime identity access, set their
  `secretKeyRef` mappings, and remove the same plaintext environment keys atomically.
- Explicitly remove `DEMO_MODE` from production. Inventory its call sites and add authorization/ownership regression
  tests proving that neither production nor an accidental truthy value exposes a demo identity or bypass.
- Use a staged live rollout: snapshot configuration without values; verify enabled secret versions and IAM; deploy;
  exercise signed health checks for Codex, Strava, and Spotify; then verify Cloud Run reports secret-backed types and
  no plaintext keys. On failure, restore the prior revision's traffic without printing or copying a secret.

Because this phase changes `deploy.yml`, its pull request stays on `hold` until Curtis explicitly names it to merge.
Cloud verification requires a connector/PC session with authenticated `gcloud`, but code and synthetic tests remain
public and secret-free.

### 3. `preview-isolation` — replace live data with synthetic preview data

- Give preview its own least-privilege runtime identity and preview-only storage location. It must have no IAM access
  to the production data bucket or production secrets.
- Generate a deterministic, invented seed database during preview startup or deployment. Keep it small enough for
  phone smoke tests and reset it for each preview revision; do not derive it from a production export.
- Make preview deployment pass an explicit preview mode, storage location, and seed path. Refuse startup when a
  preview points at the production bucket/prefix or when expected preview-only configuration is absent.
- Update the pull-request comment to say the preview uses synthetic data. Test the deny rules, seed contents,
  isolation between previews, absence of production integrations, and cleanup.

This workflow change is high-risk but is not one of the three safety workflows; it follows independent-review
automerge. If IAM must be changed live, verify the preview identity cannot read the production bucket before making
the public preview link available.

### 4. `safe-fetch` — make one reusable SSRF-resistant fetch boundary

- Inventory every externally callable route/tool that accepts a URL, distinguishing user-controlled fetches from
  fixed provider API endpoints. Move the existing media rules into a shared `core` helper and route recipe import and
  other user-controlled fetchers through it.
- Permit only an explicit scheme set; reject credentials in URLs, ambiguous/invalid hosts, metadata hostnames,
  non-global literals, any non-global DNS answer, and DNS/connection mismatches. Disable automatic redirects and
  validate the resolved destination at every hop.
- Apply strict connect/read/total timeouts, redirect count, response byte cap, and caller-specific content-type caps.
  Stream responses so a dishonest `Content-Length` cannot bypass the cap.
- Test IPv4 and IPv6 loopback, RFC1918, link-local/metadata, encoded/literal variants, mixed DNS answers, DNS failure,
  a public-to-private redirect, redirect loops, slow responses, oversized bodies, and a normal public fetch. Network
  behavior is mocked; CI never probes a real private or metadata address.

### 5. `ai-guardrails` — cap non-owner AI use and neutralize markdown exfiltration

- Put the global daily non-owner admission decision beside the existing provider-call usage gates, using Dieter's
  timezone and the same auditable usage records rather than an in-memory counter. Configuration is a finite daily
  amount with a conservative default; zero disables non-owner calls, while an unset/invalid value fails closed.
- Check the global cap and the existing per-user cap before every provider call. Record a denial without sending a
  prompt or charging usage, and return one provider-neutral explanation. Owner behavior is unchanged.
- Centralize model-markdown rendering/sanitization. Remove external image markdown, reference-style images, HTML
  image/source elements, CSS URL loads, and unsafe schemes before HTML reaches a template. Permit ordinary safe
  links and explicitly approved Dieter-owned media without weakening template auto-escaping.
- Test cap boundaries, midnight reset, concurrent admissions, unknown usage, owner/non-owner separation, every model
  call path, markdown variants, raw HTML, malformed inputs, allowed local media, and ordinary links/text.

### 6. `live-verification` — prove the deployed boundaries

After all implementation pull requests merge, verify without exposing private data:

- the latest production revision names the pinned runtime identity, `DEMO_MODE` is absent, and the three environment
  entries are Secret Manager references rather than plaintext;
- Codex dispatch and authenticated Strava/Spotify status checks still work;
- a preview shows only the known synthetic identities and its runtime identity is denied access to production data;
- synthetic application tests show metadata/private redirects are refused before connection;
- a synthetic non-owner is denied at the global cap and external image markdown produces no external request;
- CI and deploy are green and recent production errors show no new failure in these paths.

Record only pass/fail evidence and resource names in Studio. If any live check fails, move traffic back to the last
known-good revision or disable the affected preview; do not weaken a boundary to make the check pass.

## Pull-request and dependency order

Each implementation phase is one pull request and begins only after the previous phase is merged and its required
live check is green. This avoids simultaneous edits to deployment, preview, and shared usage paths and gives each
high-risk head a reviewable boundary. The phase-2 safety-workflow pull request waits for Curtis; phases 3–5 use the
normal exact-head independent review. Phase 6 is verification and documentation, not a new feature approval.

## Done

The report is done only when all six phases are recorded complete, the three credentials are secret-backed with no
plaintext duplicates, production and preview identities/data are isolated, every user-controlled fetch uses the
shared SSRF boundary, non-owner AI calls obey the daily global cap, model markdown cannot trigger arbitrary external
image loads, CI and deployment are green, and the live checks above have evidence. Reopen if any deploy path drops
the pinned identity, a public preview can read production data, a new URL fetch bypasses the shared helper, or a new
AI renderer/provider path bypasses its guard.
