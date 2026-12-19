# Deeter rebrand and deeter.ai migration plan (Studio #264)

Status: phase 1 (name in copy) is built; phases 2 onward wait for Curtis. **No domain, DNS, redirect, OAuth,
webhook or other provider change is made by this plan. Each one needs Curtis to authorize the exact change.**

## What is decided

- The public product name is **Deeter** (Deeter Kitchen, Trainer, Studio, Academy, Music, Assistant). The orange
  dragon mascot stays. No visual redesign.
- Left alone on purpose (not user-facing, no reason to risk it): repo and folder names, `dieter.css` and other
  file names, database tables, code identifiers (`DieterActions`, `DieterMascot`, `DieterClip`), env var names
  (`DIETER_*`), the connector's protocol name (`dieter`), cookie names, signed-link formats, the helper's zip name.
- Thanksgiving (`apps/kitchen/thanksgiving/`) is its own service deployed from a tag. Its copy is not changed here;
  do it as its own change when he wants it.

## Inventory (what says "Dieter" today)

| Where | Example | Phase |
|---|---|---|
| Page text in `templates/` and `apps/*/templates/` | headings, crumbs ("Dieter" home link), empty states | 1 (done) |
| App manifests `apps/*/manifest.py` | titles, launcher labels | 1 (done) |
| A few server-built titles | Trainer join/landing title, playlist default title, calendar alarm text, memory page | 1 (done) |
| Chat/AI prompts, persona and connector tool descriptions | "Ask Dieter", tool descriptions the assistants read | 2 |
| Notification text (`core/notify`, push titles) | "Dieter" as sender | 2 |
| Public footers and contact | "askdieter.ai", `privacy@askdieter.ai` | 3 (domain) |
| Strava / COROS / Spotify / Google OAuth app names and redirect URIs | registered with each provider | 3 (domain) |
| MCP connector URL `https://askdieter.ai/mcp` in ChatGPT, Claude, Codex | connector registrations | 3 (domain) |
| Kitchen PC helper allowed origins | `helper/dieter_helper.py` | 3 (domain) |
| Thanksgiving service copy | `apps/kitchen/thanksgiving/` | separate |
| Docs, `CLAUDE.md`, `AGENTS.md` | agent-facing notes | 2 |

Stored data (reports with area "Dieter", old notes, saved chats) is not rewritten.

## Phases

1. **Name in copy (done).** Visible page text, app titles and launcher labels say Deeter. URLs, file names and
   data are unchanged. Rollback: revert the pull request.
2. **Name in the assistants and messages.** AI prompts and persona text, connector tool descriptions, notification
   sender text, agent docs. Check that tool names and arguments (what ChatGPT/Claude call) do not change.
3. **deeter.ai added beside askdieter.ai (needs Curtis's go for each step).** Serve both hostnames from the same
   Cloud Run service. `askdieter.ai` stays the canonical address until the last step. Nothing is deleted.
4. **Switch the canonical domain (needs his go).** Redirect askdieter.ai to deeter.ai only after the checklist
   below passes on both names. Keep askdieter.ai for good (old links, signed links, connectors).

## Migration checklist (run on the preview copy first, with both hostnames)

- **Sessions and cookies:** sign-in works on each hostname; cookies are per-host, so a login on one name does not
  carry to the other. Decide the cookie `Domain` deliberately; test sign-out and expired sessions.
- **Redirects:** old paths (`/apps/...`, `/join/<token>`, `/trainer`, `/privacy`) keep working; use 301 only after
  the new name is proven, 302 first. Check POST and Range requests are not broken by a redirect.
- **OAuth callbacks:** Strava, COROS, Spotify, Google, and Dieter's own sign-in each have registered redirect URIs
  (`STRAVA_REDIRECT_URI` etc.). Add the new URI beside the old one at each provider; never replace first.
- **Webhooks:** Strava and any other provider webhook subscriptions point at a URL; confirm the old URL still
  receives events, then add the new one.
- **Service worker and push:** a service worker and push subscription belong to one origin. Users on deeter.ai
  start with none: they must re-subscribe. Old-origin subscriptions keep working while askdieter.ai serves.
- **CSP and CORS:** allowed origins in code (and the helper's `ALLOWED_ORIGINS`) list both hostnames.
- **MCP connectors:** `https://askdieter.ai/mcp` stays valid. Each assistant's connector (ChatGPT, Claude, Codex)
  is re-added with the new URL by Curtis only when he chooses; OAuth tokens are per-host.
- **Signed links:** invite links, calendar feeds, share cards and `core/internal.py` signed calls keep verifying on
  both hostnames; links already sent must not break.
- **Email:** the privacy contact address is a mailbox on the old domain; a new mailbox is a cost to ask about.
- **Tests:** run the suite and the phone smoke tests (#262) once with the old host and once with the new host;
  a rollback test sends a request to the old host after the switch and expects the same result as before.

## Needs Curtis before it happens

- Buying or pointing deeter.ai (money, DNS).
- Any provider registration change (OAuth, webhooks, connectors).
- Any redirect from askdieter.ai.
- Anything that changes how a page looks beyond the name.

Coordinate with #236 (public-app readiness): that plan owns beta sign-up, privacy and terms wording; this one owns
the name and domain only.
