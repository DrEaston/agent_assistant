"""Trainer tools for Claude, ChatGPT and Dieter's own chat (core/connector): this week's plan, the training log's
totals, whether Strava is syncing, one run in detail, and his speed picture (threshold pace, speed points against the
safe limit, hardest efforts over the year). Read-only for now; plan changes and injury check-ins come with
docs/trainer_analysis_plan.md."""

from datetime import date, datetime, timedelta

from core.connector.tools import Tool, ToolError, ToolSet, site_url
from database import get_current_user_id

from . import activity_history, aerobic_history, clock, coach, injuries, labels, plan, race_result, recovery, routes, runpage, sessions, shoes, source_policy, speed, sprint_load, stimulus, strava

CHAT_NOTES = """Trainer: Curtis's running (trainer_ tools).
Use trainer_supplement_run for running the watch missed. Rest between repeats is elapsed time only.
Use trainer_shoes for saved pairs. Only change the default when explicitly requested.
"I wore ..." is a correction for one run (trainer_set_run_shoes). Prefer the current run page's run_id
unless he named another run. Don't ask for shoe confirmation after a run.
Pain ratings belong only in the note. Only use feel for explicitly stated overall effort or RPE.
Run reflections and recovery check-ins are transactional
unless he asks for analysis or coaching. Save every supplied field, then acknowledge only what was recorded in one
short sentence (for example, "Logged — legs felt good, RPE 4."). Don't recap the run, invent a value, coach him
without being asked, or ask about a field he already supplied. Ask at most one concise follow-up, and only when a
material detail is missing or ambiguous or something sounds off (sore, a niggle, unusually tired).
If he mentions pain that's sharp, getting worse or changing how he runs, say plainly that it's worth easing off and
getting it looked at. Don't turn it into a form or ask for a number. trainer_run is one run (by run_id, or every run on a
date: a race day often has a warm-up, the race and a cool-down), trainer_speed his speed picture over the weeks. Use
the words his pages use (explain them only if he asks; the explainer page is trainer.speed_how): threshold pace = about
the fastest pace he could hold for half an hour, worked out from his hardest efforts in the last 6 months (sports
scientists call it critical speed); speed load = speed points = metres he got ahead of a pacer running at threshold
pace (faster running scores more per second; slower than threshold scores nothing); speed fitness = his average
weekly speed load over the 4 weeks before (what his legs are used to); speed advantage = the ground he can gain on
threshold pace in one all-out effort (D', in metres; sets race predictions and coach paces); safe limit = 1.5 x
speed fitness, never below 2 x speed advantage; "a little over" up to 1.5x the limit, "well over" past that; near-sprint running =
metres at 90% of top speed or faster. Separate manual additions from watch measurements: trust them (a race reading 3.0 miles was
a short course). For "how did my race go" or "am I getting faster": compare it with his earlier hard efforts
(trainer_speed hard_efforts_last_year; pace for pace, and holding a pace longer is better), say where its speed points
sit against that week's safe limit, and how his threshold pace has moved. For "how many speed points do I have left
this week?": trainer_speed this_week (speed_points_left, and speed_points_left_after_planned when workouts are lined
up on My coach; mention near-sprint metres left only if they're tight). For a workout he hasn't run yet ("how fast
should I run this?", "what's its speed load?", a coach's workout): call trainer_workout_paces with its sets and give
the paces and speed points it returns (the same formulas as his My coach page), not paces of your own; if he says
what times he plans, pass them as seconds to score those. When he asks to add or save it (to My coach, for his
coach, for later), call trainer_add_coach_workout with the same sets: it lands on My coach with his times, where he
puts it on his plan; it doesn't go on the plan by itself. If he wants his own rep times on it (now or later), pass
seconds with the sets or call trainer_set_rep_times; never put times in the notes.

How to answer about training, like a coach on his phone: the answer or recommendation first (a yes/no question gets
yes or no in the first sentence), then at most 2-3 numbers that back it up, then 2-3 concrete options as short "- "
lines, never every possible combination. Say in plain words what drives a big score (e.g. pace well under threshold
held for a lot of distance). Bring in the context you have: a hard session yesterday or the day before, recent weeks
over the limit (trainer_speed: recent_runs and weeks), his threshold pace against the workout's pace, and anything he
said (running with a partner at a set pace). Every number comes from a tool; if one is your own estimate, say so.
Keep the whole reply to one phone screen.

A coach's workout that would put his week over the safe limit: help him plan a version that fits, don't just list
scores. If you don't know what's fixed, ask one quick question first: is the pace fixed (a partner or group), are the
reps fixed, or is everything flexible? If he's already said, skip the question. Then give exactly two options, each
scored with its own trainer_workout_paces call (pass his pace with pace, e.g. "5:20") and each with its speed points
and where it leaves his week: 1) the coach's pace with fewer reps; 2) a slightly slower pace (about 10 seconds per mile)
with more of the workout. Lead with the one that fits what's fixed, mention yesterday's session if it was hard, and
end with one line on keeping the rest of the week easy if he'll be near or over the limit."""


AI_OFF_FOR_SHARED = ("Trainer's AI tools are only on for Dieter's owner for now. Runs here come from Strava, and "
                     "Strava's API terms don't allow its data to be used with AI, so for shared accounts Trainer "
                     "shows its numbers on its own pages instead (docs/trainer_sharing_plan.md).")


def ai_allowed(user_id):
    """Admins and COROS-consented Trainer members may use AI tools; Strava rows stay filtered out."""
    db = routes._state.get("db")
    return bool(source_policy.trainer_ai_access(db, user_id)["allowed"])


def _user():
    user = get_current_user_id()
    if not user:
        raise ToolError("Sign in first.")
    if not ai_allowed(user):
        raise ToolError(AI_OFF_FOR_SHARED)
    return user


def _owner_user():
    """The signed-in user for tools that contain only words they supplied (notes, reflections, recovery)."""
    user = get_current_user_id()
    if not user:
        raise ToolError("Sign in first.")
    if not ai_allowed(user):
        raise ToolError(AI_OFF_FOR_SHARED)
    return user


def sync_status(args):
    user = _user()
    status = routes.sync().status(get_current_user_id())
    profile = routes._state["db"].get_trainer_profile(user)
    profile = dict(profile) if profile else {}
    user_row = routes._state["db"].get_user_by_id(user)
    is_admin = bool(user_row and user_row["role"] == "admin")
    conn = routes._state["db"].connect()
    recent = (
        conn.execute("SELECT received_at, aspect_type, status, error FROM tr_strava_events ORDER BY id DESC LIMIT 5").fetchall()
        if is_admin
        else []
    )
    newest = strava.log(routes._state["db"], user, limit=1, allowed_use="ai")
    # Studio #253: what COROS hasn't brought in yet, and Strava copies waiting for it, so a missing run is explained
    coros_state = routes.coros_client().status(user)
    held = [{"started_at_local": r["started_at_local"], "activity_type": r["activity_type"],
             "held_until": r["strava_held_until"]} for r in routes.sync().held(user)]
    return {"strava_connected": bool(profile.get("strava_refresh_token")),
            "coros": {"connected": coros_state["connected"], "error": coros_state["error"],
                      "new_activities_waiting": coros_state["waiting_new"],
                      "files_used_today": coros_state["used_today"], "files_per_day": coros_state["per_day"],
                      "daily_limit_frees_at_utc": coros_state["limit_frees_at"],
                      "history_left": coros_state["history_left"], "last_file_problem": coros_state["last_error"]},
            "strava_copies_waiting_for_coros": held,
            "live_sync": status["live"], "events_waiting": status["pending"],
            "recent_events": [dict(r) for r in recent],
            "history_import": {"activities_imported": status["history_count"], "finished": status["history_done"]},
            "sessions_in_log": strava.summary(routes._state["db"], user, allowed_use="ai")["total"],
            "newest_session": newest[0] if newest else None,
            "url": site_url("/apps/trainer/log")}


