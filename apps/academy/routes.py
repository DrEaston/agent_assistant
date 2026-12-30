
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from database import get_current_user_id
from core.notify.store import clean_url, optional_learning
from . import classes as academy_classes, grader, presentation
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
    return render("academy_home.html", request=request, classes=classes, lessons=lessons, **data)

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
    lesson_reports = store.lesson_feedback_for(get_current_user_id(), campaign_id=campaign_id, skill_id=skill_id)
    return render("academy_quest.html", request=request, campaign=campaign, skill=skill, lesson=lesson, chapter=current,
                  previous=chapters[index - 1] if index else None, following=chapters[index + 1] if index + 1 < len(chapters) else None,
                  total=len(chapters), hint=hint, simulation=bool(simulation), lesson_reports=lesson_reports)

@router.post("/academy/{campaign_id}/chapter/{skill_id}/evidence")
@router.post("/apps/academy/{campaign_id}/quest/{skill_id}/evidence")
def academy_evidence(campaign_id: int, skill_id: int, answer: str = Form(...), evidence_type: str = Form("challenge"), hints: int = Form(0)):
    if not answer.strip(): raise HTTPException(400)
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
    if not skill: raise HTTPException(404)
    evidence_id = store.record_learner_evidence(get_current_user_id(), campaign_id, skill_id, evidence_type, answer, hints)
    if not evidence_id: raise HTTPException(403)
    grader.grade(store, get_current_user_id(), campaign_id, evidence_id)
    return RedirectResponse(f"/academy/{campaign_id}/review/{evidence_id}", 303)

@router.post("/academy/{campaign_id}/review/{evidence_id}/grade")
def academy_grade(campaign_id: int, evidence_id: int):
    uid = get_current_user_id()
    evidence = store.evidence_for(uid, campaign_id, evidence_id)
    if not evidence:
        raise HTTPException(404)
    if not evidence["assessor"]:
        grader.grade(store, uid, campaign_id, evidence_id)
    return RedirectResponse(f"/academy/{campaign_id}/review/{evidence_id}", 303)


@router.get("/academy/{campaign_id}/review/{evidence_id}", response_class=HTMLResponse)
def academy_review(request: Request, campaign_id: int, evidence_id: int):
    uid = get_current_user_id()
    evidence = store.evidence_for(uid, campaign_id, evidence_id)
    if not evidence: raise HTTPException(404)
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
                  skill=skill, evidence=evidence, reference=reference, following=following)

# ---- old links keep working (bookmarks, notifications) ----

@router.get("/apps/academy")
def legacy_home(request: Request): return _redirect(request, "/academy")

@router.get("/apps/academy/{campaign_id}")
def legacy_campaign(request: Request, campaign_id: int): return _redirect(request, f"/academy/{campaign_id}")

@router.get("/apps/academy/{campaign_id}/quest/{skill_id}")
def legacy_quest(request: Request, campaign_id: int, skill_id: int): return _redirect(request, f"/academy/{campaign_id}/chapter/{skill_id}")

@router.get("/apps/academy/{campaign_id}/review/{evidence_id}")
def legacy_review(request: Request, campaign_id: int, evidence_id: int): return _redirect(request, f"/academy/{campaign_id}/review/{evidence_id}")
