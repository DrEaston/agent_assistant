
import re
from contextlib import contextmanager

from fastapi import APIRouter, Form, HTTPException, Request
from core.invitations import Invitations, PARTNER
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from database import get_current_user_id
from core.notify.store import clean_url, optional_learning
from . import classes as academy_classes, grader, presentation, shared
from .manifest import APP as ACADEMY_APP
from .store import AcademyStore

router = APIRouter(); store = None; templates = None

def configure(database, jinja):
    global store, templates
    store, templates = AcademyStore(database), jinja

def render(name, **context):
    context.setdefault("app", ACADEMY_APP)
    return HTMLResponse(templates.get_template(name).render(**context))

def _campaign_or_404(campaign_id):
    campaign = store.campaign(get_current_user_id(), campaign_id)
    if not campaign: raise HTTPException(404)
    return campaign

def _redirect(request, path):
    query = request.url.query
    return RedirectResponse(path + (f"?{query}" if query else ""), 307)

# ---- clean links ----

@router.get("/academy", response_class=HTMLResponse)
def academy_home(request: Request):
    uid = get_current_user_id()
    rows = store._conn().execute("SELECT id FROM academy_campaigns WHERE user_id=? AND status != 'archived' ORDER BY id", (uid,)).fetchall()
    data = presentation.catalog([store.campaign(uid, r["id"]) for r in rows])
    lessons = []
    for row in store.db.get_scheduler_items(status="open", limit=100):
        task = dict(row)
        if task["user_id"] == uid and optional_learning(task):
            lessons.append({"title": task["title"], "url": clean_url(task.get("url")) or "/apps/assistant"})
    classes = academy_classes.list_classes()
    checks = store.assignment_checks(uid)
    for course in classes:
        academy_classes.add_progress(course, checks)
    return render("academy_home.html", request=request, classes=classes, lessons=lessons,
                  can_share=Invitations(store.db).is_owner(uid), **data)

@router.get("/academy/classes/{class_slug}", response_class=HTMLResponse)
def academy_class(request: Request, class_slug: str):
    course = academy_classes.get_class(class_slug)
    if not course: raise HTTPException(404)
    academy_classes.add_progress(course, store.assignment_checks(get_current_user_id()))
    return render("academy_class.html", request=request, course=course)

@router.get("/academy/classes/{class_slug}/assignment/{assignment_slug}", response_class=HTMLResponse)
def academy_assignment(request: Request, class_slug: str, assignment_slug: str, hint: int = 0):
    course, assignment, previous, following = academy_classes.get_assignment(class_slug, assignment_slug)
    if not course or not assignment: raise HTTPException(404)
    hints = assignment.get("hints") or []
    hint = max(0, min(hint, len(hints)))
    uid = get_current_user_id()
    academy_classes.add_progress(course, store.assignment_checks(uid))
    lesson_reports = store.lesson_feedback_for(uid, class_slug=course["slug"], assignment_slug=assignment["slug"])
    return render("academy_assignment.html", request=request, course=course, assignment=assignment,
                  previous=previous, following=following, hint=hint, lesson_reports=lesson_reports)

@router.post("/academy/classes/{class_slug}/assignment/{assignment_slug}/checkpoint")
def academy_checkpoint(request: Request, class_slug: str, assignment_slug: str, key: str = Form(...),
                       done: str = Form(""), hint: int = 0):
    uid = get_current_user_id()
    if not uid:
        raise HTTPException(401)
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403)
    course, assignment, _, _ = academy_classes.get_assignment(class_slug, assignment_slug)
    if not assignment:
        raise HTTPException(404)
    # The shared check_row form sends "1" to check and an empty string to uncheck.
    if key not in assignment["rubric"] or done not in ("", "1"):
        raise HTTPException(400)
    store.set_assignment_check(uid, course["slug"], assignment["slug"], key, done == "1")
    path = f"/academy/classes/{course['slug']}/assignment/{assignment['slug']}"
    if hint > 0:
        path += f"?hint={hint}"
    return RedirectResponse(path + "#assignment-checks", 303)


SHARED = "/academy/shared"


def partner_path(method, path):
    if method == "GET":
        return bool(re.fullmatch(r"/academy/shared(?:/[0-9]+)?", path))
    return method == "POST" and bool(re.fullmatch(
        r"/academy/shared(?:/[0-9]+/(?:grant|save|review|publish|attempt|grade))?", path))


