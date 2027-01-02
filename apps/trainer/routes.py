"""Trainer's new pages (docs/trainer_plan.md): This week, the Sunday check-in, his usual week, a session, and the
calendar feed his phone subscribes to.

The older Trainer pages (history, Strava imports, workout library, upcoming/past, settings, the old coach mode)
were removed in Nov 2026; Strava's connect/callback/disconnect endpoints are still in api.py.
"""

import csv
import contextvars
import io
import json
import os
from datetime import date, timedelta
from pathlib import Path

import threading
import time

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ai_usage, ui
from database import get_current_user_id, reset_current_user_id, set_current_user_id

from . import activity_history, analysis, clock, coach, coach_reader, coros, guidance_store, injuries, invites, labels, legload, multiweek, onboarding, plan, race_result, recovery, rides, runpage, sessions, shoes, source_policy, speed, sprint_load, strava, zepp
from .manifest import APP

_state = {"db": None}
_viewing = contextvars.ContextVar("trainer_viewing", default=None)
router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
BASE = "/apps/trainer"
REPORT_URL = BASE + "/feedback"
TABS = (
    ("Overview", BASE),
    ("This week", BASE + "/week"),
    ("Plan a block", BASE + "/plan"),
    ("My coach", BASE + "/my-coach"),
    ("Sunday check-in", BASE + "/checkin"),
    ("Usual week", BASE + "/usual"),
    ("Log", BASE + "/log"),
    ("Injury history", BASE + "/injuries"),
    ("Shoes", BASE + "/shoes"),
)


def configure(db):
    _state["db"] = db


def configure_coros(blobs):
    """Where COROS FIT files are kept (core/media's Blobs: a local folder plus Cloud Storage)."""
    _state["coros_blobs"] = blobs


def coros_client():
    return coros.Coros(_state["db"], _state.get("coros_blobs"))


def zepp_importer():
    return zepp.ZeppImporter(_state["db"])


def history():
    return activity_history.ActivityHistory(_state["db"])


def _here(request, path):
    """This site's own address for a path (live or a preview), for COROS's sign-in to come back to."""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto.split(',')[0].strip()}://{host}{path}"


def store():
    return plan.PlanStore(_state["db"])


def shoe_store():
    return shoes.ShoeStore(_state["db"])


def check_in():
    """Shoes from Strava onto new runs, and a recovery check-in if one is due (apps/trainer/recovery.py, posted to
    For you). Quiet on errors: never breaks a page."""
    from core.notify import routes as notify_routes

    try:
        shoe_store().from_strava()
    except Exception as exc:
        print(f"Warning: shoes from Strava failed: {exc!r}")
    try:
        if not _viewing.get():
            recovery.check(_state["db"], notify_routes.store(), get_current_user_id(),
                           races=plan.race_bests(store().settings()))
    except Exception as exc:
        print(f"Warning: recovery check-in failed: {exc!r}")
    try:
        if not _viewing.get() and get_current_user_id():
            label_store().prompt_new(notify_routes.store())
    except Exception as exc:
        print(f"Warning: label prompt failed: {exc!r}")


def tick(user_id):
    """The hourly clock (core/notify): take in Strava's new runs, read them, then a recovery check-in if one's due,
    so a big effort gets its question (and push) soon after he finishes, not when he next opens Dieter."""
    try:
        s = sync()
        if s.status()["pending"]:
            s.process(10)
        speed.fill(s, user_id, limit=5)
    except Exception as exc:
        print(f"Warning: Trainer tick couldn't read new runs: {exc!r}")
    try:   # Studio #120: events an older build skipped go back in
        s = sync()
        if s.requeue_skipped():
            s.process(10)
    except Exception as exc:
        print(f"Warning: Trainer tick couldn't requeue runs: {exc!r}")
    score_sprint_load(user_id)
    check_in()


def score_sprint_load(user_id):
    """Studio #256: a new watch run gets its sprint load on the clock, not only when a tool asks for it."""
    try:
        return sprint_load.refresh(_state["db"], user_id)
    except Exception as exc:
        print(f"Warning: Trainer couldn't score sprint load for user {user_id}: {exc!r}")
        return None


def coros_clock_tick(budget_seconds=60, monotonic=time.monotonic):
    """Check every connected COROS account, oldest first, without starting work beyond the request budget."""
    client = coros_client()
    deadline = monotonic() + budget_seconds
    checked = 0
    for user_id in client.connected_users():
        if monotonic() >= deadline:
            break
        token = set_current_user_id(user_id)
        try:
            client.sync(user_id, force=True)
            sync().release_held(user_id)
            checked += 1
            score_sprint_load(user_id)
        except Exception as exc:
            print(f"Warning: Trainer clock couldn't check COROS for user {user_id}: {exc!r}")
        finally:
            reset_current_user_id(token)
    return checked


def today():
    """Trainer's Today card: today's sessions. (Recovery check-ins reach Today through For you.)"""
    card = store().today()
    check_in()
    card["after_run"] = 0
    try:
        new = coaching().new_for_me()
        card["coach_new"] = {"count": len(new), "first": new[0]} if new else None
    except Exception as exc:
        print(f"Warning: coach workouts for Today failed: {exc!r}")
        card["coach_new"] = None
    return card


def sync():
    return strava.Sync(_state["db"], os.getenv("STRAVA_CLIENT_ID", ""), os.getenv("STRAVA_CLIENT_SECRET", ""))


_catching_up = threading.Lock()


def catch_up(limit=5):
    """Look for new activities (Strava events still waiting, then COROS, at most every 10 minutes) without making
    the page wait: it runs alongside, and anything new shows on the next page. Quiet on errors."""
    user_id = get_current_user_id()
    try:   # only start a look when there is one to do (two quick database reads)
        waiting = sync().status()["pending"] or (user_id and coros_client().due(user_id))
    except Exception as exc:
        print(f"Warning: catch-up check failed: {exc!r}")
        return
    if not waiting or not _catching_up.acquire(blocking=False):   # one look at a time
        return
    try:
        threading.Thread(target=_catch_up, args=(user_id, limit), daemon=True).start()
    except Exception:
        _catching_up.release()
        raise


def _catch_up(user_id, limit):
    try:
        try:
            s = sync()
            if s.status()["pending"]:
                s.process(limit)
        except Exception as exc:
            print(f"Warning: Strava catch-up failed: {exc!r}")
        try:   # COROS has no push: new activities are fetched when Trainer or Today opens
            if user_id:
                coros_client().sync(user_id)
                sync().release_held(user_id)   # Studio #184: after COROS has had its look
        except Exception as exc:
            print(f"Warning: COROS catch-up failed: {exc!r}")
    finally:
        _catching_up.release()


def _is_runner():
    """Signed in with a runner account (apps/trainer/invites.py): Trainer only, no household dock or Studio. While
    viewing an athlete, it's whoever is viewing (the request runs as the athlete)."""
    viewing = _viewing.get()
    user_id = viewing["viewer_id"] if viewing and viewing.get("viewer_id") else get_current_user_id()
    if not user_id or "db" not in _state:
        return False
    row = _state["db"].connect().execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row["role"] == invites.RUNNER_ROLE)


def _trainer_allowance_view(status):
    if not status:
        return None
    daily, monthly = status["daily"], status["monthly"]
    binding = status.get("binding")
    if binding == "disabled":
        message = "AI is not enabled for this Trainer account. Deterministic analytics still work."
    elif binding == "daily":
        message = f"Daily AI credits are used. They reset {daily['reset_at']}. Analytics still work."
    elif binding == "monthly":
        message = f"Monthly AI credits are used. They reset {monthly['reset_at']}. Analytics still work."
    elif binding == "shared":
        message = f"The shared beta AI allowance is used. It resets {status['shared']['reset_at']}. Analytics still work."
    else:
        message = (f"AI credits: {daily['remaining']} of {daily['limit'] + daily['granted']} left today; "
                   f"{monthly['remaining']} of {monthly['limit'] + monthly['granted']} left this month.")
    deep = status.get("deep") or {}
    return {"message": message, "available": status["enabled"] and binding is None,
            "near_limit": binding is not None or daily["remaining"] <= 1 or monthly["remaining"] <= 5,
            "deep_daily_remaining": deep.get("daily_remaining", 0),
            "deep_daily_limit": deep.get("daily_limit", 0),
            "deep_monthly_remaining": deep.get("monthly_remaining", 0),
            "deep_monthly_limit": deep.get("monthly_limit", 0)}


def render(name, **context):
    if _is_runner():
        context.setdefault("runner_view", True)
        context.setdefault("report_url", None)
        if _viewing.get():   # a runner who coaches: Ask Dieter about the athlete (coach_chat.py), no household menu
            context.setdefault("ask_only", True)
            context.setdefault("nav_apps", ())
    uid = get_current_user_id()
    if uid and _state.get("db") is not None and not _viewing.get():
        ai_access = source_policy.trainer_ai_access(_state["db"], uid)
        context.setdefault("trainer_ai_access", ai_access)
        if not ai_access["allowed"]:
            context.setdefault("ask_disabled", True)
        else:
            context.setdefault("ai_allowance", _trainer_allowance_view(ai_usage.status(uid)))
    context.setdefault("trainer_viewing", _viewing.get())
    context.setdefault("app", APP)
    context.setdefault("tabs", TABS)
    context.setdefault("report_url", REPORT_URL)
    context.setdefault("kinds", plan.KINDS)
    context.setdefault("statuses", plan.STATUSES)
    return HTMLResponse(_templates.get_template(name).render(**context))


def back(url, fallback=BASE):
    return RedirectResponse(url if url and url.startswith("/") and not url.startswith("//") else fallback,
                            status_code=303)


