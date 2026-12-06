# Trainer V1: what "done" means

Project 12 ("Ship Dieter Trainer V1"), actions 72 (done definition) and 76 (later-list). A proposal written by a
scheduled Claude run on Dec 4, 2026: **Curtis to check** the checklist and the later-list, then say yes or change it.
Until he does, nothing here changes a page.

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
| 1.4 | When sync breaks (token expired, Strava down), it shows on the Log page and in `studio_recent_errors`, not silently. | check: confirm an expired token produces a visible message, not just an empty week |
| 1.5 | Strava connect/disconnect live in `apps/trainer/`, not the old shared app. | built (Dec 6: connect, callback and disconnect moved to `apps/trainer/routes.py`, token swap in `strava.py`) |
| 1.6 | COROS as the source for new runs works end to end, or is clearly marked "not yet". | check (`docs/coros_plan.md` step 2: compare one run from both sources) |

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
| 3.4 | The old coach code (`trainer_coach_grants`, old `/apps/trainer/coach` pages) is retired. | to do: retire the routes; leave the table in place (database changes stay additive) |
| 3.5 | The temporary "full view" for one coach is removed once the real coach view is enough. | to do, **his call** on when |
| 3.6 | "Coach search": finding a coach by name. | proposed **out of V1**: invite links already cover it, and searching other people's accounts is a privacy question. See later-list. |

### 4. Feels finished (action 75)

| # | Done when | Status |
| --- | --- | --- |
| 4.1 | Every menu item has a clear name and a page that makes sense with no data yet (a friend's new account). | check: walk each page as a new account with no Strava |
| 4.2 | Pages that exist but aren't on the menu (Rides, Invites, Labels) are reachable from somewhere sensible, or removed from V1 on purpose. | check |
| 4.3 | No errors in `studio_recent_errors` from Trainer pages for a week of normal use. | check (none today) |
| 4.4 | The welcome page and the landing page describe what's really there. | check |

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

## Order of work for what's left

1. Checks that need no change (1.4, 1.6, 4.1 to 4.4): a Claude run walks them and notes what it found on project 12.
2. Moves with no visible change (1.5, 3.4): one pull request each.
3. Anything 4.x turns up that changes how a page looks: a Studio report for his yes first.

## Decisions for Curtis

1. Is this checklist the right size for V1 (anything to add or drop)?
2. Coach search: out of V1, as proposed?
3. When should the temporary full coach view be removed?
