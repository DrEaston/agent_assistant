from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from database import get_current_user_id
from .store import AcademyStore

router = APIRouter(); store = None; templates = None

def configure(database, jinja):
    global store, templates
    store, templates = AcademyStore(database), jinja

def render(name, **context): return HTMLResponse(templates.get_template(name).render(**context))

@router.get("/apps/academy", response_class=HTMLResponse)
def academy_home(request: Request):
    conn = store._conn(); rows = conn.execute("SELECT * FROM academy_campaigns WHERE user_id=? ORDER BY id", (get_current_user_id(),)).fetchall()
    return render("academy_home.html", request=request, campaigns=rows)

@router.get("/apps/academy/{campaign_id}", response_class=HTMLResponse)
def academy_campaign(request: Request, campaign_id: int):
    campaign = store.campaign(get_current_user_id(), campaign_id)
    if not campaign: raise HTTPException(404)
    return render("academy_campaign.html", request=request, campaign=campaign)

@router.post("/apps/academy/{campaign_id}/depth")
def academy_depth(campaign_id: int, depth: str = Form(...)):
    if depth not in {"survey", "working", "deep"}: raise HTTPException(400)
    store._conn().execute("UPDATE academy_campaigns SET depth=? WHERE id=? AND user_id=?", (depth, campaign_id, get_current_user_id())); store.db._commit()
    return RedirectResponse(f"/apps/academy/{campaign_id}", 303)

@router.get("/apps/academy/{campaign_id}/quest/{skill_id}", response_class=HTMLResponse)
def academy_quest(request: Request, campaign_id: int, skill_id: int, hint: int = 0, simulation: int = 0):
    campaign = store.campaign(get_current_user_id(), campaign_id); skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None) if campaign else None
    if not skill or not skill["available"]: raise HTTPException(403)
    return render("academy_quest.html", request=request, campaign=campaign, skill=skill, hint=hint, simulation=simulation)

@router.post("/apps/academy/{campaign_id}/quest/{skill_id}/evidence")
def academy_evidence(campaign_id: int, skill_id: int, answer: str = Form(...), evidence_type: str = Form("challenge"), hints: int = Form(0)):
    evidence_id = store.record_evidence(skill_id, "learner", str(get_current_user_id()), evidence_type, answer, hints)
    return RedirectResponse(f"/apps/academy/{campaign_id}/review/{evidence_id}", 303)

@router.get("/apps/academy/{campaign_id}/review/{evidence_id}", response_class=HTMLResponse)
def academy_review(request: Request, campaign_id: int, evidence_id: int):
    row = store._conn().execute(
        "SELECT e.* FROM academy_evidence e "
        "JOIN academy_skills s ON s.id = e.skill_id "
        "JOIN academy_campaigns c ON c.id = s.campaign_id "
        "WHERE e.id=? AND c.id=? AND c.user_id=?",
        (evidence_id, campaign_id, get_current_user_id()),
    ).fetchone()
    if not row: raise HTTPException(404)
    return render("academy_review.html", request=request, campaign_id=campaign_id, evidence=row)