def _start(week):
    try:
        return plan.week_start(week) if week else plan.week_start(clock.today())
    except ValueError:
        return plan.week_start(clock.today())


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except plan.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _injury_guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except injuries.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get(BASE + "/injuries")
def injury_history_page(saved: str = ""):
    user = get_current_user_id()
    history = injuries.history(_state["db"], user)
    stream = injuries.timeline(_state["db"], user)["events"]
    return render("trainer_injuries.html", title="Injury history", current=BASE + "/injuries",
                  page_url=BASE + "/injuries", history=history, events=list(reversed(stream)), saved=saved)


@router.post(BASE + "/injuries/episodes")
def injury_episode_add(title: str = Form(...), body_location: str = Form(""),
                       laterality: str = Form("unknown")):
    _injury_guard(injuries.create_episode, _state["db"], get_current_user_id(), title,
                  body_location, laterality)
    return back(BASE + "/injuries?saved=episode")


@router.post(BASE + "/injuries/{observation_id}/group")
def injury_group(observation_id: int, episode_id: str = Form("")):
    _injury_guard(injuries.assign_episode, _state["db"], get_current_user_id(), observation_id, episode_id)
    return back(BASE + "/injuries?saved=grouped")


@router.post(BASE + "/injuries/{observation_id}/correct")
def injury_correct(observation_id: int, original_text: str = Form(...), observed_start: str = Form(""),
                   body_location: str = Form(""), laterality: str = Form("unknown"),
                   symptom: str = Form(""), trend: str = Form("unknown"), context: str = Form("unknown"),
                   episode_id: str = Form("")):
    _injury_guard(injuries.correct, _state["db"], get_current_user_id(), observation_id, original_text,
                  observed_start=observed_start or None, body_location=body_location, laterality=laterality,
                  symptom=symptom, trend=trend, context=context, episode_id=episode_id or None)
    return back(BASE + "/injuries?saved=corrected")


# ---------------------------------------------------------------- This week


@router.get(BASE)
def overview(request: Request, week: str = "", checked: str = "", show: str = "run"):
    """The landing page: this week at a glance, weekly mileage, fitness and speed. (?week=... is This week.)
    show: run (the running overview), ride (rides week by week and the ride list) or all (every workout)."""
    if week:
        return this_week(request, week)
    catch_up()
    check_in()
    if show in ("ride", "all"):
        db, user = _state["db"], get_current_user_id()
        view = store().week_view(clock.today())
        numbers = analysis.overview(db, user, miles_target=view["totals"]["miles_target"])
        goals = store().settings()
        return render("trainer_overview.html", title="Trainer", current=BASE, page_url=f"{BASE}?show={show}",
                      show=show, view=view, o=numbers, getting={"on": False},
                      ride_goal=float(goals["ride_miles"]), combined_goal=float(goals["combined_miles"]),
                      rides_data=rides.recent(db, user, weeks=16) if show == "ride" else None,
                      everything=analysis.all_workouts(db, user) if show == "all" else None)
    s = store()
    view = s.week_view(clock.today())
    numbers = analysis.overview(_state["db"], get_current_user_id(), miles_target=view["totals"]["miles_target"],
                                races=plan.race_bests(s.settings()))
    user = get_current_user_id()
    profile = _state["db"].get_trainer_profile(user)
    connected = bool(profile and dict(profile).get("strava_refresh_token"))
    history_done = sync().history_state(user)[0] if connected else True
    getting = {"on": connected and (not history_done or numbers["speed"]["waiting"] > 0),
               "history_done": history_done, "left": numbers["speed"]["waiting"]}
    sh = shoe_store()
    # Coach workouts with the paces Dieter picked: new ones for the athlete; for a coach in full view (temporary),
    # the ones coming up, so they can see the paces.
    model = _my_model()
    c = coaching()
    coach_new = (c.new_for_me() if not _viewing.get()
                 else [w for w in c.for_me() if w["day"] >= clock.today().isoformat()][:5])
    _fit(coach_new, model)
    return render("trainer_overview.html", title="Trainer", current=BASE, page_url=BASE, show="run", view=view,
                  coach_new=coach_new, tank=_speed_tank(numbers["speed"], c, model),
                  checked=checked if checked in ("saved", "skipped") else "",
                  guidance=analysis.week_guidance(view), o=numbers, getting=getting, after_run=[],
                  trainer_guidance=guidance_store.safe_current(_state["db"], user, s, clock.today()) if not _viewing.get() else None,
                  recovery=guidance_store.safe_recovery(_state["db"], user, limit=3) if not _viewing.get() else [],
                  shoe_list=sh.shoes(include_retired=False), feels=shoes.FEELS,
                  today=[s for d in view["days"] if d["is_today"] for s in d["sessions"]])


@router.get(BASE + "/run/{external_id}")
def run_page(external_id: str):
    """One run in detail: what was fast, the route map and speed graph together (slide along the graph to read any
    moment, zoom in), speed work, best steady efforts."""
    if not external_id.isalnum():  # a Strava id, or a COROS label id
        raise HTTPException(status_code=404, detail="No such run.")
    s = store()
    try:   # a run older than a year was never read (speed.fill goes back a year): read it now, once
        speed.read_now(sync(), get_current_user_id(), external_id)
    except Exception as exc:
        print(f"Warning: couldn't read run {external_id} now: {exc}")
    settings = s.settings()
    r = runpage.explore(_state["db"], get_current_user_id(), external_id, races=plan.race_bests(settings),
                        pace_unit=settings.get("pace_unit", "mi"))
    if not r:
        raise HTTPException(status_code=404, detail="That run isn't in your log.")
    sh = shoe_store()
    raw_session = sessions.session_of(_state["db"], get_current_user_id(), r["day"], external_id)
    run_session = sessions.view(raw_session, _state['db'], get_current_user_id())
    race = _race(raw_session)
    workout_id = sh.workout_id(external_id)
    checkin_run = sh._run(_state["db"].connect().execute("SELECT * FROM trainer_imported_workouts WHERE id = ?",
                                                         (workout_id,)).fetchone()) if workout_id else None
    return render("trainer_run.html", title=r["title"], r=r, current=BASE, page_url=f"{BASE}/run/{external_id}",
                  checkin_run=checkin_run, saved=sh.for_run(workout_id) if workout_id else None,
                  shoe_list=sh.shoes(include_retired=False), feels=shoes.FEELS, run_session=run_session,
                  race=race, race_here=bool(race and external_id in race["ids"]))


def _race(raw_session):
    """The race summary of a run session (Studio #185); None when it isn't a race or can't be read."""
    try:
        return race_result.for_session(_state["db"], get_current_user_id(), raw_session)
    except Exception as exc:
        print(f"Warning: couldn't read the race result: {exc}")
        return None


@router.post(BASE + "/run/{external_id}/supplements/remove")
def remove_supplement(external_id: str, addition: str = Form(...)):
    from . import run_supplements
    if _viewing.get() or not external_id.isalnum() or not get_current_user_id():
        raise HTTPException(status_code=404, detail="No such run.")
    try:
        key = run_supplements.save(_state["db"], get_current_user_id(), external_id, [],
                                   clear=addition == "all", remove=None if addition == "all" else int(addition))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return RedirectResponse(f"{BASE}/run/{key}", status_code=303)


