# COROS first: one run, one check-in, one log entry (Studio #184)

## What he wants

A watch run is processed once, from COROS. Strava's copy of a watch run waits and is used only if COROS never
delivers it. A run he has answered about is never asked about again. A race day (warm-up, race, cool-down) is one
session: one check-in, one note that covers all of it, one entry in the log with totals. COROS runs show up soon
after the watch syncs, without him opening a page.

## Decisions already made (Dec 12, via Claude)

- No Strava "doorbell": COROS intake runs on its own schedule, not when a Strava webhook arrives.
- The schedule rides on Cloud Scheduler's `dieter-notify-tick`, moved from hourly to every 15 minutes in
  `.github/workflows/deploy.yml`. That is a deploy.yml change, so its pull request carries the `hold` label and
  waits for his merge. No new always-on process and no instance kept warm.
- Each COROS pass has a time budget (about 60 s). Users it doesn't reach go first next time (oldest-checked first).
  No parallel fetching for now.
- Runs less than about 60 minutes apart on one day are one session in the Trainer log and run pages, with distance and
  time totals; each piece still opens on its own. Per-run speed analysis stays as it is.

## Phases

1. **One check-in per run and per session** (this pull request). `apps/trainer/sessions.py` groups a day's runs (a run
   starting less than 60 minutes after the previous one ended joins its session) and treats a COROS run and its
   linked Strava copy as one run. `recovery.check` asks once per session, an hour after its last run ended, and says
   "How did today's race feel?" when a run is labelled a race. A piece that arrives later joins the session's check-in:
   an answer already given covers it, and an unanswered question is reworded in place without a second push.
   `trainer_save_run_reflection` leaves replaced copies out and saves one note on every run of the session; when he ran
   at separate times that day it asks for the start time.
2. **Hold Strava copies of watch runs.** A Strava activity recorded on a COROS watch (its device name, or a start and
   distance matching a COROS run) is kept but marked held: no speed points, no check-in, not in the log. When the COROS
   copy arrives it takes over as today (`coros.bring_in`). If none has arrived after the waiting period (3 hours,
   `strava.HOLD_HOURS`: on Dec 12 COROS listed the race runs at 15:54 UTC and Strava sent them at 15:54-15:56 UTC, so
   the two arrive together once the watch syncs and 3 hours leaves room for hourly passes), the held copy is released
   and processed as before (Studio #107) by the Trainer tick or a page view's catch-up (`Sync.release_held`).
   Activities COROS never records (Zwift and the like) are not held, and nothing is held while COROS isn't connected.
   Held copies are kept with `strava_deleted_at = 'held for COROS'` and `strava_held_until`, so every part of Trainer
   that already leaves out deleted and replaced copies leaves them out too.
3. **COROS on a schedule.** `/cron/notify-tick` runs a COROS pass for every connected user inside the time budget,
   oldest-checked first, and new activities go to the front of the FIT budget ahead of #153's history backfill. The
   page-view pass stays as a fallback. The same tick releases held Strava copies whose wait is over. Everything else
   the tick does is checked to be safe at four runs an hour (notifications are keyed, so a repeat refreshes rather than
   duplicates).
4. **Every 15 minutes** (held pull request). `deploy.yml` sets `dieter-notify-tick` to `*/15 * * * *`,
   America/Phoenix. Its own pull request, labelled `hold`, for him to merge.
5. **Sessions in the log.** The Trainer log and run pages show a session as one entry with totals (distance, time),
   its pieces listed and each one still opening its own page.
6. **COROS day fix.** `tr_coros_activities.day` showed 2026-11-28 for the Dec 11 run; find where the day is taken
   and use the activity's own local start.

## Not changing

- Thanksgiving, per-run speed analysis, #153's backfill limits for history (only new runs move ahead of them).
- Past check-ins: check-in 8 (the repeat question about Dec 11) was already closed by a newer question, so nothing
  of his is copied or invented.

## How he'll check

After his next watch run: one check-in, asked once, and the run once in the log. On a race day: one "How did today's
race feel?", and his answer shows on the warm-up, the race and the cool-down.