@contextmanager
def _classes(request):
    write = request.method == "POST"
    origin = request.headers.get("origin")
    if write and ((origin and origin.rstrip("/") != str(request.base_url).rstrip("/"))
                  or request.headers.get("sec-fetch-site") == "cross-site"):
        raise HTTPException(403)
    try:
        with shared.transaction(store.db, write) as classes:
            yield classes
    except PermissionError:
        raise HTTPException(404, "Class unavailable.") from None
    except shared.Changed:
        raise HTTPException(409, "This class changed. Reload it and try again.") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _shared_page(request, **context):
    page = render("academy_shared.html", request=request, home=SHARED, rights=shared.RIGHTS, fields=shared.FIELDS,
                  partner=request.state.current_user["role"] == PARTNER, uid=get_current_user_id(), **context)
    page.headers["Cache-Control"] = "private, no-store"
    return page


@router.get(SHARED)
def shared_catalog(request: Request):
    with _classes(request) as classes:
        return _shared_page(request, catalog=classes.catalog())


@router.post(SHARED)
def shared_create(request: Request, title: str = Form(...)):
    with _classes(request) as classes:
        cid = classes.create(title)
    return RedirectResponse(f"{SHARED}/{cid}", 303)


@router.get(SHARED + "/{cid}")
def shared_class(request: Request, cid: int):
    with _classes(request) as classes:
        return _shared_page(request, **classes.workspace(cid))


@router.post(SHARED + "/{cid}/grant")
def shared_grant(request: Request, cid: int, email: str = Form(...), previous: int = Form(0),
                 rights: list[str] = Form([]), revoke: bool = Form(False)):
    with _classes(request) as classes:
        classes.grant(cid, email, [] if revoke else rights, previous)
    return RedirectResponse(f"{SHARED}/{cid}", 303)


@router.post(SHARED + "/{cid}/save")
def shared_save(request: Request, cid: int, base: int = Form(...), unit: str = Form(""),
                lesson: str = Form(""), assignment: str = Form(""), rubric: str = Form(""),
                model_answer: str = Form(""), remove: bool = Form(False)):
    fields = dict(lesson=lesson, assignment=assignment, rubric=rubric, model_answer=model_answer)
    with _classes(request) as classes:
        conflict = classes.save(cid, base, unit, fields, remove)
        if conflict:
            page = _shared_page(request, conflict=conflict, **classes.workspace(cid))
            page.status_code = 409
            return page
    return RedirectResponse(f"{SHARED}/{cid}", 303)


@router.post(SHARED + "/{cid}/review")
def shared_review(request: Request, cid: int, revision: int = Form(...),
                  decision: str = Form(...), reason: str = Form(...)):
    with _classes(request) as classes:
        classes.review(cid, revision, decision, reason)
    return RedirectResponse(f"{SHARED}/{cid}", 303)


@router.post(SHARED + "/{cid}/publish")
def shared_publish(request: Request, cid: int, revision: int = Form(...)):
    with _classes(request) as classes:
        classes.publish(cid, revision)
    return RedirectResponse(f"{SHARED}/{cid}", 303)


@router.post(SHARED + "/{cid}/attempt")
def shared_attempt(request: Request, cid: int, unit: str = Form(...), revision: int = Form(...),
                   answer: str = Form(...)):
    with _classes(request) as classes:
        classes.submit(cid, revision, unit, answer)
    return RedirectResponse(f"{SHARED}/{cid}#attempts", 303)


@router.post(SHARED + "/{cid}/grade")
def shared_grade(request: Request, cid: int, attempt: int = Form(...)):
    with _classes(request) as classes:
        item, answer = classes.pending(cid, attempt)
    # The companion may take time. Never hold a write lock during its turn.
    result = grader.grade_shared(get_current_user_id(), item, answer)
    if result:
        with _classes(request) as classes:
            classes.record_grade(cid, attempt, result)
    return RedirectResponse(f"{SHARED}/{cid}#attempts", 303)


@router.get("/academy/{campaign_id}", response_class=HTMLResponse)
def academy_campaign(request: Request, campaign_id: int):
    campaign = _campaign_or_404(campaign_id)
    return render("academy_campaign.html", request=request, campaign=campaign, mission=presentation.mission(campaign))