@router.post(BASE + "/run/{external_id}/grade")
def run_grade(external_id: str, group: str = Form(...), grade: str = Form(""), reset: str = Form("")):
    user = get_current_user_id()
    if _viewing.get() or not user or not external_id.isalnum():
        raise HTTPException(status_code=404, detail="No such run.")
    try:
        value = None if reset == "1" else float(grade)
        changed = speed.set_group_grade(_state["db"], user, external_id, group, value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Enter a grade between -100 and 100 percent.") from None
    if not changed:
        raise HTTPException(status_code=404, detail="Reload the run to see its current fast stretches.")
    return RedirectResponse(f"{BASE}/run/{external_id}#fast-stretches", status_code=303)


@router.post(BASE + "/run/{external_id}/pace-fit")
def run_pace_fit(external_id: str, policy: str = Form("auto")):
    """Choose whether one run may contribute efforts to threshold-pace fitting."""
    if not external_id.isalnum() or not speed.set_fit_policy(_state["db"], get_current_user_id(), external_id, policy):
        raise HTTPException(status_code=404, detail="That run isn't in your log.")
    return RedirectResponse(f"{BASE}/run/{external_id}", status_code=303)


@router.post(BASE + "/run/{external_id}/race")
def run_race_save(external_id: str, official: str = Form(""), certified: str = Form("")):
    """Save a race's official time and whether the course is certified (Studio #185)."""
    if not external_id.isalnum():
        raise HTTPException(status_code=404, detail="No such run.")
    official = official.strip()
    seconds = race_result.parse_time(official) if official else None
    if official and not seconds:
        raise HTTPException(status_code=400, detail="Give the official time like 18:17 or 1:23:45.")
    race_result.save(_state["db"], get_current_user_id(), external_id, official_seconds=seconds,
                     certified=certified == "1")
    return RedirectResponse(f"{BASE}/run/{external_id}", status_code=303)


# ---------------------------------------------------------------- inviting runners (apps/trainer/invites.py)


def join_page(token, invite, error="", name="", email="", app="trainer", named=False):
    """A friend's invite link (api.py /join/<token> makes the account)."""
    return render("trainer_join.html", title=f"Join Deeter {app.title()}", page_url="/join", token=token, invite=invite,
                  error=error, runner_name=name, email=email, invite_app=app, named_invite=named)


@router.get(BASE + "/invites")
def invites_page(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=404, detail="Not found.")
    store = invites.Invites(_state["db"])
    current = store.current()
    link = f"{_here(request, '/join/')}{current['token']}" if current else ""
    return render("trainer_invites.html", title="Invite runners", current=BASE + "/invites",
                  page_url=BASE + "/invites", link=link, joined=store.joined())


@router.post(BASE + "/invites")
def invites_new_link(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=404, detail="Not found.")
    invites.Invites(_state["db"]).new_link(get_current_user_id())
    return back(BASE + "/invites")


@router.post(BASE + "/invites/off")
def invites_off(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=404, detail="Not found.")
    invites.Invites(_state["db"]).turn_off()
    return back(BASE + "/invites")


@router.get(BASE + "/welcome")
def welcome_page(error: str = ""):
    """A new runner's first stop: pick COROS (sync + AI) or Strava (analytics only), connect, and learn Trainer."""
    uid = get_current_user_id()
    status = coros_client().status(uid)
    profile = _state["db"].get_trainer_profile(uid) if uid else None
    strava_connected = bool(profile and dict(profile).get("strava_refresh_token"))
    consent = onboarding.Onboarding(_state["db"]).get(uid)
    ai_access = source_policy.trainer_ai_access(_state["db"], uid)
    strava_signup_enabled = (os.getenv("TRAINER_STRAVA_SIGNUP_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"})
    return render("trainer_welcome.html", title="Welcome", current=BASE, page_url=BASE + "/welcome",
                  coros_status=status, strava_connected=strava_connected, consent=consent,
                  consent_error=error, trainer_ai_access=ai_access,
                  strava_signup_enabled=strava_signup_enabled,
                  default_daily=ai_usage.DEFAULT_DAILY_LIMIT, default_monthly=ai_usage.DEFAULT_MONTHLY_LIMIT,
                  privacy_version=onboarding.PRIVACY_VERSION, terms_version=onboarding.TERMS_VERSION)


@router.post(BASE + "/welcome/consent")
def welcome_consent(provider: str = Form(""), privacy: str = Form(""), terms: str = Form("")):
    try:
        onboarding.Onboarding(_state["db"]).accept(
            get_current_user_id(), provider, privacy == "yes", terms == "yes"
        )
    except ValueError as exc:
        return welcome_page(str(exc))
    return back(BASE + "/welcome")


PRIVACY_UPDATED = "November 28, 2026"   # change with the page's content (trainer_privacy.html)


@router.get("/privacy")
def privacy_page():
    """askdieter.ai/privacy: public (api.py lists it). People write to privacy@askdieter.ai (a Namecheap email
    forward to Curtis), or DIETER_CONTACT_EMAIL when that's set."""
    return render("trainer_privacy.html", title="Privacy", page_url="/privacy", updated=PRIVACY_UPDATED,
                  contact=os.getenv("DIETER_CONTACT_EMAIL", "").strip() or "privacy@askdieter.ai")


@router.get(BASE + "/rides")
def rides_page():
    """Rides moved to the Overview's Ride view."""
    return back(BASE + "?show=ride")


@router.get(BASE + "/ride/{external_id}")
def ride_page(external_id: str):
    """One ride: speed, heart rate, the route coloured by speed (outdoors) or power over the ride (Zwift), laps,
    heart-rate zones (apps/trainer/rides.py)."""
    if not external_id.isalnum():
        raise HTTPException(status_code=404, detail="No such ride.")
    r = rides.detail(_state["db"], get_current_user_id(), external_id, sync=sync())
    if not r:
        raise HTTPException(status_code=404, detail="That ride isn't in your log.")
    return render("trainer_ride.html", title=r["title"], r=r, current=BASE, page_url=f"{BASE}/ride/{external_id}")


@router.get("/trainer")
def landing_page(request: Request):
    """askdieter.ai/trainer: the public landing page (open to anyone; api.py lists it as public)."""
    return render("trainer_landing.html", title="Deeter Trainer", page_url="/trainer",
                  signed_in=bool(getattr(request.state, "current_user", None)))


@router.get(BASE + "/run/{external_id}/share")
def run_share(external_id: str):
    """Screenshot view: the run as one card (heat map, pace, speed points, the week's speed load) to post on Strava.
    No app chrome, so a phone screenshot is just the card."""
    if not external_id.isalnum():  # a Strava id, or a COROS label id
        raise HTTPException(status_code=404, detail="No such run.")
    s = store()
    races = plan.race_bests(s.settings())
    r = runpage.detail(_state["db"], get_current_user_id(), external_id, races=races)
    if not r:
        raise HTTPException(status_code=404, detail="That run isn't in your log.")
    monday = r["day"] - timedelta(days=r["day"].weekday())
    week = speed.weekly(_state["db"], get_current_user_id(), [monday], races).get(monday) or {}
    return render("trainer_share.html", title=r["title"], r=r, week=week, current=BASE,
                  page_url=f"{BASE}/run/{external_id}/share")


@router.get(BASE + "/run/{external_id}/explore")
def run_explore(external_id: str):
    """The old Explore page: its map and graph are on the run page now, so old links land there."""
    if not external_id.isalnum():  # a Strava id, or a COROS label id
        raise HTTPException(status_code=404, detail="No such run.")
    return RedirectResponse(f"{BASE}/run/{external_id}#explore", status_code=301)


@router.get(BASE + "/speed/how")
def speed_how():
    """How these numbers work: threshold pace, speed points, the safe limit, near-sprint running, in plain words."""
    e = speed.explain(_state["db"], get_current_user_id(), races=plan.race_bests(store().settings()))
    return render("trainer_speed_how.html", title="How these numbers work", e=e, current=BASE,
                  page_url=f"{BASE}/speed/how")


@router.get(BASE + "/speed/how/math")
def speed_math():
    """The math behind the Speed section: formulas, his own values, and the sources."""
    e = speed.explain(_state["db"], get_current_user_id(), races=plan.race_bests(store().settings()))
    return render("trainer_speed_math.html", title="The math", e=e, current=BASE, page_url=f"{BASE}/speed/how/math")


@router.get(BASE + "/capstone/results")
def capstone_results():
    """Watch-derived warnings compared only with recorded next-morning outcomes."""
    return render(
        "trainer_capstone_results.html",
        title="Capstone warning results",
        rows=recovery.warning_outcomes(_state["db"], get_current_user_id()),
        tabs=TABS,
        current=BASE,
        page_url=f"{BASE}/capstone/results",
    )


@router.get(BASE + "/speed/{monday}")
def speed_week(monday: str):
    """One week's runs with their speed points, the week's total and its safe limit."""
    try:
        start = plan.week_start(date.fromisoformat(monday))
    except ValueError:
        raise HTTPException(status_code=404, detail="No such week.") from None
    week = speed.week_runs(_state["db"], get_current_user_id(), start, races=plan.race_bests(store().settings()))
    label = f"Week of {start:%b} {start.day}"
    load = legload.week_scores(_state["db"], get_current_user_id(), [r["id"] for r in week["runs"]],
                               speed.easy_speed(_state["db"], get_current_user_id(), start + timedelta(days=6)))
    return render("trainer_speed_week.html", title=label, label=label, w=week, start=start, leg=load,
                  gap=legload.week_relative_effort(_state["db"], get_current_user_id(), load),
                  prev=(start - timedelta(weeks=1)).isoformat(), next=(start + timedelta(weeks=1)).isoformat(),
                  current=BASE, page_url=f"{BASE}/speed/{start.isoformat()}")


@router.get(BASE + "/week")
def this_week(request: Request, week: str = ""):
    catch_up()
    start = _start(week)
    calendar = store()
    view = calendar.week_view(start)
    try:
        ride_evidence = multiweek.ride_week_evidence(
            _state["db"], get_current_user_id(), start, plan.race_bests(store().settings()))
    except Exception as exc:
        print(f"Warning: Trainer ride suggestion failed: {exc!r}")
        ride_evidence = {"substantial": False}
    return render("trainer_week.html", title="This week", view=view, current=BASE + "/week",
                  page_url=f"{BASE}/week?week={view['start']}", this_monday=plan.week_start(clock.today()).isoformat(),
                  upcoming=calendar.upcoming_weeks(),
                  ride_evidence=ride_evidence)


def _multiweek_anchors(settings, start, fallback_miles=0):
    user_id = get_current_user_id()
    try:
        return multiweek.history_anchors(_state["db"], user_id, start, plan.race_bests(settings))
    except Exception as exc:
        print(f"Warning: Trainer plan history anchors failed: {exc!r}")
        return {"trailing_4": float(fallback_miles or 0), "trailing_12": float(fallback_miles or 0),
                "proven_peak": 0,
                "threshold_minutes": 0, "ride_aerobic_minutes": 0, "ride_threshold_minutes": 0,
                "speed_points": 0, "safe_speed_limit": 0, "near_sprint_limit": 0,
                "threshold_pace": "", "injury_trend": "", "injury_summary": ""}


@router.get(BASE + "/plan")
def multiweek_page():
    calendar = store()
    settings = calendar.settings()
    start = plan.next_week_start().isoformat()
    anchors = _multiweek_anchors(settings, start, settings.get("miles") or 0)
    anchors["ambitious_eligible"], anchors["ambitious_reason"] = multiweek.ambitious_gate(**anchors)
    anchors["usual_days"] = plan.usual_days(settings, anchors.get("typical_run_days"))
    return render("trainer_multiweek.html", title="Plan a training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=None, draft_json="", settings=settings,
                  current_block=calendar.block_overview(),
                  anchors=anchors, start=start, days=plan.DAYS, blocks=multiweek.BLOCKS,
                  coaches=coaching().my_coaches(), review_access=[])


@router.post(BASE + "/plan")
def multiweek_preview(goal: str = Form(...), start: str = Form(...), race_date: str = Form(""),
                      baseline_miles: str = Form(""), available_days: list[str] = Form(...),
                      minutes_per_day: str = Form("60"), long_run_minutes: str = Form("120"),
                      peak_miles: str = Form(""), tuneup_races: str = Form(""),
                      down_weeks: str = Form(""), preserve_speed_reserve: str = Form(""),
                      symptom_status: str = Form(""),
                      progression_pace: str = Form("standard"), cross_training_mode: str = Form("run_focused"),
                      target_bike_miles: str = Form(""),
                      block: str = Form("automatic"),
                      mode: str = Form("self_coached"), constraints: str = Form(""),
                      profile: str = Form("5k_10k"), weeks: str = Form("auto"),
                      threshold_minutes: str = Form("0"), speed_points: str = Form("0"),
                      safe_speed_limit: str = Form("0"), near_sprint_limit: str = Form("0"),
                      threshold_pace: str = Form("")):
    settings = store().settings()
    explicit_start = str(baseline_miles or "").strip()
    anchors = _multiweek_anchors(settings, start, settings.get("miles") or 0)
    draft = _guard(multiweek.draft, start=start, goal=goal, race_date=race_date,
                   baseline_miles=explicit_start or anchors.get("trailing_4") or settings.get("miles") or 0,
                   baseline_override=explicit_start or None,
                   available_days=available_days,
                   minutes_per_day=minutes_per_day, long_run_minutes=long_run_minutes,
                   peak_miles=peak_miles, tuneup_races=tuneup_races, down_weeks=down_weeks,
                   preserve_speed_reserve=bool(preserve_speed_reserve),
                   symptom_status=symptom_status, progression_pace=progression_pace,
                   cross_training_mode=cross_training_mode, target_bike_miles=target_bike_miles,
                   block=block, mode=mode,
                   constraints=constraints, settings=settings, profile=profile, weeks=weeks,
                   **anchors)
    return render("trainer_multiweek.html", title="Review training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=draft, draft_json=multiweek.serialize(draft),
                  settings=settings, anchors=anchors, start=start, days=plan.DAYS, blocks=multiweek.BLOCKS,
                  conflicts=multiweek.conflicts(draft, store()), decisions=[],
                  coaches=coaching().my_coaches(), review_access=[])


@router.post(BASE + "/plan/reviews/grant")
def multiweek_review_grant(draft_json: str = Form(...), coach_id: int = Form(...)):
    draft = _guard(multiweek.deserialize, draft_json)
    linked = next((c for c in coaching().my_coaches() if c["coach_id"] == coach_id), None)
    if not linked:
        raise HTTPException(status_code=403, detail="That coach is not linked to your Trainer.")
    _guard(multiweek.grant_review, _state["db"], get_current_user_id(), draft, coach_id, linked["name"])
    return render("trainer_multiweek.html", title="Review training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=draft, draft_json=draft_json, settings=store().settings(),
                  start=draft["weeks"][0]["start"], days=plan.DAYS, blocks=multiweek.BLOCKS,
                  conflicts=multiweek.conflicts(draft, store()), decisions=[], coaches=coaching().my_coaches(),
                  review_access=multiweek.active_reviews(_state["db"], get_current_user_id()))


@router.post(BASE + "/plan/reviews/revoke")
def multiweek_review_revoke(draft_json: str = Form(...), coach_id: int = Form(...)):
    draft = _guard(multiweek.deserialize, draft_json)
    _guard(multiweek.revoke_review, _state["db"], get_current_user_id(), draft, coach_id)
    return render("trainer_multiweek.html", title="Review training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=draft, draft_json=draft_json, settings=store().settings(),
                  start=draft["weeks"][0]["start"], days=plan.DAYS, blocks=multiweek.BLOCKS,
                  conflicts=multiweek.conflicts(draft, store()), decisions=[], coaches=coaching().my_coaches(),
                  review_access=multiweek.active_reviews(_state["db"], get_current_user_id()))


@router.post(BASE + "/athletes/{athlete_id}/plan-reviews/{draft_key}")
def coach_plan_review(athlete_id: int, draft_key: str, status: str = Form(...), note: str = Form("")):
    _coach(coaching().coaches_athlete, athlete_id)
    me = get_current_user_id()
    access = next((a for a in multiweek.active_reviews(_state["db"], athlete_id, me)
                   if a["draft_id"] == draft_key), None)
    if not access:
        raise HTTPException(status_code=404, detail="That review request is not active.")
    draft = _guard(multiweek.deserialize, access["draft_json"])
    _guard(multiweek.add_review, _state["db"], athlete_id, draft, me, status, note)
    return back(f"{BASE}/athletes/{athlete_id}#plan-reviews")


@router.post(BASE + "/plan/accept")
def multiweek_accept(draft_json: str = Form(...), weeks_limit: str = Form(""),
                     skip_existing: str = Form(""), conflict_mode: str = Form("")):
    draft = _guard(multiweek.deserialize, draft_json)
    limit = int(weeks_limit) if str(weeks_limit).strip().isdigit() else None
    mode_choice = str(conflict_mode or "").strip().lower()
    replace_existing = mode_choice == "replace"
    skip_flag = bool(skip_existing) or mode_choice == "skip"
    try:
        multiweek.accept(draft, store(), weeks_limit=limit, skip_existing=skip_flag,
                         replace_existing=replace_existing)
    except multiweek.Conflict as exc:
        return render("trainer_multiweek.html", title="Review training block", current=BASE + "/plan",
                      page_url=BASE + "/plan", draft=draft, draft_json=draft_json,
                      settings=store().settings(), start=draft["weeks"][0]["start"],
                      days=plan.DAYS, blocks=multiweek.BLOCKS,
                      conflicts=multiweek.conflicts(draft, store()), decisions=[],
                      coaches=coaching().my_coaches(),
                      review_access=multiweek.active_reviews(_state["db"], get_current_user_id()),
                      accept_error=str(exc))
    except multiweek.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return back(f"{BASE}/plan")


@router.post(BASE + "/plan/adjust")
def multiweek_adjust(draft_json: str = Form(...), week_index: int = Form(...),
                     readiness: str = Form("fresh"), pain_rating: str = Form(""),
                     swap_impact: str = Form(""), run_offset_pct: str = Form("0"),
                     bike_threshold: str = Form(""), bike_note: str = Form("")):
    draft = _guard(multiweek.deserialize, draft_json)
    if week_index < 0 or week_index >= len(draft["weeks"]):
        raise HTTPException(status_code=400, detail="Choose a week in this draft.")
    adjusted = _guard(multiweek.adjust_week, draft["weeks"][week_index], readiness,
                      pain_rating, bool(swap_impact), run_offset_pct, bool(bike_threshold), bike_note)
    draft["weeks"][week_index] = adjusted
    if isinstance(draft.get("macrocycle"), list) and week_index < len(draft["macrocycle"]):
        draft["macrocycle"][week_index].update({
            **multiweek.scheduled_distances(adjusted["sessions"]),
            "threshold_minutes": adjusted["threshold_minutes"],
            "speed_points": adjusted["speed_points"],
            "near_sprint_metres": adjusted["near_sprint_metres"],
            "event_note": f"Adjusted ({adjusted['readiness'].replace('_', ' ')})",
        })
    updated = multiweek.serialize(draft)
    return render("trainer_multiweek.html", title="Adjusted training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=draft, draft_json=updated, settings=store().settings(),
                  start=draft["weeks"][0]["start"], days=plan.DAYS, blocks=multiweek.BLOCKS,
                  conflicts=multiweek.conflicts(draft, store()), decisions=[], coaches=coaching().my_coaches(),
                  review_access=multiweek.active_reviews(_state["db"], get_current_user_id()))


@router.post(BASE + "/plan/review")
def multiweek_review(draft_json: str = Form(...), outcome: str = Form(...)):
    draft = _guard(multiweek.deserialize, draft_json)
    actor = "coach" if _viewing.get() else "athlete"
    decision = _guard(multiweek.record_decision, _state["db"], get_current_user_id(), draft,
                      actor, outcome, store())
    return render("trainer_multiweek.html", title="Review training block", current=BASE + "/plan",
                  page_url=BASE + "/plan", draft=draft, draft_json=draft_json,
                  settings=store().settings(), start=draft["weeks"][0]["start"],
                  days=plan.DAYS, blocks=multiweek.BLOCKS, conflicts=decision["conflicts"],
                  decisions=multiweek.decision_history(_state["db"], get_current_user_id(), draft),
                  saved_decision=decision, coaches=coaching().my_coaches(), review_access=[])


@router.post(BASE + "/week/fill")
def fill_week(week: str = Form(...), replace: str = Form("")):
    _guard(store().fill_week, _start(week), replace=bool(replace))
    return back(f"{BASE}?week={_start(week).isoformat()}")


@router.post(BASE + "/week/bike-offset")
def bike_offset_week(week: str = Form(...), run_offset_pct: str = Form("0"),
                     bike_threshold: str = Form(""), bike_note: str = Form("")):
    start = _start(week)
    current_store = store()
    sessions = current_store.sessions(start)
    adjusted = _guard(multiweek.apply_bike_offset, sessions, run_offset_pct=run_offset_pct,
                      bike_threshold=bool(bike_threshold), bike_note=bike_note)
    for before, after in zip(sessions, adjusted):
        changes = {key: after.get(key) for key in ("kind", "title", "miles", "details", "strides")
                   if after.get(key) != before.get(key)}
        if changes:
            current_store.update_session(before["id"], **changes)
    return back(f"{BASE}?week={start.isoformat()}")


def _sync_coach(session_id, status=None, deleted=False):
    """A plan session that came from a coach workout keeps that workout in step (coach.session_changed)."""
    try:
        coaching().session_changed(session_id, status=status, deleted=deleted)
    except Exception as exc:
        print(f"Warning: keeping the coach workout in step failed: {exc!r}")


@router.post(BASE + "/check")
def check(key: str = Form(...), done: str = Form(""), week: str = Form("")):
    """Check rows on This week: "s-<id>" a session done, "x-<id>" its strides done."""
    kind, _, raw = key.partition("-")
    if kind not in ("s", "x") or not raw.isdigit():
        raise HTTPException(status_code=400, detail="Unknown item.")
    if kind == "s":
        _guard(store().update_session, int(raw), status="done" if done else "planned")
        _sync_coach(int(raw), status="done" if done else "planned")
    else:
        _guard(store().update_session, int(raw), strides_done=1 if done else 0)
    return back(f"{BASE}?week={week}" if week else BASE)


@router.post(BASE + "/habits")
def habits(day: str = Form(...), fueled: str = Form(""), week: str = Form("")):
    if fueled in ("yes", "no"):
        _guard(store().set_habit, day, fueled=fueled == "yes")
    return back(f"{BASE}?week={week}#day-{day}" if week else BASE)


@router.post(BASE + "/sessions/add")
def add_session(day: str = Form(...), kind: str = Form(...), title: str = Form(""), miles: str = Form(""),
                slot: str = Form(""), details: str = Form(""), strides: str = Form("0"), week: str = Form("")):
    _guard(store().add_session, day, kind, title, miles or None, slot, details, strides or 0)
    return back(f"{BASE}?week={week or plan.week_start(day).isoformat()}")


@router.get(BASE + "/sessions/{session_id}")
def session_page(request: Request, session_id: int):
    session = _guard(store().session, session_id)
    return render("trainer_session.html", title=session["title"] or session["kind_label"], session=session,
                  current=BASE, page_url=f"{BASE}/sessions/{session_id}",
                  week=plan.week_start(session["day"]).isoformat())


@router.post(BASE + "/sessions/{session_id}")
def save_session(session_id: int, day: str = Form(...), kind: str = Form(...), title: str = Form(""),
                 miles: str = Form(""), slot: str = Form(""), details: str = Form(""), strides: str = Form("0"),
                 status: str = Form("planned"), note: str = Form("")):
    session = _guard(store().update_session, session_id, day=day, kind=kind, title=title, miles=miles or None,
                     slot=slot, details=details, strides=strides or 0, status=status, note=note)
    _sync_coach(session_id, status=status)
    return back(f"{BASE}?week={plan.week_start(session['day']).isoformat()}")


@router.post(BASE + "/sessions/{session_id}/delete")
def delete_session(session_id: int):
    session = _guard(store().session, session_id)
    store().delete_session(session_id)
    _sync_coach(session_id, deleted=True)
    return back(f"{BASE}?week={plan.week_start(session['day']).isoformat()}")


# ---------------------------------------------------------------- Shoes and the after-run check-in (shoes.py)


def _shoes(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except shoes.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get(BASE + "/shoes")
def shoes_page(request: Request):
    sh = shoe_store()
    _shoes(sh._user)
    return render("trainer_shoes.html", title="Shoes", current=BASE + "/shoes", page_url=BASE + "/shoes",
                  shoes=sh.shoes(), active=sh.shoes(include_retired=False), waiting=sh.waiting(limit=10),
                  feels=shoes.FEELS, today=clock.today().isoformat())


@router.post(BASE + "/shoes/default")
def default_shoe(pair: int = Form(...), effective_at: str = Form(...)):
    _shoes(shoe_store().set_default, pair or None, effective_at)
    return back(BASE + "/shoes")


@router.post(BASE + "/shoes/add")
def add_shoe(name: str = Form(""), brand: str = Form(""), model: str = Form(""), start_miles: str = Form("0")):
    _shoes(shoe_store().add, name, brand, model, start_miles)
    return back(BASE + "/shoes")


@router.post(BASE + "/shoes/{shoe_id}/retire")
def retire_shoe(shoe_id: int, retired: str = Form("")):
    _shoes(shoe_store().retire, shoe_id, bool(retired))
    return back(BASE + "/shoes")


@router.post(BASE + "/after-run/{workout_id}")
def after_run(workout_id: int, shoe_id: str = Form(""), feel: str = Form(""), note: str = Form(""),
              skip: str = Form(""), next: str = Form("")):
    """The after-run check-in: a tap on a pair saves it with how it felt and the note; Skip stops asking."""
    sh = shoe_store()
    if skip or not (shoe_id == "none" or shoe_id.isdigit() or feel.strip() or note.strip()):
        _shoes(sh.skip, workout_id)        # nothing to save: stop asking about this run
        done = "skipped"
    else:
        _shoes(sh.save, workout_id, int(shoe_id) if shoe_id.isdigit() else None,
               None if feel == "clear" else feel, note, clear=shoe_id == "none",
               clear_feel=feel == "clear")
        done = "saved"
    target = next if next.startswith("/") and not next.startswith("//") else BASE
    if target == BASE:
        target = f"{BASE}?checked={done}#after-run"
    return back(target, BASE)


# ---------------------------------------------------------------- Capstone run labels (labels.py): blind on purpose


def label_store():
    return labels.LabelStore(_state["db"])


def _labels(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except labels.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get(BASE + "/labels")
def labels_page(request: Request, saved: str = "", added: str = "", runs: str = ""):
    st = label_store()
    only = st.parse_ids(runs) if runs.strip() else None
    view = _labels(st.page, only)
    return render("trainer_labels.html", title="Label runs", current=BASE + "/labels", page_url=BASE + "/labels",
                  view=view, types=labels.SESSION_TYPES, saved=saved, added=added, runs=runs if only else "")


@router.post(BASE + "/labels/add-day")
def labels_add_day(day: str = Form("")):
    count = _labels(label_store().queue_day, day)
    return back(f"{BASE}/labels?added={count}")


@router.post(BASE + "/labels/{workout_id}")
def labels_save(workout_id: int, session_type: str = Form(""), reps: str = Form(""), rep_metres: str = Form(""),
                reps_unsure: str = Form(""), note: str = Form(""), runs: str = Form("")):
    _labels(label_store().save, workout_id, session_type, reps, rep_metres, bool(reps_unsure), note)
    try:
        from core.notify import routes as notify_routes
        notify_routes.store().done_kind(get_current_user_id(), "labels")
    except Exception as exc:
        print(f"Warning: label prompt not cleared: {exc!r}")
    ids = ",".join(str(i) for i in sorted(labels.LabelStore.parse_ids(runs)))
    return back(f"{BASE}/labels?saved=1" + (f"&runs={ids}" if ids else ""))


# ---------------------------------------------------------------- Coach mode (apps/trainer/coach.py)
# The athlete's pages (my-coach) show their own target times; the coach's pages (athletes) show only what the coach
# wrote and what the athlete answered. Coach pages never read the athlete's runs.


def coaching():
    return coach.CoachStore(_state["db"])


def _coach(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (coach.Invalid, plan.Invalid) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def _my_model():
    return coach.athlete_model(_state["db"], get_current_user_id(), races=plan.race_bests(store().settings()))


def _week_numbers(day):
    """That week's speed numbers for the signed-in (or viewed) athlete: load so far and the limits."""
    monday = plan.week_start(day)
    return speed.weekly(_state["db"], get_current_user_id(), [monday],
                        races=plan.race_bests(store().settings())).get(monday)


def _speed_tank(sp, c, model):
    """This week's speed points as a fuel gauge: what's left under the safe limit, and the part the coach workouts
    lined up for the rest of the week (on My coach or already on the plan, not run yet) would use. None until the
    limit is ready."""
    limit, used = sp.get("work_line"), sp.get("speed_work") or 0
    if not limit:
        return None
    today = clock.today()
    sunday = (today + timedelta(days=6 - today.weekday())).isoformat()
    planned, names = 0, []
    if not _viewing.get():
        try:
            ahead = [w for w in c.for_me() if w["status"] in ("sent", "accepted")
                     and today.isoformat() <= w["day"] <= sunday]
            _fit(ahead, model)
            planned = sum(w["fit"]["load"] or 0 for w in ahead)
            names = [w["title"] for w in ahead if w["fit"]["load"]]
        except Exception as exc:
            print(f"Warning: planned workouts for the speed tank failed: {exc!r}")
    left = max(0, round(limit - used))
    return {"limit": limit, "used": round(used), "left": left, "planned": round(planned), "planned_names": names,
            "after_planned": left - round(planned), "over_by": max(0, round(used - limit))}


def _pace_unit():
    """'mi' or 'km': how he likes rep paces shown (My coach)."""
    try:
        return store().settings().get("pace_unit") or "mi"
    except Exception:
        return "mi"


def _fit(workouts, model):
    """Each coach workout with the athlete's targets. One not yet answered is eased to fit that week's limits
    (coach.fitted); one already taken keeps the plain targets and says it was eased when it went on the plan."""
    weeks, unit = {}, _pace_unit()
    for w in workouts:
        week = None
        if w["status"] == "sent":
            key = plan.week_start(w["day"])
            if key not in weeks:
                try:
                    weeks[key] = _week_numbers(w["day"])
                except Exception as exc:
                    print(f"Warning: week numbers for coach workout failed: {exc!r}")
                    weeks[key] = None
            week = weeks[key]
        fit = coach.fitted(w["sets"], model, w.get("rounds") or 1, week, unit)
        w["sets"], w["fit"] = fit["sets"], fit
    return workouts


@router.get(BASE + "/my-coach")
def my_coach(request: Request, error: str = "", workout: str = "", day: str = "", coach_id: str = ""):
    c = coaching()
    _coach(c._user)
    model = _my_model()
    workouts = _fit(c.for_me(), model)
    invite = c.open_invite()
    invite_url = f"{str(request.base_url).rstrip('/')}{BASE}/coach-invite/{invite['token']}" if invite else ""
    return render("trainer_my_coach.html", title="My coach", current=BASE + "/my-coach", page_url=BASE + "/my-coach",
                  coaches=c.my_coaches(), workouts=workouts, invite=invite, invite_url=invite_url,
                  has_model=bool(model.get("cs")),
                  intensities=coach.INTENSITIES, error=error, pace_unit=_pace_unit(),
                  entry={"workout": workout, "day": day or clock.today().isoformat(), "coach_id": coach_id})


@router.post(BASE + "/my-coach/pace-unit")
def my_coach_pace_unit(unit: str = Form("mi")):
    """Rep paces per mile (the default) or per km."""
    try:
        store().save_settings(pace_unit=unit)
    except plan.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return back(BASE + "/my-coach")


@router.post(BASE + "/my-coach/enter")
async def enter_coach_workout(request: Request):
    """A workout his coach gave him outside Dieter (a text, a chat), pasted or spoken: Dieter reads it into sets, and
    it lands with his coach workouts with his own target times and speed load, ready to change or put on the plan."""
    form = await request.form()
    text, day, coach_id = str(form.get("workout") or ""), str(form.get("day") or ""), str(form.get("coach_id") or "0")
    c = coaching()
    try:
        consent = onboarding.Onboarding(_state["db"]).get(get_current_user_id())
        if consent and (consent.get("selected_provider") or "").lower() == "strava":
            raise coach.Invalid(source_policy.STRAVA_AI_DISABLED_MESSAGE)
        workout = await run_in_threadpool(coach_reader.read, text)
        new_id = c.enter_for_me(day, workout["title"], workout["sets"], workout["notes"], workout["rounds"],
                                workout["round_rest"], int(coach_id) if coach_id.isdigit() else 0)
    except (coach.Invalid, ai_usage.DailyAILimitReached, ai_usage.ProviderUnavailable) as exc:
        return my_coach(request, error=str(exc), workout=text, day=day, coach_id=coach_id)
    return back(f"{BASE}/my-coach#workout-{new_id}")


@router.post(BASE + "/my-coach/invite")
def my_coach_invite():
    _coach(coaching().invite)
    return back(BASE + "/my-coach#invite")


@router.post(BASE + "/coaching-links/{link_id}/end")
def end_coaching(link_id: int, next: str = Form("")):
    _coach(coaching().end, link_id)
    return back(next, BASE + "/my-coach")


@router.post(BASE + "/my-coach/workouts/{prescription_id}/take")
def take_workout(prescription_id: int):
    c = coaching()
    try:
        week = _week_numbers(c._mine(prescription_id)["day"])
    except Exception:
        week = None     # c.take below says what's wrong (not yours, already answered)
    session = _coach(c.take, prescription_id, _my_model(), week, _pace_unit())
    return back(f"{BASE}?week={plan.week_start(session['day']).isoformat()}#day-{session['day']}")


@router.post(BASE + "/my-coach/workouts/{prescription_id}/change")
async def change_workout(request: Request, prescription_id: int):
    """The athlete's own version of a coach workout before taking it: reps, effort, +/- seconds, remove, rounds."""
    form = await request.form()
    edits = {i: {"reps": form.get(f"reps_{i}"), "intensity": form.get(f"intensity_{i}"),
                 "nudge": form.get(f"nudge_{i}"), "seconds": form.get(f"seconds_{i}"),
                 "remove": form.get(f"remove_{i}")} for i in range(coach.MAX_SETS)}
    _coach(coaching().change, prescription_id, edits, form.get("rounds"))
    return back(f"{BASE}/my-coach#workout-{prescription_id}")


@router.post(BASE + "/my-coach/workouts/{prescription_id}/reset")
def reset_workout(prescription_id: int):
    _coach(coaching().reset_change, prescription_id)
    return back(f"{BASE}/my-coach#workout-{prescription_id}")


@router.post(BASE + "/my-coach/workouts/{prescription_id}/decline")
def decline_workout(prescription_id: int, note: str = Form("")):
    _coach(coaching().decline, prescription_id, note)
    return back(BASE + "/my-coach")


@router.post(BASE + "/my-coach/workouts/{prescription_id}/done")
def workout_done(prescription_id: int, note: str = Form("")):
    _coach(coaching().done, prescription_id, note)
    return back(BASE + "/my-coach")


@router.get(BASE + "/coach-invite/{token}")
def coach_invite_page(request: Request, token: str):
    c = coaching()
    _coach(c._user)
    try:
        info, problem = c.invite_info(token), ""
    except coach.Invalid as exc:
        info, problem = None, str(exc)
    return render("trainer_coach_invite.html", title="Coach invite", current=BASE + "/athletes",
                  page_url=BASE + "/athletes", info=info, problem=problem, token=token)


@router.post(BASE + "/coach-invite/{token}")
def coach_invite_accept(token: str):
    info = _coach(coaching().accept, token)
    return back(f"{BASE}/athletes/{info['athlete_id']}")


def _coach_home():
    """Where the Coach page lives for whoever is signed in: /coach for the passcode coach account."""
    row = _state["db"].get_user_by_id(get_current_user_id())
    return "/coach" if row and row["role"] == coach.PASSCODE_ROLE else BASE + "/athletes"


@router.get(BASE + "/athletes")
def my_athletes(request: Request, athlete: int = 0):
    """The coach's landing page: pick an athlete to open their profile, and send a workout."""
    c = coaching()
    _coach(c._user)
    athletes = c.my_athletes()
    chosen = athlete if any(a["athlete_id"] == athlete for a in athletes) else (
        athletes[0]["athlete_id"] if athletes else 0)
    return render("trainer_athletes.html", title="My athletes", current=BASE + "/athletes", page_url=_coach_home(),
                  athletes=athletes, chosen=chosen, coach_home=_coach_home(),
                  intensities=coach.INTENSITIES, distances=[(m, coach.distance_name(m)) for m in coach.DISTANCES],
                  set_rows=range(3), tomorrow=(clock.today() + timedelta(days=1)).isoformat())


def coach_page(request: Request, sent: int = 0, error: str = "", workout: str = "", day: str = "", filled=None):
    """/coach (api.py serves it there for the passcode coach): pick an athlete and open their Trainer, read-only;
    write a workout and send it to all athletes; what was sent lately."""
    c = coaching()
    return render("trainer_coach.html", title="Coach", current="/coach", page_url="/coach",
                  athletes=c.my_athletes(), recent=c.sent_by_me(), sent=sent, coach_home="/coach", report_url=None,
                  coach_name=c._name(c._user()),
                  rows=[{k: str(v or "") for k, v in r.items()} for r in _builder_rows(filled or {})],
                  filled={k: str((filled or {}).get(k) or "") for k in ("title", "notes", "rounds", "round_rest")},
                  intensities=coach.INTENSITIES, distances=[(m, coach.distance_name(m)) for m in coach.DISTANCES],
                  error=error, workout=workout, tomorrow=day or (clock.today() + timedelta(days=1)).isoformat())


def coach_sign_in_page(error="", signed_in_as=""):
    """The passcode box at /coach (api.py serves it to anyone not signed in as the coach)."""
    return render("trainer_coach_signin.html", title="Coach", error=error, signed_in_as=signed_in_as,
                  page_url="/coach", report_url=None)


def _builder_rows(form):
    """The builder's set rows from the coach page form (empty rows are skipped by clean_sets)."""
    return [{"reps": form.get(f"reps_{i}"), "metres": form.get(f"metres_{i}"), "intensity": form.get(f"intensity_{i}"),
             "rest": form.get(f"rest_{i}"), "rest_after": form.get(f"rest_after_{i}")} for i in range(coach.MAX_SETS)]


@router.post("/coach/read")
async def coach_read(request: Request):
    """Talk (or typed words) -> the workout as builder rows: sets, rounds, rest between rounds, title and notes.
    The coach then adjusts the rows and sends; nothing is sent from here."""
    form = await request.form()
    try:
        workout = await run_in_threadpool(coach_reader.read, str(form.get("workout") or ""))
    except coach.Invalid as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"title": workout["title"], "notes": workout["notes"], "sets": workout["sets"],
            "rounds": workout["rounds"], "round_rest": workout["round_rest"],
            "summary": coach.describe_workout(workout["sets"], workout["rounds"], workout["round_rest"])}


@router.post("/coach/send")
async def coach_send(request: Request):
    """The builder's sets (and rounds) go to every athlete, whose own pages work out the paces. If the builder is
    empty but words were typed (no JavaScript), Dieter reads the words."""
    form = await request.form()
    text, day = str(form.get("workout") or ""), str(form.get("day") or "")
    rows = _builder_rows(form)
    try:
        if any(str(r["reps"] or "").strip() or str(r["metres"] or "").strip() for r in rows):
            workout = {"title": form.get("title"), "notes": form.get("notes"), "sets": rows,
                       "rounds": form.get("rounds") or 1, "round_rest": form.get("round_rest")}
        elif text.strip():
            workout = await run_in_threadpool(coach_reader.read, text)
        else:
            raise coach.Invalid("Add at least one set, like 3 × 1200 m at threshold.")
        count = coaching().send_to_all(day, workout["title"], workout["sets"], workout["notes"],
                                       workout["rounds"], workout["round_rest"])
    except (coach.Invalid, PermissionError) as exc:
        return coach_page(request, error=str(exc), workout=text, day=day, filled=form)
    return back(f"/coach?sent={count}#sent")


@router.get(BASE + "/athletes/open")
def open_athlete(athlete: int = 0):
    return back(f"{BASE}/athletes/{athlete}" if athlete else _coach_home())


@router.post(BASE + "/athletes/send")
async def send_workout(request: Request):
    form = await request.form()
    raw = str(form.get("athlete_id") or "")
    if not raw.isdigit():
        raise HTTPException(status_code=400, detail="Pick an athlete.")
    return await _prescribe(form, int(raw))


@router.get(BASE + "/athletes/{athlete_id}")
def athlete_page(request: Request, athlete_id: int, sent: str = ""):
    c = coaching()
    link, workouts = _coach(c.sent_to, athlete_id)
    return render("trainer_athlete.html", title=link["name"], current=BASE + "/athletes",
                  page_url=f"{BASE}/athletes/{athlete_id}", athlete=link, workouts=workouts, sent=bool(sent),
                   paces=[], show_paces=False, coach_home=_coach_home(),
                   plan_reviews=multiweek.review_cards(_state["db"], athlete_id, get_current_user_id()))


@router.post(BASE + "/athletes/{athlete_id}/prescribe")
async def prescribe(request: Request, athlete_id: int):
    return await _prescribe(await request.form(), athlete_id)


async def _prescribe(form, athlete_id):
    sets = [{"reps": form.get(f"reps_{i}"), "metres": form.get(f"metres_{i}"),
             "intensity": form.get(f"intensity_{i}"), "rest": form.get(f"rest_{i}")} for i in range(coach.MAX_SETS)]
    _coach(coaching().prescribe, athlete_id, form.get("day"), form.get("title"), sets, form.get("notes"))
    return back(f"{BASE}/athletes/{athlete_id}?sent=1")


@router.post(BASE + "/athletes/{athlete_id}/workouts/{prescription_id}/withdraw")
def withdraw_workout(athlete_id: int, prescription_id: int):
    _coach(coaching().coaches_athlete, athlete_id)
    _coach(coaching().withdraw, prescription_id)
    home = _coach_home()
    return back(home + "#sent" if home == "/coach" else f"{BASE}/athletes/{athlete_id}")


# ---------------------------------------------------------------- Sunday check-in


@router.get(BASE + "/checkin")
def checkin_page(request: Request, saved: int = 0):
    today = clock.today()
    coming = plan.next_week_start(today) if today.weekday() >= 4 else plan.week_start(today)  # Fri-Sun: plan next week
    last = coming - timedelta(days=7)
    s = store()
    last_view, coming_view = s.week_view(last), s.week_view(coming)
    totals = last_view["totals"]
    adaptation = multiweek.weekly_adaptation(
        completed_miles=totals["miles_run"], planned_miles=totals["miles_target"],
        current_target=coming_view["week"]["miles_target"], review=last_view["week"]["review"],
        key_completed=bool(totals["workout"][1] and totals["workout"][0] >= totals["workout"][1]))
    return render("trainer_checkin.html", title="Sunday check-in", current=BASE + "/checkin",
                  page_url=BASE + "/checkin", last=last_view, coming=coming_view,
                  adaptation=adaptation, saved=saved)


@router.post(BASE + "/checkin")
def save_checkin(last_week: str = Form(...), coming_week: str = Form(...), review: str = Form(""),
                 miles_target: str = Form(""), goal1: str = Form(""), goal2: str = Form(""), goal3: str = Form(""),
                 draft: str = Form("")):
    s = store()
    _guard(s.save_week, _start(last_week), review=review)
    _guard(s.save_week, _start(coming_week), miles_target=miles_target, goals=[goal1, goal2, goal3], checked_in=True)
    if draft:
        _guard(s.fill_week, _start(coming_week), replace=draft == "replace")
    return back(f"{BASE}/checkin?saved=1")


# ---------------------------------------------------------------- his usual week, and the calendar link


@router.get(BASE + "/usual")
def usual_page(request: Request, renewed: int = 0):
    token = store().calendar_token()
    host = request.headers.get("host") or "askdieter.ai"
    return render("trainer_usual.html", title="Usual week", current=BASE + "/usual", page_url=BASE + "/usual",
                  settings=store().settings(), days=plan.DAYS, day_names=plan.DAY_NAMES,
                  feed_url=f"https://{host}/trainer-calendar/{token}.ics",
                  webcal_url=f"webcal://{host}/trainer-calendar/{token}.ics", renewed=renewed)


@router.post(BASE + "/usual")
def save_usual(miles: str = Form(...), workout_day: str = Form(...), workout_time: str = Form(""),
               long_day: str = Form(...), rest_day: str = Form(""), weights: str = Form("2"),
               pilates: str = Form("2"), strides: str = Form("2"), strides_text: str = Form(""),
               water_goal: str = Form("8"), run_time: str = Form(""), gym_time: str = Form(""),
               race_mile: str = Form(""), race_3k: str = Form(""), race_5k: str = Form(""), race_10k: str = Form(""),
               speed_advantage: str = Form("")):
    _guard(store().save_settings, miles=miles, workout_day=workout_day, workout_time=workout_time, long_day=long_day,
           rest_day=rest_day, weights=weights, pilates=pilates, strides=strides, strides_text=strides_text or None,
           water_goal=water_goal, run_time=run_time, gym_time=gym_time, race_mile=race_mile, race_3k=race_3k,
           race_5k=race_5k, race_10k=race_10k, speed_advantage=speed_advantage)
    return back(BASE + "/usual")


@router.post(BASE + "/calendar/renew")
def renew_calendar():
    store().calendar_token(renew=True)
    return back(BASE + "/usual?renewed=1")


@router.get("/trainer-calendar/{token}.ics")
def calendar_feed(request: Request, token: str):
    """Public on purpose (calendar apps can't sign in): the long random token is the key. He can renew it."""
    user = store().user_for_token(token)
    if not user:
        raise HTTPException(status_code=404, detail="Not found")
    reset = set_current_user_id(user)
    try:
        s = store()
        today = clock.today()
        first, last = plan.week_start(today) - timedelta(days=14), plan.week_start(today) + timedelta(days=27)
        sessions = s.sessions_between(first, last)
        weeks = [(plan.week_start(today) + timedelta(days=7 * n)).isoformat() for n in range(0, 3)]
        body = plan.calendar(sessions, weeks=weeks, host=request.headers.get("host") or "askdieter.ai")
    finally:
        reset_current_user_id(reset)
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="dieter-trainer.ics"'})


# ---------------------------------------------------------------- Strava, live (apps/trainer/strava.py)


@router.get("/strava/webhook")
def strava_webhook_check(request: Request):
    """Strava checks the callback when the subscription is made: echo hub.challenge if the token is ours."""
    q = request.query_params
    answer = sync().challenge(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    if not answer:
        raise HTTPException(status_code=403, detail="Not ours.")
    return JSONResponse(answer)


@router.post("/strava/webhook")
async def strava_webhook(request: Request):
    """A new, changed or deleted Strava activity. Written down now (Strava wants an answer in 2 s), handled after."""
    try:
        event = await request.json()
    except ValueError:
        event = None
    s = sync()
    if s.receive(event):
        # Usually handled right here (one Strava call); anything left waits for the next page view (catch_up).
        try:
            await run_in_threadpool(s.process, 1)
        except Exception as exc:
            print(f"Warning: Strava event not handled yet: {exc!r}")
        try:   # the watch usually syncs to COROS about when it reaches Strava: look for it now
            owner = s._user_for_athlete((event or {}).get("owner_id"))
            if owner:
                # A Strava create/update is a fresh signal from the watch. The first event can arrive just before
                # COROS publishes its listing; let a second event retry immediately instead of losing it to the
                # ordinary ten-minute page-view throttle (Studio #253).
                await run_in_threadpool(coros_client().sync, owner, force=True)
        except Exception as exc:
            print(f"Warning: COROS look after Strava event failed: {exc!r}")
    return {"ok": True}


def _is_admin(request):
    user = getattr(request.state, "current_user", None) or {}
    return (user.get("role") if isinstance(user, dict) else None) == "admin"


@router.post(BASE + "/sync/live")
def turn_on_live_sync(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=403, detail="Only Dieter's admin can turn on live sync.")
    host = request.headers.get("host") or "askdieter.ai"
    try:
        sync().subscribe(f"https://{host}/strava/webhook")
    except strava.StravaError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " "))
    return back(BASE + "/log?live=1")


@router.post(BASE + "/sync/history")
def import_history():
    """One chunk of his Strava history per tap (a few hundred activities), done while he waits.

    Cloud Run only gives a request CPU until it has answered, so work left for after the answer can stall; each tap
    does a bounded chunk and the page says how far it got.
    """
    user = get_current_user_id()
    s = sync()
    try:
        stored = s.import_history(user, pages=3)
        s.fill_details(user, limit=5)
    except strava.StravaError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " "))
    return back(BASE + f"/log?history={stored}")