def log_totals(args):
    totals = strava.summary(routes._state["db"], _user(), weeks=int(args.get("weeks") or 12), allowed_use="ai")
    totals.pop("recent", None)
    return totals


def _weekday(iso_date):
    try:
        return date.fromisoformat(str(iso_date)[:10]).strftime("%A")
    except ValueError:
        return ""


def this_week(args):
    _user()
    view = routes.store().week_view(args.get("week") or clock.today())
    view["totals"]["miles_run"] = round(sum(a["miles"] for day in view["days"] for a in day["strava"]
                                            if a["is_run"] and source_policy.allows(a.get("source"), "ai")), 1)
    return {"week": view["label"], "totals": view["totals"], "goals": view["week"]["goals"],
            "days": [{"date": d["date"], "weekday": _weekday(d["date"]),
                      "sessions": [{"id": s["id"], "kind": s["kind"], "title": s["title"],
                                    "miles": s["miles"], "time": s["slot"], "status": s["status"],
                                    "strides": s["strides"], "strides_done": bool(s["strides_done"])}
                                   for s in d["sessions"]],
                      "strava": [{k: v for k, v in activity.items() if k != "source"}
                                 for activity in d["strava"]
                                 if source_policy.allows(activity.get("source"), "ai")],
                      "fueled": bool(d["habits"]["fueled"])}
                     for d in view["days"]],
            "url": site_url(f"/apps/trainer?week={view['start']}")}


READ_AT_ONCE = 25   # runs one trainer_read_runs call reads from Strava (about 5 s)


def read_runs(args):
    """One step of reading his runs' second-by-second data from Strava (what the Overview does while it's open):
    the history list first if it isn't in, then up to `limit` runs not read yet, newest first. Call again until
    left is 0; when wait_seconds > 0 Strava's request limit was hit, so wait that long."""
    user = _user()
    db, s = routes._state["db"], routes.sync()
    try:
        if not s.history_state(user)[0]:
            stored = s.import_history(user, pages=1)
            return {"stage": "history", "activities_added": stored, "left": None, "wait_seconds": 0}
        read = speed.fill(s, user, limit=max(1, min(int(args.get("limit") or READ_AT_ONCE), 50)))
    except strava.StravaError as exc:
        return {"stage": "error", "problem": str(exc)[:200], "left": speed.waiting_count(db, user),
                "wait_seconds": 900 if "429" in str(exc) else 0}
    return {"stage": "runs", "read": int(read), "left": speed.waiting_count(db, user),
            "wait_seconds": 900 if read.limited else 0}


def _races():
    return plan.race_bests(routes.store().settings())


SEGMENT_FIELDS = {
    **{k: {"type": "number"} for k in ("miles", "km", "metres", "seconds", "rest_seconds")},
    **{k: {"type": "string"} for k in ("duration", "pace", "label", "notes")},
    "placement": {"type": "string", "enum": ["prepend", "middle", "append"]},
    "reps": {"type": "integer"},
}


def supplement_run(args):
    from . import run_supplements
    if routes._viewing.get():
        raise ToolError("Only the runner can edit this run.")
    user, db = _owner_user(), routes._state["db"]
    if any(type(args.get(k, False)) is not bool for k in ("replace", "clear")):
        raise ToolError("Use true or false for replace and clear.")
    single = {k: args[k] for k in SEGMENT_FIELDS if k in args}
    if single and "segments" in args:
        raise ToolError("Supply one segment or a list, not both.")
    try:
        choices = run_supplements.select(db, user, args, "ai")
        if len(choices) > 1:
            return {"choices": choices, "saved": False, "note": "Choose one run_id."}
        key = run_supplements.save(db, user, choices[0]["run_id"], [single] if single else args.get("segments", []),
                                   replace=args.get("replace", False), clear=args.get("clear", False), use="ai")
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    return _run(user, key, _races(), source_policy.filtered_db(db, user, "ai"))


def _run(user, external_id, races, db=None):
    row = routes._state["db"].connect().execute(
        "SELECT source FROM trainer_imported_workouts WHERE user_id = ? AND external_id = ?",
        (user, str(external_id))).fetchone()
    if not row or not source_policy.allows(row["source"], "ai"):
        return None
    try:   # a run older than a year was never read: read it now
        speed.read_now(routes.sync(), user, external_id)
    except Exception as exc:
        print(f"Warning: couldn't read run {external_id} now: {exc}")
    r = runpage.detail(db or source_policy.filtered_db(routes._state["db"], user, "ai"), user, external_id, races=races)
    if not r:
        return None
    return {"run_id": r["id"], "title": r["title"], "date": r["day"].isoformat(), "start_time": r["time"],
            "miles": r["miles"], "moving_time": r["moving"], "pace_per_mile": r["pace"],
            "watch_miles": r["watch"]["miles"], "added_miles": r["added"]["miles"], "total_miles": r["miles"],
            "watch": r["watch"], "added": r["added"], "added_segments": r["added_segments"],
            "watch_elapsed": r["watch_elapsed"], "added_elapsed": r["added_elapsed"],
            "near_sprint_metres": r["near_sprint_metres"],
            "avg_heart_rate": r["avg_hr"], "max_heart_rate": r["max_hr"],
            "what_was_fast": [g["text"] for g in r["groups"]], "speed_points": r["speed_work"],
            "threshold_pace_then": r["cs_pace"], "top_speed_pace": r["top_pace"],
            "fast_stretches": [{"what": e["kind"], "metres": e["metres"], "time": e["time"], "pace": e["pace"],
                                "rest_after": e["rest_text"], "manual": bool(e.get("manual")), **_hill(e)} for e in r["efforts"]][:30],
            "best_steady_efforts": r["bests"], "details_read": r["has_series"],
            "url": site_url(f"/apps/trainer/run/{r['id']}")}


def _hill(e):
    """A rep's hill credit for the tools: its grade and, uphill, the flat pace it's scored at."""
    hill = e.get("hill")
    if not hill:
        return {}
    out = {"grade_percent": hill["grade"]}
    if hill.get("flat_pace"):
        out["scored_as_flat_pace"] = hill["flat_pace"]
    if hill.get("near_factor"):
        out["downhill_near_sprint_counts_x"] = hill["near_factor"]
    return out


def run(args):
    """One run by run_id, or every run on a date, with that week's speed points and safe limit."""
    user = _user()
    db, races = source_policy.filtered_db(routes._state["db"], user, "ai"), _races()
    run_id, day = str(args.get("run_id") or "").strip(), str(args.get("date") or "").strip()
    if run_id:
        from . import run_supplements
        try:
            key = run_supplements.select(db, user, {"run_id": run_id}, "ai")[0]["run_id"]
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        one = _run(user, key, races, db)
        if not one:
            raise ToolError("That run isn't in his log.")
        runs = [one]
    else:
        try:
            on = date.fromisoformat(day) if day else clock.today()
        except ValueError:
            raise ToolError("date should look like 2026-11-26.") from None
        clause, sources = source_policy.sql_filter("ai")
        ids = [r[0] for r in db.connect().execute(
            f"SELECT external_id FROM trainer_imported_workouts WHERE user_id = ? AND {clause} AND "
            "workout_category LIKE 'run%' AND COALESCE(strava_deleted_at, '') = '' AND "
            "substr(COALESCE(NULLIF(started_at_local, ''), started_at), 1, 10) = ? ORDER BY started_at",
            (user, *sources, on.isoformat())).fetchall()]
        runs = [x for x in (_run(user, i, races, db) for i in ids) if x]
        if not runs:
            return {"date": on.isoformat(), "runs": [], "note": "No runs in his log that day."}
    monday = date.fromisoformat(runs[0]["date"])
    monday -= timedelta(days=monday.weekday())
    week = speed.weekly(db, user, [monday], races)[monday]
    return {"runs": runs, "that_week": {"monday": monday.isoformat(), "speed_points": week["speed_work"],
                                        "safe_limit": week["work_line"], "over": week["how_over"] or "not over",
                                        "times_the_limit": week["times_line"], "near_sprint_metres": week["near_top"],
                                        "near_sprint_safe_limit": week["top_line"]}}


