
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from database import get_current_user_id
from . import presentation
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
    return render("academy_home.html", request=request, **data)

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
    return render("academy_quest.html", request=request, campaign=campaign, skill=skill, lesson=lesson, chapter=current,
                  previous=chapters[index - 1] if index else None, following=chapters[index + 1] if index + 1 < len(chapters) else None,
                  total=len(chapters), hint=hint, simulation=bool(simulation))

@router.post("/academy/{campaign_id}/chapter/{skill_id}/evidence")
@router.post("/apps/academy/{campaign_id}/quest/{skill_id}/evidence")
def academy_evidence(campaign_id: int, skill_id: int, answer: str = Form(...), evidence_type: str = Form("challenge"), hints: int = Form(0)):
    if not answer.strip(): raise HTTPException(400)
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
    if not skill: raise HTTPException(404)
    evidence_id = store.record_learner_evidence(get_current_user_id(), campaign_id, skill_id, evidence_type, answer, hints)
    if not evidence_id: raise HTTPException(403)
    return RedirectResponse(f"/academy/{campaign_id}/review/{evidence_id}", 303)

@router.get("/academy/{campaign_id}/review/{evidence_id}", response_class=HTMLResponse)
def academy_review(request: Request, campaign_id: int, evidence_id: int):
    evidence = store.evidence_for(get_current_user_id(), campaign_id, evidence_id)
    if not evidence: raise HTTPException(404)
    campaign = _campaign_or_404(campaign_id)
    skill = next((s for s in campaign["skills"] if s["id"] == evidence["skill_id"]), None)
    return render("academy_review.html", request=request, campaign_id=campaign_id, campaign=campaign, skill=skill, evidence=evidence)

# ---- old links keep working (bookmarks, notifications) ----

@router.get("/apps/academy")
def legacy_home(request: Request): return _redirect(request, "/academy")

@router.get("/apps/academy/{campaign_id}")
def legacy_campaign(request: Request, campaign_id: int): return _redirect(request, f"/academy/{campaign_id}")

@router.get("/apps/academy/{campaign_id}/quest/{skill_id}")
def legacy_quest(request: Request, campaign_id: int, skill_id: int): return _redirect(request, f"/academy/{campaign_id}/chapter/{skill_id}")

@router.get("/apps/academy/{campaign_id}/review/{evidence_id}")
def legacy_review(request: Request, campaign_id: int, evidence_id: int): return _redirect(request, f"/academy/{campaign_id}/review/{evidence_id}")