@router.post(BASE + "/sync/step")
def sync_step():
    """One small step of getting someone's Strava history in, called over and over by the Overview while it's open
    (so a page never waits on the whole thing): first the list of activities, then each run's details. Answers
    {stage, done, left, wait}: wait > 0 means Strava's request limit was hit; try again after that many seconds."""
    user = get_current_user_id()
    s = sync()
    try:
        if not s.history_state(user)[0]:
            stored = s.import_history(user, pages=1)
            return JSONResponse({"stage": "history", "done": stored, "left": None, "wait": 0,
                                 "imported": s.history_state(user)[1]})
        read = speed.fill(s, user, limit=10)
        return JSONResponse({"stage": "runs", "done": int(read), "left": speed.waiting_count(_state["db"], user),
                             "wait": 90 if read.limited else 0})
    except strava.StravaError as exc:
        return JSONResponse({"stage": "error", "done": 0, "left": None, "wait": 90 if "429" in str(exc) else 0,
                             "problem": str(exc)[:200]})


@router.post(BASE + "/sync/now")
def sync_now():
    user = get_current_user_id()
    s = sync()
    try:
        s.process(10)
        s.fill_details(user, limit=10)
        speed.fill(s, user, limit=40)
    except strava.StravaError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " "))
    return back(BASE + "/log")