def speed_picture(args):
    """Threshold pace now and week by week, speed points against the safe limit, recent runs, hardest efforts."""
    user = _user()
    db, races = source_policy.filtered_db(routes._state["db"], user, "ai"), _races()
    weeks = max(4, min(int(args.get("weeks") or 16), 52))
    monday = clock.today() - timedelta(days=clock.today().weekday())
    starts = [monday - timedelta(weeks=n) for n in range(weeks - 1, -1, -1)]
    by_week = speed.weekly(db, user, starts, races)
    now = by_week[monday]
    return {"threshold_pace_now": now["cs_pace"], "threshold_pace_from": now["cs_how"],
            "this_week": _this_week_left(now, monday),
            "weeks": [{"monday": w.isoformat(), "speed_points": v["speed_work"], "safe_limit": v["work_line"],
                       "over": v["how_over"] or "", "times_the_limit": v["times_line"] if v["how_over"] else None,
                       "near_sprint_metres": v["near_top"], "threshold_pace": v["cs_pace"],
                       "threshold_pace_from": v["cs_how"],
                       "biggest_session": v["cause"]["summary"] if v["cause"] else None, "runs_read": v["read"]}
                      for w, v in by_week.items()],
            "recent_runs": [{"run_id": r["id"], "date": r["day"], "weekday": _weekday(r["day"]),
                             "title": r["title"], "miles": r["miles"],
                             "what_was_fast": r["summary"], "speed_points": r["points"]}
                            for r in speed.recent(db, user, limit=10, races=races)],
            "hard_efforts_last_year": speed.hard_efforts(db, user, races=races),
            "runs_still_to_read": speed.waiting_count(db, user),
            "url": site_url("/apps/trainer")}


def _unit(args):
    unit = str(args.get("unit") or "").lower()
    if unit in ("mi", "km"):
        return unit
    return routes._pace_unit()


UNIT_METRES = {"mi": 1609.344, "km": 1000.0}


def _with_paces(raw, unit):
    """Sets that give a pace ("5:20" per mile or km) instead of seconds: the time per rep that pace makes, so Dieter
    scores "the same workout a bit slower" exactly rather than guessing (Studio #59)."""
    out = []
    for s in raw:
        s = dict(s)
        pace = str(s.pop("pace", "") or "").strip().split("/")[0]
        if pace and not s.get("seconds"):
            try:
                minutes, sec = pace.split(":", 1) if ":" in pace else (pace, "0")
                per_unit = int(minutes) * 60 + float(sec)
                s["seconds"] = round(per_unit * float(s.get("metres") or 0) / UNIT_METRES[unit], 1)
            except (ValueError, TypeError):
                raise ToolError(f"A pace is minutes:seconds per {coach.UNITS[unit]}, like 5:20.") from None
        out.append(s)
    return out


def workout_paces(args):
    """A planned workout's target times from his own speed model (the My coach formulas, eased to fit that week's
    limits), each rep's pace per mile (or km), its speed points and near-sprint metres, and where it puts that week
    against the safe limit. A set may carry the seconds per rep he plans to run: those are scored too."""
    user = _user()
    db, races = source_policy.filtered_db(routes._state["db"], user, "ai"), _races()
    unit = _unit(args)
    raw = _with_paces([s for s in (args.get("sets") or []) if isinstance(s, dict)], unit)
    try:
        sets = coach.clean_sets(raw, limit=coach.TOOL_MAX_SETS)
        rounds, round_rest = coach.clean_rounds(args.get("rounds") or 1, args.get("round_rest") or "")
    except coach.Invalid as exc:
        raise ToolError(str(exc)) from None
    try:
        day = date.fromisoformat(str(args.get("date") or "")[:10])
    except ValueError:
        day = clock.today()
    monday = day - timedelta(days=day.weekday())
    model = coach.athlete_model(db, user, races=races)
    week = speed.weekly(db, user, [monday], races).get(monday)

    def view(fit):
        return {"sets": [{"set": s["text"], "target": s["target"], "basis": s["basis"], "before_easing": s["was"]}
                         for s in fit["sets"]],
                "speed_points": fit["load"] if model.get("cs") else None,
                "speed_points_before_easing": fit["load_before"] if fit["adjusted"] else None,
                "near_sprint_metres": fit["near"], "eased": fit["note"], "that_week": fit["week"]}

    plain = [{k: v for k, v in s.items() if k != "seconds"} for s in sets]
    out = {"workout": coach.describe_workout(plain, rounds, round_rest),
           "threshold_pace": coach.unit_pace(model["cs"], unit) if model.get("cs") else None,
           "paces_per": coach.UNITS[unit], "week_of": monday.isoformat(),
           "dieters_targets": view(coach.fitted(plain, model, rounds, week, unit)),
           "keep_it": site_url("/apps/trainer/my-coach#enter")}
    if any(s.get("seconds") for s in sets):
        out["at_your_times"] = view(coach.fitted(sets, model, rounds, week, unit))
    return out


def add_coach_workout(args):
    """A workout his coach gave him, onto My coach (with his own times there), as if he had pasted it on the page."""
    user = _user()
    store = coach.CoachStore(routes._state["db"])
    wanted = " ".join(str(args.get("coach") or "").split()).lower()
    coaches = store.my_coaches()
    if wanted in ("", "none", "not on dieter"):
        match = coaches if wanted == "" and len(coaches) == 1 else []
    else:
        match = [c for c in coaches if wanted in c["name"].lower() or c["name"].lower() in wanted]
    coach_id = match[0]["coach_id"] if len(match) == 1 else 0
    raw = [s for s in (args.get("sets") or []) if isinstance(s, dict)]
    day = str(args.get("date") or "") or clock.today().isoformat()
    try:
        new_id = store.enter_for_me(day, args.get("title"), raw, args.get("notes") or "", args.get("rounds") or 1,
                                    args.get("round_rest") or "", coach_id)
    except coach.Invalid as exc:
        raise ToolError(str(exc)) from None
    added = next(w for w in store.for_me() if w["id"] == new_id)
    return _coach_view(store, new_id)


def _coach_view(store, workout_id):
    """One My coach workout as the chat sees it: his version's sets with his targets and its speed load."""
    w = next((w for w in store.for_me() if w["id"] == workout_id), None)
    if not w:
        raise ToolError("That workout isn't on My coach.")
    routes._fit([w], coach.athlete_model(routes._state["db"], get_current_user_id(), races=_races()))
    return {"workout_id": w["id"], "title": w["title"], "date": w["day"], "from": w["coach"],
            "status": {"sent": "on My coach, waiting for him to put it on his plan", "accepted": "on his plan",
                       "done": "done", "declined": "declined"}.get(w["status"], w["status"]),
            "rounds": w["rounds"], "sets": [{"set_number": i + 1, "set": s["text"], "target": s["target"]}
                                            for i, s in enumerate(w["sets"])],
            "his_changes": w["changes"], "speed_points": w["fit"]["load"], "that_week": w["fit"]["week"],
            "url": site_url(f"/apps/trainer/my-coach#workout-{w['id']}")}