@router.post("/academy/{campaign_id}/depth")
@router.post("/apps/academy/{campaign_id}/depth")
def academy_depth(campaign_id: int, depth: str = Form(...)):
    if depth not in {"survey", "working", "deep"}: raise HTTPException(400)
    _campaign_or_404(campaign_id)
    store._conn().execute("UPDATE academy_campaigns SET depth=? WHERE id=? AND user_id=?", (depth, campaign_id, get_current_user_id())); store.db._commit()
    return RedirectResponse(f"/academy/{campaign_id}", 303)

def _can_revise(skill, evidence):
    return (evidence and evidence["assessor"] and evidence["new_level"] is not None
            and evidence["new_level"] < skill["target_mastery"] and skill["available"]
            and skill["quest"] and evidence["quest_id"] in (None, skill["quest"]["id"]))


@router.get("/academy/{campaign_id}/chapter/{skill_id}", response_class=HTMLResponse)
def academy_chapter(request: Request, campaign_id: int, skill_id: int, hint: int = 0, simulation: int = 0):
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
    if not skill: raise HTTPException(404)
    if not skill["available"] or not skill["quest"]: raise HTTPException(403)
    chapters = presentation.ordered_chapters(campaign)
    current = next(c for c in chapters if c["id"] == skill_id)
    index = chapters.index(current)
    lesson = presentation.lesson_view(skill)
    hint = max(0, min(hint, len(lesson["hints"])))
    uid = get_current_user_id()
    lesson_reports = store.lesson_feedback_for(uid, campaign_id=campaign_id, skill_id=skill_id)
    attempts = store.attempts(uid, campaign_id, skill_id)
    evidence = store.evidence_for(uid, campaign_id, attempts[0]["id"]) if attempts else None
    return render("academy_quest.html", request=request, campaign=campaign, campaign_id=campaign_id,
                  skill=skill, lesson=lesson, chapter=current, evidence=evidence, attempts=attempts,
                  can_revise=_can_revise(skill, evidence),
                  previous=chapters[index - 1] if index else None,
                  following=chapters[index + 1]["skill"] if index + 1 < len(chapters) else None,
                  total=len(chapters), hint=hint, simulation=bool(simulation), lesson_reports=lesson_reports)

@router.post("/academy/{campaign_id}/chapter/{skill_id}/evidence")
@router.post("/apps/academy/{campaign_id}/quest/{skill_id}/evidence")
def academy_evidence(request: Request, campaign_id: int, skill_id: int, answer: str = Form(...),
                     evidence_type: str = Form("challenge"), hints: int = Form(0), after: int | None = Form(None)):
    if not answer.strip(): raise HTTPException(400)
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
    if not skill: raise HTTPException(404)
    uid = get_current_user_id()
    unchanged = False
    if after:
        previous = store.evidence_for(uid, campaign_id, after)
        if not previous or previous["skill_id"] != skill_id:
            raise HTTPException(404)
        unchanged = previous["answer"].strip() == answer.strip()
    evidence_id = 0 if unchanged else store.record_learner_evidence(
        uid, campaign_id, skill_id, evidence_type, answer, hints, after=after)
    replay = evidence_id == 0
    if replay:
        attempts = store.attempts(uid, campaign_id, skill_id)
        if not attempts:
            raise HTTPException(409)
        evidence_id = attempts[0]["id"]
        if store.evidence_for(uid, campaign_id, evidence_id)["answer"] != answer.strip():
            raise HTTPException(409, "A newer answer exists. Keep your edits and check the latest attempt.")
    if not evidence_id: raise HTTPException(403)
    review = f"/academy/{campaign_id}/review/{evidence_id}"
    # The enhanced form can show a durable save before the slow subscription
    # turn. Plain forms still grade immediately and use POST/redirect/GET.
    if request.headers.get("X-Academy-Submit") == "save":
        return {"review": review, "grade": not replay}
    if not replay:
        grader.grade(store, uid, campaign_id, evidence_id)
    return RedirectResponse(review, 303)

def _discussion_source(request, campaign_id, evidence_id):
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403)
    uid = get_current_user_id()
    evidence = store.evidence_for(uid, campaign_id, evidence_id)
    if not evidence:
        raise HTTPException(404)
    campaign = _campaign_or_404(campaign_id)
    skill = next(s for s in campaign["skills"] if s["id"] == evidence["skill_id"])
    if not _can_revise(skill, evidence) or skill["last_evidence"] != evidence_id:
        raise HTTPException(409)
    return uid, skill, evidence


