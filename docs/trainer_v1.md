# Trainer V1: what "done" means

Project 12 ("Ship Dieter Trainer V1"), actions 72 (done definition) and 76 (later-list). Written by a scheduled
Claude run on Dec 4, 2026; Curtis approved it as written that day (coach search left out of V1). Statuses last
brought up to date on Dec 14, 2026 (see "Where it stands" at the end).

Trainer V1 is the smallest Trainer that is (1) good enough to use every day without hitting problems, and (2) able
to collect what the capstone (project 11, `docs/capstone_plan.md`) needs. It is **not** the capstone's score itself,
and it is not every idea in `docs/trainer_plan.md`. When V1 is done, Trainer stops growing until something on the
later-list is picked on purpose.

Status key: **built** (live and in use), **check** (built, needs one look to be sure), **to do**.

## The V1 checklist

### 1. Runs arrive by themselves (action 74)

| # | Done when | Status |
| --- | --- | --- |
| 1.1 | A new Strava activity shows in the log within a few minutes, without pressing anything. | built (live sync; webhook events are stored and handled, `apps/trainer/strava.py`) |
| 1.2 | The Log page says, in one line, whether sync is on and when the last activity arrived. | built (`trainer_log.html` "Live sync" card) |
| 1.3 | Whole history is in (a year or more), with laps and splits filled in over time. | built (history import finished) |
| 1.4 | When sync breaks (token expired, Strava down), it shows on the Log page and in `studio_recent_errors`, not silently. | built (Dec 5: a "Strava stopped working" line on the Log page and an entry in `studio_recent_errors`; runs dropped after 5 tries are listed too) |
| 1.5 | Strava connect/disconnect live in `apps/trainer/`, not the old shared app. | built (Dec 6: connect, callback and disconnect moved to `apps/trainer/routes.py`, token swap in `strava.py`) |
| 1.6 | COROS as the source for new runs works end to end, or is clearly marked "not yet". | built (checked live Dec 14): COROS was reconnected Dec 8; every activity Dec 8-13 arrived from COROS with its Strava copy linked to it (one run, `apps/trainer/sessions.py`), Strava events now say "held for COROS", and the newest session in the log is a COROS one. |

### 2. The week he actually uses

| # | Done when | Status |
| --- | --- | --- |
| 2.1 | This week shows planned sessions next to what happened, with strides and strength as their own items. | built (`/apps/trainer/week`) |
| 2.2 | The usual week fills a new week in one tap; moving or deleting a session is one tap. | built (`/usual`, `/week/fill`, session edit) |
| 2.3 | The Sunday check-in works. | built (`/checkin`) |
| 2.4 | The calendar feed works and the link can be renewed. | built (`/trainer-calendar/<token>.ics`) |
| 2.5 | Each run has its own page: map, pace graph, reps with times, speed points. | built (`/run/<id>`) |

### 3. Coach and athlete (action 73)

| # | Done when | Status |
| --- | --- | --- |
| 3.1 | An athlete invites a coach with a link; the coach accepts; either side can stop at once. | built (`apps/trainer/coach.py`, `tests/test_trainer_coach.py`) |
| 3.2 | A coach writes a workout; it waits on My coach until the athlete takes it or declines it. | built |
| 3.3 | The coach never sees the athlete's runs or paces (Strava's terms). | built and tested |
| 3.4 | The old coach code (`trainer_coach_grants`, old `/apps/trainer/coach` pages) is retired. | built (Dec 7: old routes and APIs retired; the table stays in `database.py`, since database changes stay additive) |
| 3.5 | The temporary "full view" for one coach is removed once the real coach view is enough. | built: the full view has an end date and switches itself off after 30 days (`FULL_VIEW_DAYS`); the current one ends Dec 27, 2026. Nothing to do unless he wants it ended sooner or extended. |
| 3.6 | "Coach search": finding a coach by name. | **out of V1** (his OK, Dec 4): invite links already cover it, and searching other people's accounts is a privacy question. See later-list. |

### 4. Feels finished (action 75)

| # | Done when | Status |
| --- | --- | --- |
| 4.1 | Every menu item has a clear name and a page that makes sense with no data yet (a friend's new account). | built (Dec 4 walk-through from the code; empty states and labels fixed Dec 6). Not seen as a real new account. |
| 4.2 | Pages that exist but aren't on the menu (Rides, Invites, Labels) are reachable from somewhere sensible, or removed from V1 on purpose. | built (Dec 6: Rides and Labels buttons on the Log page, Invites button on Log; "Coach" renamed "My athletes", his OK) |
| 4.3 | No errors in `studio_recent_errors` from Trainer pages for a week of normal use. | built (checked Dec 14): no errors from Trainer pages or tools Dec 4-14 |
| 4.4 | The welcome page and the landing page describe what's really there. | built: "Works with COROS" and "straight from your watch" are true now that 1.6 is |

### 5. What the capstone needs from Trainer

| # | Done when | Status |
| --- | --- | --- |
| 5.1 | Runs keep their streams (pace, heart rate, elevation, cadence, laps) and Relative Effort. | built |
| 5.2 | The blind labelling page works and labels are kept append-only. | built (`/apps/trainer/labels`) |
| 5.3 | The frozen detector (`capstone_v13.py`) stays unchanged (hash-checked in `tests/test_capstone.py`). | built |
| 5.4 | Every run keeps where it came from (`source`), so the capstone can follow Strava's data rules. | built |

**V1 is done when every row is built or checked**, except rows he moves to the later-list.

## Later-list: explicitly not V1 (action 76)

Good ideas, parked on purpose. Picking one up means a Studio report or a project action, not slipping it into a V1 fix.

- **The capstone score on the run page and in weekly load** (project 11's deliverable, built after its results).
- **Plans and training blocks** toward a race goal (`docs/trainer_plan.md` step 5).
- **Strength routines and an exercise player** (`trainer_plan.md` step 6).
- **Phone notifications** for sessions (Trainer's part of `docs/notifications_plan.md`) and the kitchen idle screen.
- **Rides as a full second sport** (`bike-plan`, pull request #70, still open).
- **Injuries, fitness and speed over time** (`docs/trainer_analysis_plan.md`).
- **Friends beyond a handful**: AI for friends on non-Strava runs, .FIT upload, Garmin (`docs/trainer_sharing_plan.md`
  steps 3, 5, 6). A proper read of Strava's and watch makers' terms comes first.
- **Coach search** and the coach seeing more than their own workouts.
- **COROS's own numbers** (threshold, training load, sleep, HRV) (`coros_plan.md` step 3).
- **Fueling taps** from `trainer_plan.md` (water tracking was dropped on Nov 28).

## Where it stands (Dec 14, 2026)

**V1 is done**: every row is built, except coach search, which he moved to the later-list. Trainer stops growing
until something on the later-list is picked on purpose.

The last three checks, done by a scheduled Claude run from the live data:

1. **1.6 COROS**: new runs come from COROS, and each Strava copy is linked to its COROS run rather than counted
   twice. One thing to watch, not a V1 row: older COROS history (June 2025 to April 2026, 287 activities) has its
   day but no start time yet, because those activities' files haven't been read.
2. **4.3 errors**: none from Trainer between Dec 4 and Dec 14.
3. **4.4 welcome and landing pages**: their COROS lines are now accurate. Not seen as a brand-new account.

His three decisions from the first version are settled: the checklist stands as written, coach search is out of
V1, and the temporary full coach view ends by itself (row 3.5).