def set_rep_times(args):
    """His own time per rep for sets of a My coach workout not yet on his plan (default: the newest one)."""
    _user()
    store = coach.CoachStore(routes._state["db"])
    waiting = store.new_for_me()
    wanted = args.get("workout_id")
    row = next((w for w in waiting if str(w["id"]) == str(wanted)), None) if wanted else (
        max(waiting, key=lambda w: w["id"]) if waiting else None)
    if not row:
        raise ToolError("No workout on My coach waiting to go on his plan" + (" with that id." if wanted else "."))
    times = {}
    for t in args.get("times") or []:
        if not isinstance(t, dict):
            continue
        try:
            n = int(t.get("set_number"))
        except (TypeError, ValueError):
            raise ToolError("Each time needs set_number (1 for the first set).") from None
        index = row["sets"][n - 1].get("of", n - 1) if 1 <= n <= len(row["sets"]) else -1
        if index < 0:
            raise ToolError(f"That workout has {len(row['sets'])} sets.")
        times[index] = t.get("seconds")
    if not times:
        raise ToolError("Give at least one set_number and its seconds per rep (or empty to go back to Dieter's).")
    try:
        store.set_my_times(row["id"], times)
    except coach.Invalid as exc:
        raise ToolError(str(exc)) from None
    return _coach_view(store, row["id"])


def _this_week_left(now, monday):
    """This week's speed points and near-sprint metres so far, the safe limits and what's left under them, and the
    workouts on My coach this week that haven't been run yet with the speed points each would add."""
    def left(limit, used):
        return max(0, round(limit - (used or 0))) if limit else None
    out = {"monday": monday.isoformat(), "speed_points_so_far": now["speed_work"], "safe_limit": now["work_line"],
           "speed_points_left": left(now["work_line"], now["speed_work"]),
           "near_sprint_metres_so_far": now["near_top"], "near_sprint_limit": now["top_line"],
           "near_sprint_metres_left": left(now["top_line"], now["near_top"]), "planned": []}
    if not now["work_line"]:
        out["note"] = "The limit isn't ready yet: runs from the last 4 weeks are still being read."
    try:
        store = coach.CoachStore(routes._state["db"])
        sunday = (monday + timedelta(days=6)).isoformat()
        ahead = [w for w in store.for_me() if w["status"] in ("sent", "accepted")
                 and clock.today().isoformat() <= w["day"] <= sunday]
        routes._fit(ahead, coach.athlete_model(routes._state["db"], get_current_user_id(), races=_races()))
        out["planned"] = [{"date": w["day"], "title": w["title"],
                           "status": "on his plan" if w["status"] == "accepted" else "on My coach",
                           "speed_points": w["fit"]["load"], "near_sprint_metres": w["fit"]["near"]} for w in ahead]
        if out["speed_points_left"] is not None and ahead:
            out["speed_points_left_after_planned"] = max(0, out["speed_points_left"] - sum(
                w["fit"]["load"] or 0 for w in ahead))
    except Exception as exc:
        print(f"Warning: planned coach workouts for the week failed: {exc!r}")
    return out


def save_recovery(args):
    """His answer to a recovery check-in (or how he's feeling when he brings it up): his words and a short read."""
    from core.notify import routes as notify_routes

    user = _owner_user()
    try:
        checkin_id = recovery.save(routes._state["db"], notify_routes.store(), user, args.get("answer"),
                                   args.get("read") or "", args.get("where") or "")
    except recovery.Invalid as exc:
        raise ToolError(str(exc)) from None
    return {"saved": checkin_id, "message": "Saved on his Trainer page under How you've felt."}


def recent_recovery(args):
    _owner_user()
    return {"check_ins": recovery.recent(routes._state["db"], get_current_user_id(),
                                         limit=max(1, min(int(args.get("limit") or 10), 50)))}


def shoe_inventory(args):
    """Return inventory only. Never send provider distances, run details or imported gear names to AI."""
    user = _owner_user()
    store = routes.shoe_store()
    imported = {" ".join(r[0].split())[:80].casefold() for r in store._conn().execute(
        "SELECT DISTINCT gear_name FROM trainer_imported_workouts WHERE user_id=? AND COALESCE(gear_name,'')!=''",
        (user,))}
    return {"shoes": [{k: pair[k] for k in ("id", "name", "retired", "default_since")}
                      for pair in store.shoes() if pair["name"].casefold() not in imported],
            "page": site_url("/apps/trainer/shoes")}


def set_default_shoe(args):
    _owner_user()
    pair = args.get("shoe_id")
    clear = args.get("clear") is True
    if (pair is None) != clear or (not clear and type(pair) is not int):
        raise ToolError("Give a saved shoe_id or clear=true.")
    try:
        at = routes.shoe_store().set_default(pair, args.get("effective_at"))
    except shoes.Invalid as exc:
        raise ToolError(str(exc)) from None
    return {"shoe_id": pair, "effective_at": at}


def set_run_shoes(args):
    _owner_user()
    store = routes.shoe_store()
    if sum(bool(args.get(key)) for key in ("date", "run_id", "latest")) != 1 or (
            args.get("time") and not args.get("date")):
        raise ToolError("Choose one run by date (optional time), run_id or latest=true.")
    if sum(bool(args.get(key)) for key in ("shoe_id", "segments", "clear")) != 1:
        raise ToolError("Give a shoe_id, segments or clear=true.")
    try:
        if args.get("run_id"):
            workout = store.workout_id(args["run_id"])
        else:
            workout = store.find_run(args.get("date"), args.get("time"), args.get("latest") is True)
        segments = []
        if args.get("segments"):
            parts = args["segments"]
            if not isinstance(parts, list) or len(parts) < 2:
                raise ToolError("A split needs at least two shoe distances.")
            for part in parts:
                if not isinstance(part, dict) or type(part.get("miles")) not in (int, float):
                    raise ToolError("Give the miles for each part of the run.")
                segments.append({"shoe_id": part.get("shoe_id"), "distance_meters": part["miles"] * speed.METERS_PER_MILE,
                                 "segment_label": str(part.get("label") or "")[:60]})
        elif args.get("clear") is not True:
            segments = [{"shoe_id": args.get("shoe_id")}]
        if any(type(seg["shoe_id"]) is not int for seg in segments):
            raise ToolError("Use saved shoe IDs.")
        store.replace(workout, segments)
    except shoes.Invalid as exc:
        raise ToolError(str(exc)) from None
    return {"updated": True, "shoe_ids": [seg["shoe_id"] for seg in segments], "default_changed": False}