# ---------------------------------------------------------------- his training log


@router.get(BASE + "/zepp/import")
def zepp_import_page():
    return render("trainer_zepp_import.html", title="Import Zepp history", current=BASE + "/log",
                  page_url=BASE + "/zepp/import", result=None, error="")


@router.get(BASE + "/history/coverage")
def history_coverage(month: str = ""):
    user = get_current_user_id()
    selected = month if len(month) == 7 and month[4] == "-" else ""
    coverage = history().coverage(user, selected or None)
    return render("trainer_history_coverage.html", title="History coverage", current=BASE + "/log",
                  page_url=BASE + "/history/coverage", coverage=coverage,
                  coros_status=coros_client().status(user), zepp_status=history().latest_import(user))


@router.post(BASE + "/zepp/import")
async def zepp_import_upload(request: Request):
    form = await request.form()
    files = []
    total = 0
    try:
        for upload in form.getlist("files"):
            if not hasattr(upload, "read"):
                continue
            data = await upload.read(zepp.MAX_UPLOAD_BYTES + 1)
            total += len(data)
            if total > zepp.MAX_UPLOAD_BYTES:
                raise zepp.ZeppImportError("Choose files with a combined size no larger than 25 MB.")
            files.append((upload.filename or "", data))
        result = await run_in_threadpool(zepp_importer().import_files, get_current_user_id(), files)
        return render("trainer_zepp_import.html", title="Import Zepp history", current=BASE + "/log",
                      page_url=BASE + "/zepp/import", result=result, error="")
    except zepp.ZeppImportError as exc:
        return render("trainer_zepp_import.html", title="Import Zepp history", current=BASE + "/log",
                      page_url=BASE + "/zepp/import", result=None, error=str(exc))


