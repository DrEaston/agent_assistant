# Google Calendar for Scheduler

Studio #97. This plan connects Assistant's existing Scheduler to Google Calendar. Dieter-created time blocks go
to a separate calendar named **Dieter**, as Curtis chose. Existing Google events are read only to help avoid
conflicts. Gmail is not part of this work.

## What success looks like

- Scheduler has one **Connect Google Calendar** action. After the one-time Google approval, the connection keeps
  working without another sign-in after seven days.
- A dated and timed Scheduler block appears on the separate Dieter calendar on Curtis's phone.
- Editing that block in Dieter updates the same Google event. Completing, deleting, or removing its time in
  Dieter removes that event.
- Dieter can see busy times from calendars in the connected Google account when suggesting a time, but never
  changes or deletes events it did not create.
- A disconnected or temporarily failing Google connection does not prevent Scheduler from saving its own data.

## Boundaries

This belongs in `apps/assistant/`: Scheduler already owns the to-do and project planning experience. The Google
client will be a small module that other Assistant planning features can call later. No Google Calendar code goes
into Trainer, Kitchen, or the shared core in the first version.

The first version synchronizes single events initiated in Dieter. It does not import Google events as Dieter
to-dos, synchronize edits made directly in Google back into Dieter, create recurring events, add guests or Google
Meet links, send invitations, or use Gmail.

## Connection and permissions

Use Google's OAuth authorization-code flow with a signed, short-lived state value tied to the signed-in Dieter
user. Request offline access and explicit consent so Google returns a refresh token. Store one connection per
Dieter user and provide a Disconnect action that removes the stored token and connection metadata but does not
delete the Dieter calendar or its existing events.

Ask only for these Calendar scopes:

- `calendar.app.created`: create and manage the separate Dieter calendar and the events on it.
- `calendar.events.readonly`: read existing events from the connected account for conflict checks.

This combination avoids permission to write events on Curtis's other calendars. On first connection, find an
app-created calendar previously recorded for this user or create a secondary calendar named Dieter, then save its
Google calendar ID. Do not silently adopt a calendar merely because its display name is Dieter.

Store the refresh token encrypted with a dedicated `DIETER_GOOGLE_CALENDAR_KEY` Fernet key supplied by Secret
Manager. Never log authorization codes, access tokens, refresh tokens, event descriptions, or Google API response
bodies. Client ID and client secret also come from environment variables. Access tokens remain in memory only;
refresh them just before calls when necessary.

## Data model

Add Assistant-owned tables, created on first use:

- `assistant_google_calendar_connections`: Dieter user ID, encrypted refresh token, scope set, Google calendar ID,
  connection timestamps, and last safe-to-display error code/time.
- `assistant_google_calendar_events`: Scheduler item ID, Dieter user ID, calendar ID, Google event ID, last synced
  version/time, and sync status.

Extend Scheduler items additively with a local start time, end time, and IANA time-zone name. Untimed dated to-dos
remain ordinary Dieter items and do not create Google events. Validate that the end is after the start and retain
America/Phoenix explicitly rather than relying on the Cloud Run server's clock.

Every inserted Google event carries `extendedProperties.private.dieter_scheduler_id` and a schema/version marker.
Before update or delete, require all three to match: the stored calendar ID, stored event ID, and the private Dieter
marker. A missing or mismatched marker is treated as a detached mapping; Dieter leaves the Google event alone and
shows a reconnect/resync message.

## Synchronization behavior

Keep Scheduler as the source of truth. A create or edit first commits locally through the existing database backup
path, then attempts Google synchronization. If Google is unavailable, keep the local change and mark it pending.
Retry pending work on the next relevant page load or Scheduler operation; make inserts idempotent so retries cannot
create duplicates.

Use the stored Google event ID for updates and deletes. A Google `404` detaches the stale mapping and allows one
safe re-create for a still-timed local item. Authentication failures mark the connection as needing attention.
Rate limits and temporary server errors remain pending with bounded retries; user-facing messages contain no Google
payload or token data.