def save_run_reflection(args):
    """Create or edit the owner's note without returning provider-derived workout fields."""
    from core.notify import routes as notify_routes

    user = _owner_user()
    db = routes._state["db"]
    store = shoes.ShoeStore(db)
    day = str(args.get("date") or "").strip()
    run_id = str(args.get("run_id") or "").strip()
    latest = args.get("latest") is True
    if sum(map(bool, (day, run_id, latest))) != 1 or (not day and (args.get("time") or args.get("source"))):
        raise ToolError("Choose run_id, latest=true or date (optionally with time and source).")
    workout = None
    if day:
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ToolError("date should look like 2026-11-26.") from None
    else:
        try:
            workout = store.find_run(latest=True) if latest else store.workout_id(run_id)
        except shoes.Invalid as exc:
            raise ToolError(str(exc)) from None
        row = db.connect().execute(
            "SELECT substr(COALESCE(NULLIF(started_at_local, ''), started_at), 1, 10) AS day "
            "FROM trainer_imported_workouts WHERE user_id=? AND id=?", (user, workout)).fetchone()
        if not row:
            raise ToolError("No matching run.")
        day = row["day"]
    source = str(args.get("source") or "").strip().lower()
    if source and source not in ("coros", "strava", "dieter"):
        raise ToolError("source should be coros, strava or dieter.")
    # Studio #184: replaced copies are left out, and runs less than an hour apart (a warm-up, a race, a cool-down)
    # are one session, so one note covers all of them.
    runs = [r for r in sessions.live_runs(routes._state["db"], user, day) if not source or r["source"] == source]
    if not runs:
        raise ToolError("There is no run in his log on that date" + (f" from {source}." if source else "."))
    groups = sessions.group(runs)
    if workout is not None:
        groups = [g for g in groups if any(r["id"] == workout for r in g)]
        if not groups:
            raise ToolError("No matching run.")
    if len(groups) > 1:
        at = str(args.get("time") or "").strip()[:5]
        try:
            wanted = datetime.strptime(at, "%H:%M").time()
        except ValueError:
            raise ToolError("More than one session. Give run_id or a local time like 07:15.") from None
        groups = [min(groups, key=lambda g: min(abs((datetime.combine(r["start"].date(), wanted) - r["start"])
                                                    .total_seconds()) if r["start"] else 1e9 for r in g))]
    note = str(args.get("note") or "").strip()
    feel = args.get("feel")
    clear = args.get("clear_feel") is True
    if clear and feel not in (None, ""):
        raise ToolError("Choose either feel or clear_feel.")
    if not note and not clear and feel in (None, ""):
        raise ToolError("Give the note or how it felt (1 to 10).")
    try:
        for run in groups[0]:
            store.save(run["id"], feel=feel, note=note, clear_feel=clear)
    except shoes.Invalid as exc:
        raise ToolError(str(exc)) from None
    dismissed = None if clear and not note else recovery.answer_open_for_runs(
        db, notify_routes.store(), user, {key for run in groups[0] for key in sessions.ids(run)},
        note or f"Feel {feel}/10")
    result = {"saved": True, "dismissed_checkin": dismissed is not None, "suppressed_prompts": True,
              "message": "Saved his reflection without sharing activity fields from its provider."}
    if args.get("date"):  # Only echo a date the caller supplied.
        result["date"] = day
    return result


def injury_record(args):
    """Idempotently capture one symptom, intervention, or response statement."""
    user = _owner_user()
    allowed = ("source_id", "reporter", "observed_start", "observed_end", "observed_precision",
               "body_location", "laterality", "symptom", "severity", "severity_min", "severity_max",
               "severity_unit", "trend", "training_effect", "context", "intervention_text",
               "intervention_label", "response_text", "response_label", "interpretation_status", "uncertainty",
               "episode_id", "workout_ids", "link_basis", "supersedes_id")
    try:
        observation_id, created = injuries.record(
            routes._state["db"], user, args.get("statement"), args.get("source_kind") or "assistant",
            reported_at=args.get("reported_at"), **{key: args.get(key) for key in allowed if key in args})
    except injuries.Invalid as exc:
        raise ToolError(str(exc)) from None
    if args.get("workout_ids"):
        from core.notify import routes as notify_routes

        db = routes._state["db"]
        # A retry can refer to an existing statement. Only its stored links count.
        links = db.connect().execute(
            "SELECT workout_id FROM tr_injury_workout_links WHERE user_id=? AND observation_id=?",
            (user, observation_id))
        run_ids = {row["workout_id"] for row in links} & {str(i) for i in args["workout_ids"]}
        if run_ids:
            recovery.answer_open_for_runs(db, notify_routes.store(), user, run_ids, args["statement"])
    return {"observation_id": observation_id, "created": created,
            "message": "Saved the original statement and its timing separately." if created
                       else "That source statement was already saved; no duplicate was made."}


def injury_history(args):
    return injuries.history(routes._state["db"], _user(), args.get("episode_id"))


def injury_timeline(args):
    return injuries.timeline(routes._state["db"], _user(), args.get("start"), args.get("end"))