@router.get(BASE + "/log")
def log_page(request: Request, kind: str = "", year: str = "", live: int = 0, history: int = -1, problem: str = ""):
    catch_up()
    user = get_current_user_id()
    totals = strava.summary(_state["db"], user)
    profile = _state["db"].get_trainer_profile(user)
    connected = bool(profile and dict(profile).get("strava_refresh_token"))
    return render("trainer_log.html", title="Training log", current=BASE + "/log", page_url=BASE + "/log",
                  totals=totals, status=sync().status(get_current_user_id()), connected=connected,
                  is_admin=_is_admin(request), live=live, history=history, problem=problem,
                  today=clock.today().isoformat(), coros_status=coros_client().status(user),
                  run_sessions=[dict(one, race=race_result.text(_race(one["runs"])))
                                for one in sessions.recent(_state["db"], user)])


# ---------------------------------------------------------------- connecting Strava (apps/trainer/strava.py)


def _strava_state_secret():
    return os.getenv("SECRET_KEY") or os.getenv("DIETER_REGISTRATION_CODE", "") or "dieter-local-secret"


@router.get(BASE + "/strava/connect")
def trainer_strava_connect(request: Request):
    """Send the athlete to Strava's sign-in."""
    if not onboarding.Onboarding(_state["db"]).consented(get_current_user_id(), "strava"):
        return back(BASE + "/welcome?error=Accept+the+pilot+consent+and+choose+Strava+first.")
    client = sync()
    if not client.configured():
        raise HTTPException(status_code=400, detail="Strava is not configured. Set STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET.")
    redirect_uri = os.getenv("STRAVA_REDIRECT_URI", "") or str(request.url_for("trainer_strava_callback"))
    nonce = onboarding.Onboarding(_state["db"]).begin_oauth(get_current_user_id(), "strava")
    state = strava.oauth_state(get_current_user_id(), _strava_state_secret(), nonce)
    return RedirectResponse(url=client.authorize_url(redirect_uri, state), status_code=303)