@router.post("/academy/{campaign_id}/review/{evidence_id}/discuss")
def academy_discuss(request: Request, campaign_id: int, evidence_id: int,
                    discussion: list[dict[str, str]]):
    uid, skill, evidence = _discussion_source(request, campaign_id, evidence_id)
    if len(discussion) > 12 or any(set(turn) != {"question", "reply"} or
            not 0 < len(turn["question"]) <= 500 or not 0 < len(turn["reply"].strip()) <= 3000
            for turn in discussion):
        raise HTTPException(400)
    question = grader.follow_up(uid, campaign_id, skill, evidence, discussion)
    if question is None:
        raise HTTPException(503)
    return JSONResponse({"question": question}, headers={"Cache-Control": "no-store"})


@router.post("/academy/{campaign_id}/review/{evidence_id}/assess")
def academy_assess_discussion(request: Request, campaign_id: int, evidence_id: int, answer: str = Form(...)):
    uid, skill, evidence = _discussion_source(request, campaign_id, evidence_id)
    replies = store.load_json(answer, [])
    if (not isinstance(replies, list) or not 1 <= len(replies) <= 12 or
            not all(isinstance(r, str) and 0 < len(r.strip()) <= 3000 for r in replies)):
        raise HTTPException(400)
    new_id = store.submit_discussion(uid, evidence, skill["quest"]["id"], [r.strip() for r in replies])
    if not new_id:
        raise HTTPException(409)
    review = f"/academy/{campaign_id}/review/{new_id}"
    if request.headers.get("X-Academy-Submit") == "save":
        return {"review": review, "grade": True}
    grader.grade(store, uid, campaign_id, new_id)
    return RedirectResponse(review, 303)


@router.post("/academy/{campaign_id}/review/{evidence_id}/grade")
def academy_grade(request: Request, campaign_id: int, evidence_id: int):
    uid = get_current_user_id()
    evidence = store.evidence_for(uid, campaign_id, evidence_id)
    if not evidence:
        raise HTTPException(404)
    if not evidence["assessor"]:
        grader.grade(store, uid, campaign_id, evidence_id)
    if request.headers.get("X-Academy-Submit") == "grade":
        return {"review": f"/academy/{campaign_id}/review/{evidence_id}"}
    return RedirectResponse(f"/academy/{campaign_id}/review/{evidence_id}", 303)


@router.get("/academy/{campaign_id}/review/{evidence_id}", response_class=HTMLResponse)
def academy_review(request: Request, campaign_id: int, evidence_id: int):
    uid = get_current_user_id()
    evidence = store.evidence_for(uid, campaign_id, evidence_id)
    if not evidence: raise HTTPException(404)
    if request.headers.get("X-Academy-Submit") == "status":
        return JSONResponse({"graded": bool(evidence["assessor"])}, headers={"Cache-Control": "no-store"})
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == evidence["skill_id"]), None)
    chapters = presentation.ordered_chapters(campaign)
    index = next(i for i, chapter in enumerate(chapters) if chapter["id"] == skill["id"])
    following = chapters[index + 1]["skill"] if index + 1 < len(chapters) else None
    reference = ""
    if evidence["assessor"]:
        quest = store.attempt_quest(skill, evidence)
        reference = grader.material(campaign_id, quest).get("rubric", {}).get("model_answer", "")
    reports = store.lesson_feedback_for(uid, campaign_id=campaign_id, skill_id=skill["id"], evidence_id=evidence_id)
    return render("academy_review.html", request=request, campaign_id=campaign_id, campaign=campaign, lesson_reports=reports,
                  skill=skill, evidence=evidence, reference=reference, following=following,
                  can_revise=_can_revise(skill, evidence),
                  attempts=store.attempts(uid, campaign_id, skill["id"]))

# ---- old links keep working (bookmarks, notifications) ----

@router.get("/apps/academy")
def legacy_home(request: Request): return _redirect(request, "/academy")

@router.get("/apps/academy/{campaign_id}")
def legacy_campaign(request: Request, campaign_id: int): return _redirect(request, f"/academy/{campaign_id}")

@router.get("/apps/academy/{campaign_id}/quest/{skill_id}")
def legacy_quest(request: Request, campaign_id: int, skill_id: int): return _redirect(request, f"/academy/{campaign_id}/chapter/{skill_id}")

@router.get("/apps/academy/{campaign_id}/review/{evidence_id}")
def legacy_review(request: Request, campaign_id: int, evidence_id: int): return _redirect(request, f"/academy/{campaign_id}/review/{evidence_id}")