def injury_exposures(args):
    try:
        return injuries.exposures(routes._state["db"], _user(), args.get("observation_id"))
    except (injuries.Invalid, TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def injury_correlations(args):
    try:
        return injuries.correlations(routes._state["db"], _user(), args.get("episode_id"),
                                     args.get("hours") or 72)
    except (injuries.Invalid, TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def injury_patterns(args):
    try:
        return injuries.patterns(routes._state["db"], _user(), args.get("episode_id"),
                                 args.get("hours") or 72)
    except (injuries.Invalid, TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from None


def injury_backfill(args):
    return injuries.backfill(routes._state["db"], _user(), dry_run=args.get("commit") is not True)


def queue_for_labels(args):
    """Capstone: put runs on his blind labelling page. Returns counts only, never what Dieter found on them."""
    _user()
    ids = [str(i) for i in (args.get("run_ids") or [])][:100]
    try:
        result = labels.LabelStore(routes._state["db"]).queue_runs(ids, args.get("reason") or "")
    except labels.Invalid as exc:
        raise ToolError(str(exc)) from None
    return {**result, "url": site_url("/apps/trainer/labels")}


def history_coverage(args):
    user = _user()
    month = str(args.get("month") or "")
    if month and (len(month) != 7 or month[4] != "-"):
        raise ToolError("month must look like 2025-06")
    result = activity_history.ActivityHistory(routes._state["db"]).coverage(user, month or None)
    result["url"] = site_url("/apps/trainer/history/coverage" + (f"?month={month}" if month else ""))
    return result


def stimulus_history(args):
    """Versioned, unsummed stimulus dimensions from streams already stored by Trainer."""
    user = _user()
    through = args.get("through") or clock.today()
    try:
        through = through if isinstance(through, date) else date.fromisoformat(str(through))
    except ValueError:
        raise ToolError("through must look like 2026-12-12") from None
    db = source_policy.filtered_db(routes._state["db"], user, "ai")
    return stimulus.stored_history(db, user, today=through, races=_races())


def stimulus_evaluation(args):
    """Descriptive comparison with Trainer's existing load and frozen leg-load measures."""
    user = _user()
    through = args.get("through") or clock.today()
    try:
        through = through if isinstance(through, date) else date.fromisoformat(str(through))
    except ValueError:
        raise ToolError("through must look like 2026-12-12") from None
    db = source_policy.filtered_db(routes._state["db"], user, "ai")
    return stimulus.stored_evaluation(db, user, today=through, races=_races())


def aerobic_history_report(args):
    """Coverage-labelled weekly aerobic history from eligible stored streams."""
    user = _user()
    through = args.get("through") or clock.today()
    try:
        through = through if isinstance(through, date) else date.fromisoformat(str(through))
    except ValueError:
        raise ToolError("through must look like 2026-12-12") from None
    weeks = int(args.get("weeks") or 12)
    db = source_policy.filtered_db(routes._state["db"], user, "ai")
    stored = stimulus.stored_history(db, user, today=through, races=_races(), windows=(weeks * 7,))
    rows = []
    for item in stored["sessions"]:
        rows.append({**item, "source": "dieter", "device_activity_id": item["session_id"],
                     "duration_seconds": item.get("duration_seconds", 0)})
    return aerobic_history.report(rows, through, weeks=weeks, use="ai")


def sprint_load_outputs(args):
    """Sprint / Intensity Load Score v1 rows for his stored watch runs (Studio #189), refreshed when stale."""
    user = _user()
    db = routes._state["db"]
    for key in ("since", "until"):
        if args.get(key):
            try:
                date.fromisoformat(str(args[key]))
            except ValueError:
                raise ToolError(f"{key} must look like 2026-12-12") from None
    rebuilt = None
    if args.get("rebuild") or sprint_load.stale(db, user):
        rebuilt = sprint_load.rebuild(db, user)
    found = sprint_load.rows(db, user, since=args.get("since"), until=args.get("until"), run_id=args.get("run_id"))
    return {"version": sprint_load.VERSION, "estimated": True, "not_validated": True, "rebuilt": rebuilt,
            "fields": list(sprint_load.FIELDS), "runs": found}


def set_race_result(args):
    """Studio #185: save a race's official time and/or whether its course is certified; returns the race's three
    times (measured, converted, official)."""
    user = _user()  # the answer carries watch distance and time, so the activity-data policy applies
    real = routes._state["db"]
    db = source_policy.filtered_db(real, user, "ai")
    run_id = str(args.get("run_id") or "").strip()
    day = str(args.get("date") or "").strip()[:10]
    if run_id:
        if not run_id.isalnum():
            raise ToolError("run_id should be the run's number, like 482402901044527104.")
        row = db.connect().execute(
            "SELECT COALESCE(NULLIF(started_at_local, ''), started_at) AS start FROM trainer_imported_workouts "
            "WHERE user_id = ? AND external_id = ?", (user, run_id)).fetchone()
        if not row:
            raise ToolError("That run isn't in his log.")
        day = str(row["start"] or "")[:10]
        session = sessions.session_of(db, user, day, run_id)
    else:
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ToolError("Give run_id, or date like 2026-12-12.") from None
        found = [s for s in sessions.group(sessions.live_runs(db, user, day))
                 if race_result.for_session(db, user, s)]
        if not found:
            # Not recognised as a race yet: the fastest run that day near a race distance is the race.
            near = [r for r in sessions.live_runs(db, user, day) if race_result.snap(r["distance_m"]) and r["elapsed_s"]]
            if not near:
                raise ToolError("No run that day is near a race distance (mile, 3K, 5K, 8K, 10K, 15K, half, "
                                "marathon); pass run_id.")
            run_id = max(near, key=lambda r: r["distance_m"] / r["elapsed_s"])["external_id"]
            session = sessions.session_of(db, user, day, run_id)
        else:
            session = found[0]
            run_id = race_result.for_session(db, user, session)["id"]
    changes = {}
    if "official_time" in args:
        text = str(args.get("official_time") or "").strip()
        seconds = race_result.parse_time(text) if text else None
        if text and not seconds:
            raise ToolError("official_time should look like 18:17 or 1:23:45; empty clears it.")
        changes["official_seconds"] = seconds
    if args.get("certified") not in (None, ""):
        value = str(args["certified"]).strip().lower()
        if value not in ("yes", "no", "unknown"):
            raise ToolError("certified should be yes, no or unknown.")
        changes["certified"] = {"yes": True, "no": False, "unknown": None}[value]
    if not changes:
        raise ToolError("Give official_time and/or certified.")
    race_result.save(real, user, run_id, **changes)
    db = source_policy.filtered_db(real, user, "ai")
    summary = race_result.for_session(db, user, sessions.session_of(db, user, day, run_id))
    return {"run_id": run_id, "date": day, "race": summary, "line": race_result.text(summary),
            "page": site_url(f"/apps/trainer/run/{run_id}")}


def tools():
    return ToolSet("trainer", [
        Tool("trainer_shoes", "Running shoe inventory",
             "List saved pairs and the current default with its local start time. Imported gear and totals "
             "are on the Shoes page.", shoe_inventory, read_only=True),
        Tool("trainer_set_default_shoe", "Change default running shoes",
             "Use a saved shoe_id from trainer_shoes for new runs, or clear=true to stop automatic assignment. "
             "Only when explicitly requested. Existing assignments stay as they are.", set_default_shoe,
             {"shoe_id": {"type": "integer"}, "clear": {"type": "boolean"},
              "effective_at": {"type": "string", "description": "Local YYYY-MM-DD or YYYY-MM-DDTHH:MM, default today."}}),
        Tool("trainer_set_run_shoes", "Correct shoes for one run",
             "Replace only one run's shoes without changing the default. Pass run_id from its page, local date "
             "and optional time, or latest=true for the latest run. Use a saved shoe_id for the whole distance, "
             "clear=true to leave it unassigned, or segments for a split. Never guess split distances.", set_run_shoes,
             {"date": {"type": "string"}, "time": {"type": "string", "description": "Local HH:MM"},
              "run_id": {"type": "string"}, "latest": {"type": "boolean"},
              "shoe_id": {"type": "integer"}, "clear": {"type": "boolean"},
              "segments": {"type": "array", "items": {"type": "object", "required": ["shoe_id", "miles"],
                            "properties": {"shoe_id": {"type": "integer"}, "miles": {"type": "number"},
                                           "label": {"type": "string"}}}}}),
        Tool("trainer_history_coverage", "Owned run history coverage",
             "Monthly Strava versus COROS+Zepp run counts and matches. Pass month for its Strava-only and owned-only "
             "dated lists. This is read-only and never replaces or deletes either source.",
             history_coverage, {"month": {"type": "string", "description": "A month like 2025-06."}},
             read_only=True),
        Tool("trainer_sync_status", "Is Strava syncing?",
             "Whether Strava is connected and live sync is on, recent Strava events and their outcome, how far the "
             "history import got, and the newest session in his log.", sync_status, {}, read_only=True),
        Tool("trainer_read_runs", "Read his runs from Strava",
             "One step of reading his runs' second-by-second data from Strava (reps, strides, hill grades, speed "
             "points), newest first, back through all his history; what the Overview does while it's open. Returns "
             "how many were read and how many are left: call again until left is 0. wait_seconds > 0: Strava's "
             "request limit was hit, try again after that long. limit: runs this step (default 25, at most 50).",
             read_runs, {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        Tool("trainer_log_totals", "Training log totals",
             "His training log as weekly (last N weeks) and monthly totals: run miles, runs, weights, Pilates, hours.",
             log_totals, {"weeks": {"type": "integer", "minimum": 1, "maximum": 52}}, read_only=True),
        Tool("trainer_this_week", "This week's training",
             "The planned week (runs with miles, strides, weights, Pilates; status), what Strava recorded each day, "
             "fueling, totals against his miles target, and the week's goals. week: any date in the week.",
             this_week, {"week": {"type": "string", "description": "A date like 2026-11-30; default this week."}},
             read_only=True),
        Tool("trainer_supplement_run", "Add running missed by the watch",
             "Choose run_id, date with optional local HH:MM time, or latest=true. Add one segment or a segments "
             "list. Give two of distance (miles, km or metres), time (seconds or M:SS duration) and pace (M:SS "
             "per mile). For intervals give reps, distance and time or pace per rep. rest_seconds between reps "
             "counts only toward elapsed time. Placement defaults to append. Replace or clear only when requested.",
             supplement_run, {**SEGMENT_FIELDS, "run_id": {"type": "string"}, "date": {"type": "string"},
                              "time": {"type": "string"}, "latest": {"type": "boolean"},
                              "replace": {"type": "boolean"}, "clear": {"type": "boolean"},
                              "segments": {"type": "array", "items": {"type": "object", "properties": SEGMENT_FIELDS}}}),
        Tool("trainer_run", "One run in detail",
             "A run from Strava's second-by-second data: miles, pace, heart rate, what was fast (reps, strides, a "
             "race), its speed points, best steady efforts, and that week's speed points against the safe limit. "
             "run_id (from trainer_speed or the run page), or date for every run that day (default today).",
             run, {"run_id": {"type": "string", "description": "The run's number, like 21133954975."},
                   "date": {"type": "string", "description": "A date like 2026-11-26."}}, read_only=True),
        Tool("trainer_speed", "His speed picture",
             "Threshold pace now and week by week (and which efforts it came from), weekly speed points against the "
             "safe limit, this week's points and near-sprint metres left under the limits (and what the workouts "
             "lined up on My coach would use), recent runs with their speed points, and his hardest efforts of 10+ "
             "minutes in the last year (for progression). weeks: how many weeks back (default 16).",
             speed_picture, {"weeks": {"type": "integer", "minimum": 4, "maximum": 52}}, read_only=True),
        Tool("trainer_stimulus", "Aerobic, threshold and top-end stimulus history",
             "Read stimulus-v1 from run and ride streams Trainer already stores. Returns separate 7- and 42-day "
             "aerobic, threshold, severe and neuromuscular histories for each sport, plus session-level missing "
             "coverage and measured anchors. It never combines dimensions or sports and does not fetch or save data. "
             "through: optional history end date.", stimulus_history,
             {"through": {"type": "string", "description": "A date like 2026-12-12; default today."}},
             read_only=True),
        Tool("trainer_aerobic_history", "Weekly aerobic history with data quality",
             "Read-only aerobic-history-v1 report. Returns separate weekly running and cycling duration, stream "
             "coverage, uncertainty, and stimulus-v1 steady aerobic minutes only for complete weeks with at least "
             "80% coverage. Restricted source data is excluded; no recommendations or saved data change. "
             "through defaults to today; weeks defaults to 12.", aerobic_history_report,
             {"through": {"type": "string", "description": "A date like 2026-12-12; default today."},
              "weeks": {"type": "integer", "minimum": 1, "maximum": 52}}, read_only=True),
        Tool("trainer_sprint_load", "Sprint / intensity load v1 for his watch runs",
             "Capstone Sprint / Intensity Load Score v1 outputs, one row per stored watch run (COROS or FIT; Strava "
             "copies are left out): the hard efforts the frozen v13 detector found, sprint count, peak effort length "
             "in seconds, anaerobic load (metres ahead of critical speed; null when critical speed can't be fitted "
             "yet), leg stress, and a next-day recovery warning with its reason. Estimates with frozen hand-set rules, "
             "not validated; not shown on any page. Rows refresh by themselves when a new watch run is stored; "
             "rebuild: true works every row out again. run_id, since, until: optional filters.",
             sprint_load_outputs,
             {"run_id": {"type": "string", "description": "One run's number."},
              "since": {"type": "string", "description": "A date like 2026-11-01."},
              "until": {"type": "string", "description": "A date like 2026-12-12."},
              "rebuild": {"type": "boolean", "description": "Work every row out again first."}},
             read_only=True),
        Tool("trainer_stimulus_evaluation", "Compare stimulus with existing training measures",
             "Read-only, descriptive Studio #146 evaluation of each stimulus-v1 dimension against Trainer's "
             "existing session load and frozen run leg load, using eligible stored watch data. Returns pair counts "
             "and correlations without combining dimensions, changing data, or claiming validation.",
             stimulus_evaluation,
             {"through": {"type": "string", "description": "A date like 2026-12-12; default today."}},
             read_only=True),
        Tool("trainer_workout_paces", "Paces and speed points for a planned workout",
             "For a workout he hasn't run yet: his target time per rep from his own speed model (eased to fit that "
             "week's safe limits, as on My coach), the workout's speed points and near-sprint metres, and where it "
             "puts that week; each target has the rep time and its pace per mile (or km: unit). sets: in order, each "
             "{reps, metres, intensity} with intensity one of easy, threshold, 10k, 5k, 3k, mile, sprint, feel; add "
             "seconds (per rep) or pace (\"5:20\" per mile) to score times he plans (at_your_times). Call it once per "
             "option you want to compare (fewer reps, a slower pace): every number you give comes from here. rounds: how many times the list repeats "
             "(3 sets of 4 x 300 + 2 x 1000 = rounds 3). date: the day (default today).",
             workout_paces, {
                 "sets": {"type": "array", "items": {"type": "object", "properties": {
                     "reps": {"type": "integer"}, "metres": {"type": "integer"},
                     "intensity": {"type": "string", "enum": list(coach.INTENSITIES)},
                     "seconds": {"type": "number", "description": "Optional: his planned time per rep."},
                     "pace": {"type": "string", "description": "Optional instead of seconds: the pace he'll run, "
                              "minutes:seconds per mile (or km: unit), e.g. \"5:30\". Scored exactly."}},
                     "required": ["reps", "metres", "intensity"]}},
                 "rounds": {"type": "integer", "minimum": 1, "maximum": 20},
                 "round_rest": {"type": "string"},
                 "unit": {"type": "string", "enum": ["mi", "km"], "description": "Paces per mile or km; default "
                          "his setting (mile)."},
                 "date": {"type": "string", "description": "A date like 2026-12-02; default today."}},
             required=("sets",), read_only=True),
        Tool("trainer_add_coach_workout", "Add a coach's workout to My coach",
             "Only when he asks to add or save a workout his coach gave him: it goes on his My coach page with his "
             "own target times and speed load, where he can change it or put it on his plan (it doesn't go on the "
             "plan by itself). sets as for trainer_workout_paces; seconds there become his own times. coach: the "
             "coach's name if he says "
             "(default: his one linked coach, else a coach who isn't on Dieter). title: short, e.g. "
             "\"300s and 1000s\". notes: warm-up, cool-down and cues in the coach's words. date: the day to run it.",
             add_coach_workout, {
                 "sets": {"type": "array", "items": {"type": "object", "properties": {
                     "reps": {"type": "integer"}, "metres": {"type": "integer"},
                     "intensity": {"type": "string", "enum": list(coach.INTENSITIES)},
                     "rest": {"type": "string"}, "rest_after": {"type": "string"},
                     "seconds": {"type": "number", "description": "Optional: his own time per rep."}},
                     "required": ["reps", "metres", "intensity"]}},
                 "rounds": {"type": "integer", "minimum": 1, "maximum": 20},
                 "round_rest": {"type": "string"}, "title": {"type": "string"}, "notes": {"type": "string"},
                 "coach": {"type": "string"},
                 "date": {"type": "string", "description": "A date like 2026-12-02; default today."}},
             required=("sets",)),
        Tool("trainer_set_rep_times", "Set his own rep times on a My coach workout",
             "When he wants his own time per rep instead of Dieter's target, on a workout on My coach not yet on his "
             "plan (default: the newest). times: [{set_number (1 = first set as listed), seconds}]; seconds empty "
             "goes back to Dieter's target. Returns the workout with its new targets and speed load. His coach sees "
             "only that he used his own pace, never the time.",
             set_rep_times, {"workout_id": {"type": "integer"},
                             "times": {"type": "array", "items": {"type": "object", "properties": {
                                 "set_number": {"type": "integer"}, "seconds": {"type": ["number", "string"]}},
                                 "required": ["set_number"]}}},
             required=("times",)),
        Tool("trainer_queue_for_labels", "Queue runs for capstone labelling",
             "Capstone (docs/capstone_plan.md): put runs on his blind labelling page, where he says what each run "
             "was and how many strides or reps he ran. run_ids: Strava or COROS run numbers. reason: why they're "
             "queued, e.g. \"title mentions strides\". Never tell him what Dieter detected on runs he hasn't "
             "labelled: the labels test the detector.",
             queue_for_labels, {"run_ids": {"type": "array", "items": {"type": "string"}},
                                "reason": {"type": "string"}}, required=("run_ids",)),
        Tool("trainer_save_recovery", "Save how he's recovering",
             "When he answers Dieter's recovery check-in (\"How are you recovering from ...?\") or tells you how his "
             "body feels after training: save it once he's answered (after any one follow-up). answer: what he said, "
             "in his words. read: fresh, a bit tired, sore or hurting. where: where it's sore or hurts, if he said.",
             save_recovery, {"answer": {"type": "string"},
                             "read": {"type": "string", "enum": list(recovery.READS)},
                             "where": {"type": "string"}}, required=("answer",)),
        Tool("trainer_set_race_result", "Set a race's official time or certified course",
             "When he gives his official race time (\"I had 18:17\") or says whether the race course was certified: "
             "save it on that race. run_id, or date for that day's race. official_time like 18:17 (empty clears "
             "it). certified: yes, no, or unknown. Returns the race's measured, converted and "
             "official times as the run page shows them.",
             set_race_result,
             {"run_id": {"type": "string", "description": "The race run's number."},
              "date": {"type": "string", "description": "The race date, like 2026-12-12."},
              "official_time": {"type": "string", "description": "Like 18:17 or 1:23:45."},
              "certified": {"type": "string", "enum": ["yes", "no", "unknown"]}}),
        Tool("trainer_save_run_reflection", "Save a personal run reflection",
             "Use trainer_save_run_reflection to log how a run felt and clear and suppress its recovery prompts. "
             "Choose run_id, latest=true or date. Save his words, a rating or both. It accepts a "
             "1-to-10 feel; it does not return activity fields from Strava or another provider. Runs less than an "
             "hour apart (a warm-up, a race and a cool-down) are one session and all get the note. If he ran at "
             "separate times that day, pass time (HH:MM, his local time) to choose the session.",
             save_run_reflection,
             {"run_id": {"type": "string", "description": "Run ID from trainer_speed."},
              "latest": {"type": "boolean", "description": "Choose the latest run."},
              "date": {"type": "string", "description": "The run date, like 2026-11-26."},
              "source": {"type": "string", "enum": ["coros", "strava", "dieter"]},
              "time": {"type": "string", "description": "When the session started, like 07:15, if he ran more "
                                                        "than once that day."},
              "note": {"type": "string", "description": "His own words."},
              "clear_feel": {"type": "boolean", "description": "Explicitly remove an incorrect effort."},
              "feel": {"type": "integer", "minimum": 1, "maximum": 10,
                       "description": "Only explicit overall effort, never pain severity."}}),
        Tool("trainer_injury_record", "Record an injury or symptom update",
             "Save one health/training statement exactly once, preserving the original words and provenance. Use "
             "for a symptom, trend, intervention or response the person just reported or an authorized assistant "
             "actually retrieved. observed_start/end say when it happened; reported_at says when it was told. "
             "Never invent a time, severity, workout link or resolution: omit it and explain material uncertainty. "
             "Explicit workout_ids clear and suppress those runs' recovery prompts. Use trainer_save_run_reflection "
             "to log how a run felt. This records evidence, not a diagnosis or a claim that training caused it.",
             injury_record, {
                 "statement": {"type": "string", "description": "The person's original words."},
                 "source_kind": {"type": "string", "description": "assistant, recovery_checkin, reflection, etc."},
                 "source_id": {"type": "string", "description": "Stable source reference, when available."},
                 "reported_at": {"type": "string", "description": "ISO report time; defaults to now."},
                 "observed_start": {"type": "string", "description": "ISO date/time when observed, if known."},
                 "observed_end": {"type": "string"},
                 "observed_precision": {"type": "string", "enum": list(injuries.PRECISIONS)},
                 "body_location": {"type": "string"},
                 "laterality": {"type": "string", "enum": list(injuries.LATERALITIES)},
                 "symptom": {"type": "string"}, "severity": {"type": "number"},
                 "severity_min": {"type": "number"}, "severity_max": {"type": "number"},
                 "severity_unit": {"type": "string"},
                 "trend": {"type": "string", "enum": list(injuries.TRENDS)},
                 "training_effect": {"type": "string"},
                 "context": {"type": "string", "enum": list(injuries.CONTEXTS)},
                 "intervention_text": {"type": "string"}, "intervention_label": {"type": "string"},
                 "response_text": {"type": "string"}, "response_label": {"type": "string"},
                 "interpretation_status": {"type": "string", "enum": list(injuries.STATUSES)},
                 "uncertainty": {"type": "string"}, "episode_id": {"type": "integer"},
                 "workout_ids": {"type": "array", "items": {"type": "string"}},
                 "link_basis": {"type": "string", "enum": list(injuries.LINK_BASES)},
                 "supersedes_id": {"type": "integer"}}, required=("statement",)),
        Tool("trainer_injury_history", "Injury and symptom history",
             "Retrieve this person's episodes and current observations with original words, provenance, observed "
             "and report times, uncertainty, interventions and corrections. Before answering a personalized "
             "injury/training relationship question, call this first, then trainer_injury_timeline and "
             "trainer_injury_exposures. Missing reports are not reports of no symptoms.",
             injury_history, {"episode_id": {"type": "integer"}}, read_only=True),
        Tool("trainer_injury_timeline", "Injury and training timeline",
             "Interleave symptom evidence and imported activities in observed-time order. Use after injury history "
             "to inspect ordering, counterexamples and competing exposures. Overlapping uncertain times are not "
             "forced into an order; temporal association must not be described as causation.",
             injury_timeline, {"start": {"type": "string"}, "end": {"type": "string"}}, read_only=True),
        Tool("trainer_injury_exposures", "Training before an injury observation",
             "For one observation, retrieve preceding 24/48/72-hour and 7-day imported activity windows. Activities "
             "must end before the earliest possible observed time; boundary activities are separate. Review missing "
             "coverage, counterexamples, interventions and competing exposures before drawing a non-causal conclusion.",
             injury_exposures, {"observation_id": {"type": "integer"}},
             required=("observation_id",), read_only=True),
        Tool("trainer_injury_correlations", "Compare injury observations and prior training",
             "Only after calling trainer_injury_history, timeline and exposures: compare worsening, improving and "
             "unchanged observations in the selected preceding window. Inspect counterexamples, interventions, "
             "competing exposures and missing coverage. Report temporal associations in non-causal language; do "
             "not call an absent report symptom-free, and do not turn sparse evidence into a coefficient.",
             injury_correlations, {
                 "episode_id": {"type": "integer"},
                 "hours": {"type": "integer", "enum": [24, 48, 72, 168]}}, read_only=True),
        Tool("trainer_injury_patterns", "Find recurring descriptive injury patterns",
             "Only after retrieving injury history, timeline, exposures and comparisons: list recurring descriptive "
             "patterns that pass minimum sample rules, together with contradicting examples and limitations. "
             "Never present these as a diagnosis, prediction, risk score or claim that training caused symptoms.",
             injury_patterns, {
                 "episode_id": {"type": "integer"},
                 "hours": {"type": "integer", "enum": [24, 48, 72, 168]}}, read_only=True),
        Tool("trainer_injury_backfill", "Preview or import existing injury evidence",
             "Review symptom-bearing recovery check-ins and run reflections already authorized for this person. "
             "Omit commit for a dry-run count first; set commit true only after reviewing that summary. Repeated "
             "imports are idempotent. Imported normalization stays needs_review and never treats silence as no pain.",
             injury_backfill, {"commit": {"type": "boolean", "description": "False previews; true imports."}}),
        Tool("trainer_recovery", "How he's felt lately",
             "His latest recovery check-ins: when, what he said, the read (fresh / a bit tired / sore / hurting), "
             "where it hurt, and the runs they followed.",
             recent_recovery, {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}, read_only=True),
    ])