@router.get(BASE + "/strava/callback")
def trainer_strava_callback(code: str = "", scope: str = "", state: str = "", error: str = ""):
    """Strava's sign-in comes back here with a code to swap for tokens."""
    if error:
        raise HTTPException(status_code=400, detail=f"Strava authorization failed: {error}")
    if not code:
        raise HTTPException(status_code=400, detail="Missing Strava authorization code.")
    nonce = state.split(":", 3)[2] if state.count(":") >= 3 else ""
    records = onboarding.Onboarding(_state["db"])
    if not strava.check_oauth_state(state, get_current_user_id(), _strava_state_secret(), nonce) \
            or not records.consume_oauth(get_current_user_id(), "strava", nonce):
        raise HTTPException(status_code=400, detail="Strava authorization state did not match.")
    try:
        payload = sync().connect(code, scope)
        records.connected(get_current_user_id(), "strava", (payload.get("athlete") or {}).get("id"))
    except ValueError as exc:
        sync().disconnect(get_current_user_id())
        raise HTTPException(status_code=502, detail=f"Strava request failed: {exc}")
    except strava.StravaError as exc:
        raise HTTPException(status_code=502, detail=f"Strava request failed: {exc}")
    return RedirectResponse(url=BASE + "/log?strava_connected=1", status_code=303)