Completing or deleting an item, or changing it back to an untimed to-do, requests deletion of its tagged Google
event. If that call fails, retain a small tombstone mapping so a retry can finish without restoring the local item.
Disconnect never performs a bulk delete.

## Reading conflicts

For the second phase, query only the requested planning window with `singleEvents=true`, bounded time limits, and
pagination. Reduce results immediately to busy intervals; do not persist titles, descriptions, attendees, or
locations from Curtis's calendars. All-day events count as busy for the day. The separate Dieter calendar may be
excluded from the read query because its local blocks are already known.

Conflict reading initially supports suggestions and warnings; it does not move a block automatically. If a user
chooses an overlapping time, Dieter can save it after a clear warning.

## Scheduler experience

Add a compact Calendar connection row to Assistant's To-dos page: disconnected, connected to Dieter, or needs
attention. Timed items display their local start and end and link to the Google event when one exists. The add/edit
flow needs a time-and-duration choice in addition to the existing optional date; its exact compact interaction is
the remaining Curtis decision before implementation.

Do not expose token details, Google account identifiers, or raw synchronization errors in the page.

## Curtis's one-time Google Cloud setup

These steps happen only when the implementation is ready:

1. Open Google Cloud Console and select the existing Dieter project.
2. In **APIs & Services > Library**, enable **Google Calendar API**.
3. In **Google Auth Platform > Branding/Audience**, configure an External app with the Dieter name and the support
   and contact email requested by Google.
4. Add the two scopes listed above. Do not add Gmail scopes.
5. Set the app's publishing status to **In production**, not **Testing**. Testing-mode refresh tokens can expire in
   seven days. A private, unverified production app may show a one-time unverified-app warning.
6. In **Clients**, create a **Web application** OAuth client. Add the exact redirect URI
   `https://askdieter.ai/apps/assistant/google-calendar/callback` (and the preview redirect only while testing a
   preview).
7. Put the client ID, client secret, and a newly generated Fernet encryption key into the deployment's existing
   secret path as `DIETER_GOOGLE_CALENDAR_CLIENT_ID`, `DIETER_GOOGLE_CALENDAR_CLIENT_SECRET`, and
   `DIETER_GOOGLE_CALENDAR_KEY`. Do not paste them into Studio, chat, GitHub, or a repository file.
8. Deploy, open Assistant > To-dos, choose **Connect Google Calendar**, pass the one-time warning with
   **Advanced > Go to Dieter**, and approve only the Calendar permissions shown.

The implementation pull request will repeat these instructions and include the preview callback URI generated for
that pull request so setup does not rely on guesswork.

## Delivery order

1. **Time blocks and connection.** Add the local time model, connection store, encrypted OAuth flow, separate
   calendar creation, connection status, and disconnect. Mock all Google calls in tests.
2. **Write synchronization.** Insert, update, and safely delete only tagged Dieter events. Add pending state,
   idempotent retries, tombstones, and tests for authentication, 404, rate-limit, and network failures.
3. **Conflict reading.** Read bounded busy windows from existing calendars, surface conflicts without saving
   private Google event details, and add suggestion/warning tests.
4. **Live check.** After Curtis completes the one-time Cloud setup, connect the production account, create/edit/
   delete one test block, confirm it on the phone calendar, and confirm the connection still refreshes later.

Each delivery step is its own small pull request after this plan. No step begins until the preceding pull request
is merged, and the time-entry decision is answered before step 1 changes the page.

## Tests and observability

Unit tests cover signed state validation, per-user isolation, encryption at rest, scope and authorization URLs,
calendar creation, event tagging, safe update/delete guards, time zones, idempotent retries, tombstones, disconnect,
and conflict reduction. HTTP is always mocked; tests need no Google account or secret.

Log only operation names, Dieter-local numeric IDs, status classes, and retry decisions. Add a sanitized connection
health result for live verification. The full repository test suite must pass before every merge.

## Remaining decision

How should a Scheduler time block be entered on the phone?

1. **Start time plus duration (recommended):** choose a start and a compact duration such as 30, 60, or 90 minutes.
2. **Start and end times:** choose both clock times for every block.

Either choice stores explicit start and end times; it changes only the add/edit interaction.