@router.post(BASE + "/strava/disconnect")
def trainer_strava_disconnect():
    """Disconnect the signed-in athlete's Strava."""
    user = get_current_user_id()
    sync().disconnect(user)
    onboarding.Onboarding(_state["db"]).revoked(user, "strava")
    return RedirectResponse(url=BASE + "/log", status_code=303)


# ---------------------------------------------------------------- COROS (apps/trainer/coros.py)


@router.get(BASE + "/coros/connect")
def coros_connect(request: Request):
    if not onboarding.Onboarding(_state["db"]).consented(get_current_user_id(), "coros"):
        return back(BASE + "/welcome?error=Accept+the+pilot+consent+and+choose+COROS+first.")
    try:
        return RedirectResponse(coros_client().start(get_current_user_id(), _here(request, BASE + "/coros/callback")),
                                status_code=303)
    except coros.CorosError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " ") + "#coros")


@router.get(BASE + "/coros/callback")
def coros_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    if error:
        return back(BASE + "/log?problem=" + f"COROS: {error_description or error}"[:200].replace("&", " ") + "#coros")
    client = coros_client()
    try:
        tokens = client.finish(get_current_user_id(), state, code)
        account_id = client.account_id(tokens)
        onboarding.Onboarding(_state["db"]).connected(get_current_user_id(), "coros", account_id)
    except ValueError as exc:
        client.disconnect(get_current_user_id())
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " ") + "#coros")
    except coros.CorosError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " ") + "#coros")
    client.sync(get_current_user_id(), force=True)
    return back(BASE + "/log#coros")


@router.post(BASE + "/coros/sync")
def coros_sync_now(next: str = Form("")):
    user = get_current_user_id()
    coros_client().sync(user, force=True)
    try:
        s = sync()
        s.process(10)
        s.release_held(user)
    except Exception:
        pass
    try:
        score_sprint_load(user)
    except Exception:
        pass
    return back(BASE if next == BASE else BASE + "/log#coros")


@router.post(BASE + "/coros/test")
def coros_test():
    """Read his newest COROS run (not added to the log) and compare it with the same run from Strava."""
    try:
        coros_client().test_latest(get_current_user_id())
    except coros.CorosError as exc:
        return back(BASE + "/log?problem=" + str(exc)[:200].replace("&", " ") + "#coros")
    return back(BASE + "/log#coros-test")


@router.post(BASE + "/coros/disconnect")
def coros_disconnect():
    user = get_current_user_id()
    coros_client().disconnect(user)
    onboarding.Onboarding(_state["db"]).revoked(user, "coros")
    return back(BASE + "/log#coros")


@router.post(BASE + "/log/add")
def log_add(day: str = Form(...), activity_type: str = Form(...), title: str = Form(""), minutes: str = Form(""),
            miles: str = Form(""), notes: str = Form("")):
    try:
        strava.add_manual(_state["db"], get_current_user_id(), day, activity_type, title, minutes or None,
                          miles or None, notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return back(BASE + "/log")


@router.get(BASE + "/log.csv")
def log_csv(kind: str = "", year: str = ""):
    rows = strava.log(_state["db"], get_current_user_id(), kind=kind, year=year or None, include_deleted=True,
                      limit=100000)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=strava.CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="dieter-training-log.csv"'})


@router.get(BASE + "/log.json")
def log_json(kind: str = "", year: str = ""):
    rows = strava.log(_state["db"], get_current_user_id(), kind=kind, year=year or None, include_deleted=True,
                      limit=100000)
    return Response(json.dumps(rows, indent=1), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="dieter-training-log.json"'})


# ---------------------------------------------------------------- Report a problem


@router.post(REPORT_URL)
def feedback(request: Request, text: str = Form(...), page: str = Form(BASE)):
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Describe the problem.")
    user = getattr(request.state, "current_user", None) or {}
    _state["db"].add_app_feedback_report(title=f"[Trainer] {text.splitlines()[0][:80]}", area="Trainer",
                                         page_url=page[:300], page_title="Trainer",
                                         reporter_name=user.get("name", "") or "",
                                         reporter_email=user.get("email", "") or "", raw_feedback=text[:4000])
    return back(page)
