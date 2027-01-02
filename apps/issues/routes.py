"""Dieter Studio: the inbox for problem reports and change requests.

Studio collects reports (this form, "Report a problem" on any page, other services via
/internal/studio/reports) and keeps each one's history, including archived Codex runs. Claude reads them and marks
them done through the connector (apps/issues/connector.py): Curtis asks in a Claude chat, from any device.
(Sending a report to Claude Code as a GitHub issue was retired; old reports keep their issue link.)

The main app calls configure() at startup and includes `router`.
"""

import logging
import re
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from typing import List

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ui
from core.invitations import PARTNER_HOME
from core.reviews import Invalid as ReviewInvalid, ReviewStore

from .manifest import APP
from .partners import KINDS, PreviewChanged, Sharing
from .store import MAX_PICTURE_BYTES, MAX_PICTURES, PRIORITIES, Invalid, StudioStore

router = APIRouter()
BASE = "/apps/issues"

_templates = ui.templates(Path(__file__).parent / "templates")
_state = {"store": None, "reviews": None, "db": None, "require_admin": None, "summarize": None, "areas": ()}


def configure(db, require_admin, summarize=None, areas=(), day_ahead=None):
    """require_admin(request) raises unless the user is an admin.
    summarize(text, page_url, page_title) -> {"title", "area"} drafts a title (falls back to the first line)."""
    from core.chat import builds
    builds.on_github_merges = reconcile_merges
    store = StudioStore(db)
    _state.update(store=store, reviews=ReviewStore(db), db=db, require_admin=require_admin,
                  summarize=summarize, areas=tuple(areas), day_ahead=day_ahead)


def startup():
    """Tidy-ups that write to the database, run once it's loaded (api.py prepare_database)."""
    try:
        filled = store().archive_codex_runs()
        if filled:
            print(f"Studio: archived old Codex runs onto {filled} reports")
    except Exception as exc:
        print(f"Warning: Studio could not archive Codex runs: {exc}")


def store():
    if _state["store"] is None:
        raise RuntimeError("Studio is not configured")
    return _state["store"]


def render(name, request, **context):
    context.setdefault("app", APP)
    context.setdefault("page_url", str(request.url.path))
    if name == "studio_now.html":
        context.setdefault("costs", {"snapshot": None, "latest_attempt": None})
        always = context.get("always_on") or {}
        always.setdefault("claude_capacity", {"current": False,
                                               "minimum_reserve": always.get("claude_weekly_floor", 10)})
        slots = context.get("codex_slots")
        if slots:
            slots.setdefault("allowance", {"current": False})
            slots.setdefault("mode", "strict_pace")
            slots.setdefault("reserve", 15)
    return HTMLResponse(_templates.get_template(name).render(**context))


def admin(request):
    _state["require_admin"](request)


def review_store():
    return _state["reviews"]


@router.get("/reviews/{review_id}")
def structured_review(request: Request, review_id: int, saved: int = 0):
    admin(request)
    review = review_store().get(review_id, _user_id())
    if not review:
        raise HTTPException(status_code=404, detail="Review not found")
    review = review_store().summary(review)
    current = next((item for item in review["items"] if not item["decision"]), None)
    return render("structured_review.html", request, review=review, current=current, saved=bool(saved))


@router.post("/reviews/{review_id}/items/{item_id}")
def structured_review_decide(request: Request, review_id: int, item_id: int,
                             decision: str = Form(...), changed: str = Form("")):
    admin(request)
    try:
        review_store().decide(review_id, _user_id(), item_id, decision, changed.strip())
    except ReviewInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"/reviews/{review_id}?saved=1", status_code=303)


@router.get(BASE + "/merges/{number}")
def held_merge_page(number: int, request: Request):
    """A phone-sized explanation and safe merge control for a held pull request."""
    admin(request)
    from . import merges

    repo = request.query_params.get("repo") or merges.REPO
    pull = merges.detail(number, repo=repo)
    if not pull:
        raise HTTPException(status_code=404, detail="Pull request not found")
    return render("held_merge.html", request, title=f"Pull request #{number}", pull=pull,
                  message=request.query_params.get("message") or "")


@router.post(BASE + "/merges/{number}")
def held_merge_action(number: int, request: Request):
    admin(request)
    from core.notify import routes as notify_routes
    from . import merges

    repo = request.query_params.get("repo") or merges.REPO
    result = merges.merge(number, repo=repo)
    if result["ok"]:
        notify_routes.store().done(_user_id(), merges.key(number, repo))
        if repo.lower() == merges.REPO.lower():
            answer_merge_questions(number)
    if request.headers.get("accept") == "application/json":
        return JSONResponse(result)
    message = quote(result["message"], safe="")
    return RedirectResponse(url=f"{BASE}/merges/{number}?repo={quote(repo, safe='')}&message={message}", status_code=303)


def require_report(report_id):
    report = store().report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


def _user_fields(request):
    user = getattr(request.state, "current_user", None) or {}
    get = user.get if hasattr(user, "get") else (lambda k, d="": getattr(user, k, d))
    return {"reporter_name": get("display_name", "") or get("name", "") or get("email", "") or "",
            "reporter_email": get("email", "") or ""}


def _draft_title(text, page_url, page_title, area):
    if _state["summarize"]:
        try:
            draft = _state["summarize"](text, page_url=page_url, page_title=page_title) or {}
            return draft.get("title") or "", area or draft.get("area") or ""
        except Exception as exc:
            print(f"Warning: Studio title draft failed: {exc}")
    first = re.sub(r"\s+", " ", text.strip().splitlines()[0])[:90]
    return first, area


# ---------------------------------------------------------------- pages

@contextmanager
def _sharing(request):
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Use the Studio form.")
    try:
        yield Sharing(store())
    except PermissionError:
        raise HTTPException(404, "Shared project unavailable or changed.") from None
    except PreviewChanged:
        raise HTTPException(409, "The preview changed or expired. Preview the project again.") from None


def _partner_page(request, sharing, **context):
    page = render("studio_partners.html", request, home=PARTNER_HOME, owner=sharing.owner,
                  actor=_user_id(), kinds=KINDS, **context)
    page.headers["Cache-Control"] = "private, no-store"
    return page


@router.get(PARTNER_HOME)
def partner_home(request: Request, project: int = 0):
    with _sharing(request) as sharing:
        selection = sharing.project(project) if project else None
        return _partner_page(request, sharing, selection=selection,
                             recipients=sharing.recipients(project) if project else [],
                             spaces=[s for s in sharing.spaces() if not project or s["project_id"] == project])


@router.post(PARTNER_HOME + "/{project}/preview")
def partner_preview(request: Request, project: int, recipient: int = Form(...)):
    with _sharing(request) as sharing:
        return _partner_page(request, sharing, preview=sharing.preview(project, recipient))


@router.post(PARTNER_HOME + "/{project}/confirm")
def partner_confirm(request: Request, project: int, recipient: int = Form(...), token: str = Form(...)):
    with _sharing(request) as sharing:
        share = sharing.confirm(project, recipient, token)
        return RedirectResponse(f"{PARTNER_HOME}/{project}/{share}", 303)


@router.get(PARTNER_HOME + "/{project}/{share}")
def partner_editor(request: Request, project: int, share: int):
    with _sharing(request) as sharing:
        space = store().project_workspace(project, share)
        permissions = space.permissions()
        title = sharing.conn.execute("SELECT title FROM studio_share_titles WHERE share_id=?", (share,)).fetchone()
        if not title:
            raise PermissionError
        priority = sharing.conn.execute("SELECT priority_score FROM projects WHERE id=? AND user_id=?",
                                        (project, _user_id())).fetchone()
        return _partner_page(request, sharing, title=title[0], entries=space.items(), permissions=permissions,
                             priority=priority[0] if priority else None,
                             project=project, url=f"{PARTNER_HOME}/{project}/{share}")


@router.post(PARTNER_HOME + "/{project}/{share}/priority")
def partner_priority(request: Request, project: int, share: int, score: int = Form(..., ge=1, le=5)):
    with _sharing(request):
        store().project_workspace(project, share).priority(score)
        return RedirectResponse(f"{PARTNER_HOME}/{project}/{share}", 303)


@router.post(PARTNER_HOME + "/{project}/{share}/revoke")
def partner_revoke(request: Request, project: int, share: int):
    with _sharing(request):
        store().project_workspace(project, share).revoke()
        return RedirectResponse(PARTNER_HOME, 303)


@router.post(PARTNER_HOME + "/{project}/{share}/items")
def partner_write(request: Request, project: int, share: int, body: str = Form(...), report: int = Form(0),
                  kind: str = Form(""), item: int = Form(0), revision: int = Form(0)):
    with _sharing(request):
        space = store().project_workspace(project, share)
        if not body.strip() or (not item and kind not in KINDS):
            raise HTTPException(400, "Choose an item type and enter text.")
        if item:
            space.edit(item, revision, body)
        else:
            space.add(kind, body, report or None)
        return RedirectResponse(f"{PARTNER_HOME}/{project}/{share}", 303)

@router.get(BASE)
def studio_home(request: Request, show: str = "active"):
    admin(request)
    which = show if show in ("active", "done", "all", "deleted") else "active"
    return render("studio_index.html", request, reports=store().reports(which), show=which, counts=store().counts(),
                  questions=len(store().open_questions()))


@router.get(BASE + "/development")
def studio_development(request: Request, project: int = 0, report: int = 0):
    """Open the shared conversation view with server-checked Studio context."""
    admin(request)
    context = BASE + "/development"
    query = []
    if project:
        if not _state["db"].get_project_by_id(project):
            raise HTTPException(status_code=404, detail="Project not found")
        query.append(f"project={project}")
    if report:
        require_report(report)
        query.append(f"report={report}")
    if query:
        context += "?" + "&".join(query)
    target = "/ask?source=development&return_to=" + quote(context, safe="/")
    return RedirectResponse(target, status_code=303)


@router.get("/morning")
@router.get(BASE + "/morning")
def studio_morning(request: Request):
    admin(request)
    day_ahead = _state.get("day_ahead")
    day = day_ahead() if day_ahead else {}
    morning = store().morning_review(_user_id())
    if day.get("learning"):
        lesson = day["learning"][0]
        morning["learn"] = [dict(title=lesson["title"], url=lesson["url"], ready=True,
                                 detail=f"{lesson['campaign']} / Mastery {lesson['mastery']}/{lesson['target']}")]
    return render("studio_morning.html", request, morning=morning, day=day)


@router.post(BASE + "/morning/checked")
def studio_morning_checked(request: Request, key: str = Form(...), version: str = Form(...)):
    admin(request)
    store().check_morning_prompt(_user_id(), key, version)
    return RedirectResponse(url=BASE + "/morning", status_code=303)


@router.get(BASE + "/new")
def studio_new(request: Request, area: str = "", page: str = ""):
    admin(request)
    return render("studio_new.html", request, area=area, page=page, areas=_state["areas"])


@router.post(BASE + "/create")
async def studio_create(request: Request, text: str = Form(...), area: str = Form(""), page: str = Form(""),
                        page_title: str = Form(""), pictures: List[UploadFile] = File(default=[])):
    admin(request)
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Describe the problem or change.")
    files = []
    for f in pictures:
        if not f.filename:  # an empty picker sends one blank part
            continue
        files.append((f.filename, f.content_type or "", await f.read(MAX_PICTURE_BYTES + 1)))
    if len(files) > MAX_PICTURES:
        raise HTTPException(status_code=400, detail=f"Up to {MAX_PICTURES} pictures at a time.")
    title, area = _draft_title(text, page, page_title, area)
    db = _state["db"]
    duplicate = db.find_recent_duplicate_app_feedback_report(text, area or "Dieter")
    if duplicate:
        return RedirectResponse(url=f"{BASE}/{duplicate['id']}", status_code=303)
    report_id = db.add_app_feedback_report(title=title or "Change request", area=area or "Dieter", page_url=page[:300],
                                           page_title=page_title[:200] or "Studio", raw_feedback=text[:4000],
                                           **_user_fields(request))
    db.append_app_feedback_report_action(report_id, "created", "Report created in Studio.")
    if files:
        try:
            store().add_pictures(report_id, files)
        except Invalid as exc:
            db.append_app_feedback_report_action(report_id, "note", f"Pictures not saved: {exc}")
        else:
            db.append_app_feedback_report_action(report_id, "note", f"{len(files)} picture(s) attached.")
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)


# ---------------------------------------------------------------- questions for him

# Assistants ask with studio_ask (apps/issues/connector.py): the question is saved on the report, the report waits on
# him, and it goes to For you with a push. "Answer my questions" walks through every open one, one card at a time.

def _user_id():
    from database import get_current_user_id

    return get_current_user_id()


def _notify():
    try:
        from core.notify import routes as notify_routes

        return notify_routes.store()
    except Exception:
        return None


def question_key(question_id):
    return f"studio-q:{int(question_id)}"


def post_question(question, user_id=None):
    """Put a new question in his For you list, with a push. Quietly does nothing where notifications aren't set up."""
    notify, user_id = _notify(), user_id or _user_id()
    if not notify or not user_id:
        return
    try:
        detail = (question.get("context") or question.get("recommended_why") or
                  ((question.get("steps") or [""])[0]))
        body = _clean_notification(detail) if detail else (
            f"{question.get('asked_by_label') or 'An assistant'} needs your decision. Tap to see options.")
        notify.post(user_id, "studio", question_key(question["id"]),
                    (question.get("action_label") or f"#{question['report_id']}: {question['question']}")[:200],
                    url=f"{BASE}/questions?first={question['id']}",
                    kind="question", push=True,
                    body=body)
    except Exception as exc:
        print(f"Warning: could not post a Studio question to For you: {exc!r}")


def _clean_notification(text, limit=160):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit + 1].rsplit(" ", 1)[0].rstrip(".,;: ")
    return cut + "…"


def answer_question(question_id, answer, user_id=None, by="curtis"):
    """Save an attributed answer and take the question off For you."""
    saved = store().answer(question_id, answer, by=by)
    notify, user_id = _notify(), user_id or _user_id()
    if notify and user_id:
        try:
            notify.done(user_id, question_key(question_id))
        except Exception as exc:
            print(f"Warning: could not close a Studio question in For you: {exc!r}")
    saved["build"] = _start_after_last_answer(saved)
    return saved


def _start_after_last_answer(saved):
    """His answer was the last open question on a report: start it the way Start now does (docs/answer_restarts_plan.md,
    "Decided"), with the same checks. Never when restricted memories are unlocked (nothing from then leaves Dieter),
    and never raises: a build that can't start leaves the report for Start now or the next run."""
    if saved.get("left_on_report"):
        return {"started": False, "queued": False}
    try:
        from core.memory import store as memory_store

        if memory_store.UNLOCKED.get():
            return {"started": False, "queued": False, "say": "Restricted memories are unlocked, so Claude doesn't start now."}
        report = store().report(saved["report_id"])
        if not report or report["status"] not in STARTABLE or report["blocked_by"]:
            return {"started": False, "queued": False}
        result = start_report(report["id"])
        return {"started": bool(result.get("started")), "queued": bool(result.get("queued")),
                "say": result.get("say", "")}
    except Exception as exc:
        try:
            from core import errors

            errors.record("studio answer (start build)", exc)
        except Exception:
            pass
        return {"started": False, "queued": False}


def _merge_targets(q, user_id):
    """Only direct merge requests. Explicit PR references take precedence over report history."""
    from urllib.parse import parse_qs, urlsplit
    from . import merges

    words = str(q.get("question") or "")
    intent = r"^(?:(?:do you want (?:me |us )?to|should (?:i|we|you)|can (?:i|we|you)|would you like (?:me |us )?to|please) )?(?:review (?:and|&) )?merge\b"
    if not any(re.match(intent, text.strip(), re.I) for text in (words, q.get("action_label") or "")):
        return set()
    links = [link["url"] for link in q.get("review_links") or []] + [q.get("destination_url") or ""]
    targets = set()
    for link in links:
        url = urlsplit(link)
        match = re.fullmatch(r"/([^/]+/[^/]+)/pull/(\d+)(?:/.*)?", url.path)
        if match and url.hostname == "github.com":
            if match[1].lower() != merges.REPO.lower():
                return set()
            targets.add(int(match[2]))
        held = re.fullmatch(r"/apps/issues/merges/(\d+)/?", url.path)
        if held and url.hostname in (None, "askdieter.ai"):
            if parse_qs(url.query).get("repo", [merges.REPO])[0].lower() != merges.REPO.lower():
                return set()
            targets.add(int(held[1]))
    if targets:
        return targets
    refs = re.findall(r"(?:\bPR|\bpull request|\bmerge)\s*#(\d+)", words, re.I)
    if refs:
        return set(map(int, refs))
    if "#" in words:
        return {int(n) for n in re.findall(r"#(\d+)", words)} if not re.search(r"\bStudio\s*#", words, re.I) else set()
    if not q.get("report_id"):
        return set()
    conn = store().db.connect()
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='dieter_chat_builds'").fetchone():
        return set()
    rows = conn.execute("SELECT DISTINCT COALESCE(github_pr,pull_request) FROM dieter_chat_builds "
                        "WHERE user_id=? AND report_id=? AND COALESCE(github_pr,pull_request) IS NOT NULL",
                        (user_id, q["report_id"]))
    return {row[0] for row in rows}


def _held_merge_numbers(text, user_id=None):
    """Pull request numbers in a question's words that are held for him (an open merge item in For you)."""
    notify, user_id = _notify(), user_id or _user_id()
    if not notify or not user_id:
        return []
    mentioned = _merge_targets(text if isinstance(text, dict) else {"question": text}, user_id)
    found = []
    try:
        for item in notify.posted(user_id):
            parts = str(item.get("key") or "").split(":")
            if (item.get("kind") == "merge" and len(parts) == 2 and parts[1].isdigit()
                    and str(item.get("url") or "").startswith(BASE + "/merges/") and int(parts[1]) in mentioned):
                found.append(int(parts[1]))
    except Exception:
        return []
    return found


def reconcile_merges(db, user_id, numbers, clear_cards=True):
    """Retry on cached results too, even if an earlier sync already cleared the merge card."""
    if db is not _state["db"] or not db.connect().execute(
            "SELECT 1 FROM users WHERE id=? AND role='admin'", (user_id,)).fetchone():
        return
    from . import merges
    notify = _notify()
    if clear_cards and notify:
        keys = {merges.key(n) for n in numbers}
        for item in notify.posted(user_id):
            if item["kind"] == "merge" and item["key"] in keys:
                notify.done(user_id, item["key"])
    _answer_confirmed(numbers, user_id)


def answer_merge_questions(number, user_id=None):
    _answer_confirmed({int(number)}, user_id or _user_id())


def _answer_confirmed(numbers, user_id):
    for q in store().open_questions():
        try:
            targets = _merge_targets(q, user_id)
            if len(targets) == 1 and targets <= numbers:
                answer_question(q["id"], f"Merged #{targets.pop()}", user_id, by="github")
        except Exception as exc:
            print(f"Warning: could not close a merge question: {type(exc).__name__}")


def _skipped(skip):
    return [int(n) for n in str(skip or "").split(",") if n.strip().isdigit()][:100]


def _project_questions(user_id):
    """Questions Claude asked on Assistant projects (in For you): shown as links, answered on the project."""
    notify = _notify()
    if not notify or not user_id:
        return []
    try:
        return [i for i in notify.posted(user_id) if i.get("kind") == "question" and i.get("app") != "studio"]
    except Exception:
        return []


def _for_you(request):
    """The same ordered list used by the Ask-bar count and the For you page."""
    try:
        from core.notify import routes as notify_routes

        return notify_routes.for_you(request)
    except Exception as exc:
        print(f"Warning: To do list unavailable on Studio questions: {exc!r}")
        return []


@router.get(BASE + "/questions")
def studio_questions(request: Request, skip: str = "", first: int = 0, answered: int = 0, ready: int = 0, began: int = 0):
    admin(request)
    skipped = _skipped(skip)
    waiting = store().open_questions()
    unavailable = None
    if first:  # opened from a push: that one first
        waiting.sort(key=lambda q: q["id"] != first)
        if not any(q["id"] == first for q in waiting):
            question = store().question(first)
            if question:
                report = store().report(question["report_id"])
                unavailable = dict(question, report_title=(report or {}).get("title", ""),
                                   report_status=(report or {}).get("status", ""))
    fresh = [] if unavailable else [q for q in waiting if q["id"] not in skipped]
    card = fresh[0] if fresh else None
    if card:
        from .conversation import provider_statuses
        from core.preview_links import question_preview

        report = store().report(card["report_id"])
        searchable = "\n".join([card.get("question", ""), card.get("context", "")] +
                               [h.get("summary", "") for h in report.get("history", [])[-3:]])
        links = list(card.get("review_links") or [])
        if card.get("destination_url"):
            links.append({"label": "Open the page", "url": card["destination_url"]})
        preview = question_preview(card["question"])
        if preview:
            links.append({"label": "Open preview", "url": preview})
        for number in re.findall(r"(?:PR|pull request)\s*#(\d+)", searchable, re.I):
            links.append({"label": f"Pull request #{number}",
                          "url": f"https://github.com/DrEaston/agent_assistant/pull/{number}"})
        unique = {link["url"]: link for link in links}
        card = dict(card, preview=preview, review_links=list(unique.values()),
                    recent_history=report.get("history", [])[-3:], merge_numbers=_held_merge_numbers(card),
                    conversation_providers=provider_statuses())
    for_you = _for_you(request) if not card and not skipped else []
    return render("studio_questions.html", request, card=card, position=len(waiting) - len(fresh) + 1,
                  total=len(waiting), skip=",".join(str(n) for n in skipped), skipped=len(waiting) - len(fresh),
                  answered=answered, projects=_project_questions(_user_id()),
                  ready=store().report(ready) if ready else None, began=bool(began),
                  next_item=for_you[0] if for_you else None, unavailable=unavailable)


def _conversation_error(exc):
    state = getattr(exc.state, "value", exc.state)
    return JSONResponse({"ok": False, "state": state, "reason": exc.reason}, status_code=409)


@router.post(BASE + "/questions/{question_id}/conversation/open")
def studio_conversation_open(request: Request, question_id: int):
    """Open a local bounded conversation and return a deterministic explanation only."""
    admin(request)
    from core.conversation import ConversationError
    from .conversation import service

    question = store().question(question_id)
    if not question or not question.get("open"):
        raise HTTPException(status_code=404, detail="Question not found")
    try:
        conversation = service.open(str(_user_id()), "issues", str(question_id), "codex")
        explanation = service.explain(conversation.id, str(_user_id()), "issues")
        return {"ok": True, "conversation_id": conversation.id, "explanation": explanation,
                "state": "ready", "provider": "codex"}
    except ConversationError as exc:
        return _conversation_error(exc)


@router.post(BASE + "/questions/{question_id}/conversation")
async def studio_conversation_send(request: Request, question_id: int):
    """Explicit Send is the only Studio surface that may ask the read-only service for inference."""
    admin(request)
    from core.conversation import ConversationError
    from .conversation import service

    body = await request.json()
    conversation_id = str(body.get("conversation_id") or "")
    provider = str(body.get("provider") or "codex")
    try:
        service.switch_provider(conversation_id, str(_user_id()), "issues", provider)
        reply = service.send(conversation_id, str(_user_id()), "issues", str(body.get("text") or ""),
                             retry=bool(body.get("retry")))
        return {"ok": True, "state": reply.state.value, "text": reply.text,
                "provider": reply.actual_provider, "model": reply.actual_model,
                "billing": reply.billing_status, "evidence": reply.billing_evidence,
                "input_units": reply.input_units, "output_units": reply.output_units,
                "latency_ms": reply.latency_ms}
    except ConversationError as exc:
        return _conversation_error(exc)


@router.post(BASE + "/questions/{question_id}/answer")
async def studio_answer(request: Request, question_id: int, choice: str = Form(""), text: str = Form(""),
                  attachment: UploadFile | None = File(None),
                  skip: str = Form(""), back: str = Form(""), answered: int = Form(0)):
    admin(request)
    choice, text = choice.strip(), text.strip()
    answer = f"{choice} ({text})" if choice and text else (choice or text)
    if attachment and attachment.filename:
        from core.media import routes as media_routes
        try:
            item = media_routes.connector.store().add(await attachment.read(), f"Studio question #{question_id} attachment",
                                          "you", source=f"Studio question #{question_id}",
                                          file_name=attachment.filename)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        reference = f"Media {item['id']} ({item['page']})"
        answer = f"{answer}\n{reference}" if answer else reference
    try:
        saved = answer_question(question_id, answer)
    except Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if back == "report":
        return RedirectResponse(url=f"{BASE}/{saved['report_id']}", status_code=303)
    target = f"{BASE}/questions?answered={answered + 1}"
    if not saved["left_on_report"]:
        target += f"&ready={saved['report_id']}"  # its last question: Claude started it, or offer Start now
        if saved["build"]["started"] or saved["build"]["queued"]:
            target += "&began=1"
    if _skipped(skip):
        target += "&skip=" + ",".join(str(n) for n in _skipped(skip))
    elif not store().open_questions():
        for_you = _for_you(request)
        if for_you:
            target = for_you[0].get("url") or "/notifications"
    return RedirectResponse(url=target, status_code=303)


# Old Studio addresses (under Assistant) and the old worker page keep working.
@router.get("/apps/assistant/feedback")
@router.get("/apps/assistant/feedback/{rest:path}")
@router.get(BASE + "/workers")
def studio_old_links(rest: str = ""):
    target = f"{BASE}/{rest.split('/')[0]}" if rest and rest.split("/")[0].isdigit() else BASE
    return RedirectResponse(url=target, status_code=303)


# ---------------------------------------------------------------- Start now: Claude Code on one report

# "Start now" hands a report to Claude Code straight away instead of waiting for the twice-a-day run: the Chat page's
# builds (core/chat/builds.py) in a conversation of the report's own, so Claude's reply lands there. Only a build
# number goes to GitHub; the run reads the report from that conversation.
STARTABLE = ("open", "triaged", "in_progress")  # not while it waits on him
STARTED = "claude_started"


def _chat_id(report):
    """The conversation Start now made for this report (the newest), or None."""
    for h in reversed(report["history"]):
        if h.get("action") == STARTED:
            try:
                return int((h.get("details") or {}).get("chat_id"))
            except (TypeError, ValueError):
                return None
    return None


def claude_state(report):
    """What the report page shows about Start now: why it can't, or the build in this report's conversation."""
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes
    from core.chat.store import NotFound

    from core.chat import project_steps

    blocked = list(report.get("blocked_by") or [])
    approval = chat_routes.builds().report_eligibility(report["id"])
    linked = project_steps.link(chat_routes.builds(), report["id"]) is not None
    state = {"missing": chat_builds.ready(), "linked": linked,
             "startable": report["status"] in STARTABLE and not blocked and not linked,
             "blocked_by": blocked, "pending_approval": approval["pending_approval"],
             "chat_id": None, "build": None}
    chat_id = _chat_id(report)
    if chat_id:
        try:
            chat_routes.store().chat(chat_id)
            state.update(chat_id=chat_id, build=chat_routes.builds().latest(chat_id))
        except NotFound:
            pass  # he deleted the conversation: the next Start now makes a new one
    return state


def _report_message(report):
    lines = [f"Studio report #{report['id']}: {report['title']}", "", report.get("raw_feedback") or ""]
    if report.get("page_url"):
        lines += ["", f"Page: {report['page_url']}"]
    if report.get("area"):
        lines.append(f"Area: {report['area']}")
    pics = store().pictures(report["id"])
    if pics:
        lines.append(f"Pictures attached to the report ({len(pics)}), in order: " +
                     ", ".join(p["filename"] or f"picture {i}" for i, p in enumerate(pics, 1)) +
                     f". View them at {BASE}/{report['id']}/pictures/<n> (Studio, signed in).")
    return "\n".join(lines).strip()


def _report_now(report_id, report):
    """The report as it stands, for the build: his answers and the latest notes. Builds have no Studio tools, so
    without this a build started by his answer can't see the answer."""
    lines = [f"Studio report #{report_id} now:"]
    answered = [q for q in store().questions(report_id) if not q["open"]]
    unanswered = [q for q in store().questions(report_id) if q["open"]]
    if answered:
        lines.append("His answers:")
        lines += [f"- Q: {q['question']}\n  A: {q['answer']}" for q in answered[-20:]]
    if unanswered:
        lines.append("Still unanswered: " + "; ".join(q["question"] for q in unanswered))
    notes = [h for h in report["history"] if (h.get("summary") or "").strip()
             and h.get("action") not in ("asked", "answered", STARTED)][-5:]
    if notes:
        lines.append("Latest notes:")
        lines += [f"- {str(h['summary']).strip()[:3000]}" for h in notes]
    return "\n".join(lines) if len(lines) > 1 else ""


RANK = {"high": 0, "normal": 1, "low": 2}


def start_report(report_id, chained=False, idle=False, manual=False):
    """Hand a report to Claude Code now (the page's Start now button, and the studio_start_now tool). Returns
    {"started": bool, "say": why or what happened, "chat_id"}."""
    report = store().report(report_id)
    if not report:
        raise Invalid(f"There's no report {report_id}.")
    state = claude_state(report)
    if state["missing"]:
        return {"started": False, "chat_id": state["chat_id"],
                "say": f"Start now isn't set up on the site ({', '.join(state['missing'])} missing)."}
    if state["blocked_by"]:
        return {"started": False, "chat_id": state["chat_id"],
                "say": "It waits for " + ", ".join(f"#{n}" for n in state["blocked_by"]) + " to be done first."}
    if state["pending_approval"]:
        kinds = ", ".join(item["approval_class"] for item in state["pending_approval"])
        return {"started": False, "queued": False, "chat_id": state["chat_id"],
                "pending_approval": state["pending_approval"],
                "say": f"It waits for Curtis's approval ({kinds}) before a build can start."}
    if state.get("linked"):
        return {"started": False, "chat_id": state["chat_id"], "say": "Use Start this step on the linked report."}
    if not state["startable"]:
        return {"started": False, "chat_id": state["chat_id"],
                "say": f"It's {report['status_label']}: Start now is for reports that are New or In progress."}
    if state["build"] and state["build"]["running"]:
        return {"started": False, "chat_id": state["chat_id"], "say": "Claude Code is already working on it."}
    if state["build"] and state["build"]["status"] == "queued":
        return {"started": False, "chat_id": state["chat_id"], "say": "It's waiting its turn; it starts by itself."}
    from core.chat import routes as chat_routes

    chats = chat_routes.store()
    chat_id = state["chat_id"]
    if not chat_id:
        chat_id = chats.create(f"Studio #{report_id}: {report['title']}")["id"]
        chats.add(chat_id, "user", _report_message(report))
    request_text = (f"Work on Studio report #{report_id} (what was said is in this conversation; the latest "
                    f"\"Studio report #{report_id} now\" message has his answers and the report's latest notes: you "
                    "have no Studio tools, so trust it), following the Dieter code part of docs/claude_runs.md: if "
                    "it needs a plan, plan first; one pull request. If you need him to decide something, end your "
                    "reply with the question and numbered options, put it in the reply file's \"question\" too (it reaches "
                    "his For you list), and stop.")
    update = _report_now(report_id, report)
    if update:
        chats.add(chat_id, "user", update)
    chats.add(chat_id, "user", f"Start now: work on Studio report #{report_id}.")
    if chained:
        request_text += (" This is the next step of its plan: do it, and if no steps are left, check the change live "
                         "and mark the report done (docs/claude_runs.md, step 4).")
    build = chat_routes.builds().start(chat_id, request_text, report_id=report_id, area=report.get("area") or "",
                                       rank=RANK.get(report.get("priority"), 1), chained=chained,
                                       idle=idle, studio_start=True, manual_start=manual)
    chats.add(chat_id, "assistant", build["say"], actions=[{"type": "build_started"}])
    _state["db"].append_app_feedback_report_action(
        report_id, STARTED, "Started Claude Code from Studio." if build["status"] == "starting" else build["say"],
        details={"chat_id": chat_id, "build_id": build["id"]})
    if build["status"] in ("starting", "queued") and report["status"] != "in_progress":
        store().set_status(report_id, "in_progress", "Claude Code is working on it (Start now)." if
                           build["status"] == "starting" else "Waiting its turn for Claude Code (Start now).",
                           internal_transition=True)
    return {"started": build["status"] == "starting", "queued": build["status"] == "queued", "chat_id": chat_id,
            "say": build["say"]}


def chain_next(report_id):
    """A build's pull request for this report merged: start the report's next step if it has one. Never when the
    report is done or waits on him (a question), blocked, or its chained builds hit the daily limit."""
    report = store().report(report_id)
    if not report or report["status"] not in STARTABLE or report["blocked_by"] or report["open_questions"]:
        return None
    result = start_report(report_id, chained=True)
    return bool(result.get("started") or result.get("queued"))


def _prs_waiting_on_review():
    return set()


def ready_reports():
    """Reports Claude could start now, highest priority first, then oldest: New or In progress, not blocked, with no
    build running or waiting for its turn, and not waiting on an independent review of the pull request its last build
    opened."""
    out = []
    reviewing = None
    for r in store().reports("active"):
        if r["status"] not in STARTABLE or r["blocked_by"]:
            continue
        state = claude_state(r)
        if state.get("linked") or state.get("pending_approval"):
            continue
        build = state["build"]
        if build and (build["running"] or build["status"] == "queued"):
            continue
        if build and build.get("status") == "replied" and build.get("pull_request"):
            reviewing = _prs_waiting_on_review() if reviewing is None else reviewing
            if build["pull_request"] in reviewing:
                continue
        out.append(r)
    return sorted(out, key=lambda r: (RANK.get(r.get("priority"), 1), r["id"]))


def idle_reports():
    """What the always-on picker may start, including details used to explain a missing runner."""
    return [{"id": r["id"], "title": r.get("title") or "", "area": r.get("area") or "",
             "execution_requirements": r.get("execution_requirements") or []}
            for r in ready_reports() if not r.get("open_questions")]


def start_ready(everything=False):
    """Start the first ready report (Start next), or put every one in line (Queue all). Returns how many it started
    or queued."""
    done = 0
    for r in ready_reports():
        result = start_report(r["id"])
        if result.get("started") or result.get("queued"):
            done += 1
        if not everything:
            break
    return done


# ---------------------------------------------------------------- Now (moved from Assistant, Studio #75)

NOW = BASE + "/now"


def _report_waits(builds_service, reports):
    """{report id: why the picker won't start it now} for active reports with nothing else holding them (#219)."""
    waits = {}
    for report in reports:
        if report.get("blocked_by") or report.get("open_questions") or \
                report.get("status") in ("watching", "waiting", "ready_for_review"):
            continue  # Now already says why these wait
        reason = builds_service.report_wait_reason(report["id"], live=False)
        if reason:
            waits[int(report["id"])] = reason
    return waits


def _now_for(user, admin_user, for_you):
    """The Now list. Builds, pull requests and For you come from core; the Board's parts (questions, sessions, last
    run, projects worked on at his PC) are what Assistant registered with core.now."""
    from core import now as core_now
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes
    from core.notify.store import startables

    def board(name):
        fn = core_now.source(name)
        return fn() if fn else []

    parts = {}
    for name, fn in (("builds", lambda: chat_routes.builds().running(user)),
                     ("completed", lambda: chat_routes.builds().done_today(user)),
                     ("for_you", for_you),
                     ("questions", lambda: board("questions")),
                     ("startables", lambda: startables(user, admin_user)),
                     ("sessions", lambda: board("sessions")),
                     ("runs", lambda: board("runs")),
                     ("pulls", chat_builds.open_pull_requests),
                     ("away", lambda: board("away"))):
        try:
            parts[name] = fn()
        except Exception as exc:  # one part's trouble never hides the rest
            print(f"Warning: the Now screen couldn't load {name}: {exc!r}")
            parts[name] = []
    try:
        parts["reports"] = store().reports("active")
        parts["duration_estimates"] = chat_routes.builds().duration_estimates(user)
        parts["duration_samples"] = chat_routes.builds().duration_samples(user)
    except Exception as exc:
        print(f"Warning: the Now projection couldn't load: {exc!r}")
        parts["reports"], parts["duration_estimates"] = [], {}
    try:  # why the picker is holding each report, from its own rule, so Now can't promise what won't start (#219)
        parts["waits"] = _report_waits(chat_routes.builds(), parts.get("reports") or [])
    except Exception as exc:
        print(f"Warning: the Now screen couldn't load why reports wait: {exc!r}")
        parts["waits"] = {}
    result = core_now.build_now(**parts)
    builds_service = chat_routes.builds()
    for item in result.get("backlog", {}).get("items", []):
        if item.get("id") and item.get("kind") in {"ready", "waiting"}:
            item["provider_options"] = builds_service.provider_options(
                {"report_id": item["id"], "user_id": user}, user)
    options = {item["id"]: item.get("provider_options") for item in result.get("backlog", {}).get("items", [])
               if item.get("provider_options")}
    for item in result.get("backlog", {}).get("forecast", {}).get("order", []):
        item["provider_options"] = options.get(item.get("id"), [])
    return result


def now_list(request):
    from core.notify import routes as notify_routes

    return _now_for(_user_id(), bool(notify_routes._state["is_admin"](request)), lambda: notify_routes.for_you(request))


def _sync_github_pulls(user_id):
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes

    try:
        chat_routes.builds().sync_github_pulls(user_id, chat_builds.all_pull_requests())
    except Exception as exc:
        print(f"Warning: pull request state could not sync: {type(exc).__name__}")


def lab_fix_clock_tick():
    """A campaign can be waiting even when its owner has no push subscriptions."""
    from database import reset_current_user_id, set_current_user_id
    from .lab_fixes import LabFixes

    fixes = LabFixes(_state["db"])
    for owner in fixes.waiting_runs():
        token = set_current_user_id(owner)
        try:
            _sync_github_pulls(owner)
            fixes.refresh(owner)
        except Exception as exc:
            print(f"Warning: Lab fix could not refresh: {type(exc).__name__}")
        finally:
            reset_current_user_id(token)


def tick(user_id):
    """The hourly clock: his daily push, "3 things need you, about 10 min" (docs/now_screen_plan.md, step 4)."""
    import time

    from core import now as core_now
    from core.notify import push as push_module
    from core.notify import routes as notify_routes

    _sync_github_pulls(user_id)

    try:
        from core.cost_monitor import CostStore, collect_if_due, evaluate_cost_alerts
        collect_if_due(_state["db"], user_id)
        evaluate_cost_alerts(CostStore(_state["db"]), notify_routes.store(), user_id)
    except Exception as exc:
        print(f"Warning: cloud cost snapshot could not refresh: {type(exc).__name__}")

    if not push_module.available() or not core_now.due_slot(time.time(), push_module.ZONE):
        return
    user = _state["db"].get_user_by_id(user_id)
    is_admin = bool(user and user["role"] == "admin" and user["status"] == "active")
    data = _now_for(user_id, is_admin, lambda: notify_routes.store().for_you(user_id, admin=is_admin))
    core_now.push_digest(notify_routes.push(), user_id, data, time.time(), push_module.ZONE)


def _research_job(request):
    authority = getattr(request.app.state, "research_simulation", None)
    if authority is None:
        return None
    try:
        return authority.now(request)
    except (PermissionError, HTTPException):
        return None
    except Exception as exc:
        logging.warning("Research simulation unavailable (%s)", type(exc).__name__)
        return None


@router.get(NOW)
def studio_now(request: Request):
    admin(request)
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes

    user = _user_id()
    if not chat_builds.ready():
        chat_routes.sweep_chain(user)  # a merged step starts the next one
    builds = chat_routes.builds()
    try:
        regressions = store().regression_summary()
    except Exception as exc:  # never hides the rest of Now
        print(f"Warning: the Now screen couldn't load regressions: {exc!r}")
        regressions = None
    from core.cost_monitor import CostStore
    costs = CostStore(_state["db"]).view(user)
    job = _research_job(request)
    page = render("studio_now.html", request, title="Now", now=now_list(request), costs=costs,
                  builds_ready=not chat_builds.ready(),
                  always_on=builds.always_on(user), stuck=builds.stuck(user), current=NOW, regressions=regressions,
                  daily_caps=chat_builds.build_caps.policy(builds, user),
                  codex_slots=_codex_slots(builds, user), machine_lanes=_machine_lanes(builds, user),
                  research=chat_routes.research_view(user), research_job=job,
                  lanes=_lanes_status(builds, user), incidents=_incidents(user))
    if job:
        page.headers["Cache-Control"] = "private, no-store"
    return page


LAB = "/lab"
BERTHA = BASE + "/bertha"


@router.get(BERTHA)
def studio_bertha(request: Request, said: str = "", problem: str = ""):
    admin(request)
    from core.chat import bertha_monitor, routes as chat_routes

    return render("studio_bertha.html", request, title="Bertha", said=said, problem=problem,
                  monitor=bertha_monitor.snapshot(chat_routes.builds(), _user_id()))


@router.get(LAB)
@router.get(BASE + "/lab")
def studio_lab(request: Request, said: str = "", problem: str = ""):
    """Deeter Lab (Studio #421): Bertha's readiness, the model families, and 1-tap allowlisted runs."""
    admin(request)
    from core.chat import routes as chat_routes
    from core.chat.lab_recipes import FAMILIES, RECIPES
    from core.chat.lab_notebooks import test_url

    from .lab_summary import summarize

    lab = chat_routes.lab_view(_user_id())
    for run in lab["runs"]:
        run["test_url"] = test_url(run["recipe"])
    families = [{**f, "recipes": [(rid, r) for rid, r in RECIPES.items() if r["family"] == f["id"]],
                 "summary": summarize(f, lab["cards"].get(f["id"], {}).get("scorecard"))}
                for f in FAMILIES]
    return render("studio_lab.html", request, title="Lab", families=families, lab=lab,
                  said=said, problem=problem, current=LAB)


@router.post("/research/sync")
def research_sync(request: Request, destination: str = Form("/research", alias="next")):
    _research_admin(request)
    from core.chat import routes as chat_routes
    from core.chat.lab_notebooks import TRACKS, test_url
    from core.chat.lab_recipes import RECIPES

    chat_routes.lab_notebooks().sync_all(_user_id())
    allowed = {"/research/" + track for track in TRACKS.values()}
    allowed.update(test_url(rid) for rid in RECIPES)
    return RedirectResponse(destination if destination in allowed else "/research", status_code=303)


def _research_admin(request):
    admin(request)
    if ui.is_pilot_scope():
        raise HTTPException(403)


@router.get("/research/{track}/sources/{kind}/{ref}")
def research_source(request: Request, track: str, kind: str, ref: int):
    _research_admin(request)
    from core.chat import lab_notebooks as books, routes as chat_routes

    family = books.canonical_family(track)
    if family:
        url = chat_routes.lab_notebooks().source(_user_id(), family, kind, ref)
        if url:
            return RedirectResponse(url, status_code=303)
    raise HTTPException(404)


@router.get("/research/{track}/notebook")
@router.get("/research/{track}/notebook/notebook.md")
def research_notebook(request: Request, track: str):
    _research_admin(request)
    from core.chat import lab_notebooks as books, routes as chat_routes

    family = books.canonical_family(track)
    if not family:
        raise HTTPException(404)
    download = request.url.path.endswith("/notebook.md")
    if track != books.TRACKS[family]:
        return RedirectResponse(books.notebook_url(family) + ("/notebook.md" if download else ""), status_code=303)
    notebook = chat_routes.lab_notebooks().current(_user_id(), family, include_empty=True)
    if not notebook:
        raise HTTPException(404)
    if download:
        return Response(notebook["content_markdown"], media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{notebook["slug"]}.md"'})
    notebook["track"] = track
    notebook["tests"] = books.build_test_index(notebook["payload"])
    return render("studio_notebook.html", request, app=dict(APP, id="research"), notebook=notebook,
                  title=notebook["title"], done=request.query_params.get("done", ""))


@router.get("/research")
@router.get("/research/{track}")
@router.get("/research/{track}/{recipe_id}")
def research_workspace(request: Request):
    _research_admin(request)
    from core.chat import lab_notebooks as books, routes as chat_routes

    # Only path segments select the page. Ignore query parameters on the shorter routes.
    track = request.path_params.get("track", "")
    recipe_id = request.path_params.get("recipe_id", "")
    family = books.canonical_family(track)
    if (track and not family) or (recipe_id and books.family_for_recipe(recipe_id) != family):
        raise HTTPException(status_code=404, detail="Research test or track not found")
    if track == "ask":
        return RedirectResponse(books.test_url(recipe_id) if recipe_id else "/research/kiwi", status_code=303)

    owner = _user_id()
    store = chat_routes.lab_notebooks()
    families = [family] if family else list(books.TRACKS)
    lab = chat_routes.lab_view(owner, monitor_only=True)
    tracks = []
    for key in families:
        notebook = store.current(owner, key, include_empty=True)
        tracks.append(books.track_view(key, notebook, lab["runs"], recipe_id))
    overview = tracks[0] if family else None
    test = books.build_test_detail(overview, recipe_id) if recipe_id else None
    return render("studio_research.html", request, app=dict(APP, id="research"), lab=lab,
                  tracks=tracks, overview=overview, test=test, test_url=books.test_url)


def _studio_back(said="", problem="", then=""):
    destination = BERTHA if then == "bertha" else LAB
    query = "&".join(f"{k}={quote(v)}" for k, v in (("said", said), ("problem", problem)) if v)
    return RedirectResponse(url=destination + ("?" + query if query else ""), status_code=303)


@router.post(LAB + "/run")
def studio_lab_run(request: Request, recipe: str = Form("")):
    """Queue a fixed run as the signed-in admin. The form sends a recipe id, never a command or path."""
    admin(request)
    from core.chat import routes as chat_routes
    from core.chat.lab_store import Refused

    try:
        chat_routes.lab_control(_user_id(), "run", recipe)
    except Refused as exc:
        return _studio_back(problem=str(exc))
    return _studio_back(said="Queued. Bertha starts it on its next check-in if its GPU is free.")


@router.post(LAB + "/campaign/{action}")
def studio_lab_campaign(request: Request, action: str, campaign: str = Form(""), then: str = Form("")):
    admin(request)
    from core.chat import routes as chat_routes
    from core.chat.lab_store import Refused

    if action not in ("start", "pause", "resume", "stop", "cancel"):
        return _studio_back(then=then, problem="Unknown campaign action.")
    try:
        result = chat_routes.lab_control(_user_id(), action, campaign)
        if action == "start":
            if result.get("already_covered"):
                return _studio_back(then=then, said="Already covered by a " + result["state"] + " campaign.")
            return _studio_back(then=then, said="Campaign queued." if result["state"] == "queued" else "Campaign started.")
    except Refused as exc:
        return _studio_back(then=then, problem=str(exc))
    message = {"cancel": "Removed from the queue.", "pause": "Paused. A running step can finish.",
               "resume": "Campaign resumed.", "stop": "Campaign stop requested."}[action]
    return _studio_back(then=then, said=message)


@router.post(LAB + "/stop")
def studio_lab_stop(request: Request, run: str = Form(""), then: str = Form("")):
    admin(request)
    from core.chat import routes as chat_routes
    from core.chat.lab_store import Refused

    try:
        chat_routes.lab_store().request_stop(_user_id(), run)
    except Refused as exc:
        return _studio_back(then=then, problem=str(exc))
    return _studio_back(then=then, said="Stop requested. Bertha stops it on its next check-in.")


@router.post(LAB + "/notebooks/backfill")
def studio_lab_notebooks_backfill(request: Request):
    admin(request)
    from core.chat import routes as chat_routes

    updated = chat_routes.lab_notebooks().sync_all(_user_id())
    if not updated:
        return _studio_back(said="No completed or failed Lab runs to sync into Research Notebooks yet.")
    return _studio_back(said=f"Synced {len(updated)} Research Notebook{'s' if len(updated) != 1 else ''} from Lab history.")


@router.post(NOW + "/costs/refresh")
def refresh_cloud_costs(request: Request):
    admin(request)
    import time
    from core.cost_monitor import CostCollector, CostStore
    user = _user_id()
    costs = CostStore(_state["db"])
    if time.time() - costs.last_attempt_at(user) >= 3600:
        CostCollector(costs).collect(user)
    return RedirectResponse(NOW, status_code=303)


def _triage_reports():
    """Reports outside the immediately runnable order; one shared source for both reviews."""
    reports = store().reports("active")
    return [r for r in reports if r.get("status") in ("watching", "waiting", "ready_for_review")
            or r.get("blocked_by") or r.get("execution_requirements")]


def _triage_page(request, proposals=None, message=""):
    from . import triage
    reports = _triage_reports()
    lookup = {r["id"]: r for r in store().reports("all")}
    proposals = proposals if proposals is not None else triage.deterministic(reports, lookup)
    return render("studio_triage.html", request, title="Triage held items", proposals=proposals, message=message)


@router.get(NOW + "/triage")
def studio_triage(request: Request):
    admin(request)
    return _triage_page(request)


@router.post(NOW + "/triage/ai")
def studio_triage_ai(request: Request):
    admin(request)
    from core import ai
    from . import triage
    try:
        proposals, usage = triage.ai_review(_triage_reports(), ai.get_provider("studio_triage"))
        message = f"AI review finished with {usage.provider or 'the configured provider'}. Suggestions are unchecked."
    except Exception as exc:
        logging.warning("Studio triage AI review failed: %s", type(exc).__name__)
        proposals, message = None, "AI review was unavailable. The $0 pre-checks are still shown."
    return _triage_page(request, proposals=proposals, message=message)


@router.post(NOW + "/triage/apply")
async def studio_triage_apply(request: Request):
    admin(request)
    from . import triage
    form = await request.form()
    selected = {int(value) for value in form.getlist("selected") if str(value).isdigit()}
    applied = []
    for report_id in selected:
        report = store().report(report_id)
        action = str(form.get(f"action-{report_id}") or "")
        if not report or action not in triage.ACTIONS or action == "keep":
            continue
        if action == "queue":
            remaining = []
            for dependency in report.get("after") or []:
                blocked = store().report(dependency)
                if not blocked or blocked.get("status") not in ("done", "watching"):
                    remaining.append(dependency)
            store().set_order(report_id, after=remaining)
            if report.get("status") not in STARTABLE:
                store().set_status(report_id, "in_progress", "Triage queued this report after clearing finished or Watching dependencies.")
            else:
                store().db.append_app_feedback_report_action(report_id, "triage", "Triage queued this report after clearing finished or Watching dependencies.")
            start_report(report_id)  # existing approval, spending, pause, capacity and provider gates
        elif action == "close":
            store().set_status(report_id, "done", "Triage closed this after Curtis selected the reviewed proposal.")
        elif action == "park":
            store().set_status(report_id, "watching", "Triage parked this as Watching because its runner capabilities are unavailable.")
        applied.append(report_id)
    return _triage_page(request, message=f"Applied {len(applied)} selected proposal{'s' if len(applied) != 1 else ''}.")


def _incidents(user):
    """Retired multi-agent system incidents list (kept empty for Now template compatibility)."""
    return []


def _lanes_status(builds, user):
    """Clean multi-lane status for the Deeter Queue: active/paused state per lane."""
    import time as _time
    from core.chat import lanes as chat_lanes
    now = _time.time()
    running = builds.running(user)
    out = []
    for key in (chat_lanes.CODEX, chat_lanes.CLAUDE, chat_lanes.ANTIGRAVITY, chat_lanes.DEEPSEEK):
        paused_until = builds.provider_paused_until(user, key)
        active = sum(1 for b in running if (b.get("builder_lane") or b.get("model")) == key)
        if key == chat_lanes.CODEX:
            detail = "Online on PC" if builds.codex_alive(user) else "PC worker offline"
            slots = builds.codex_slots_setting(user)
        elif key == chat_lanes.DEEPSEEK:
            detail = "Public repository only" if builds.deepseek_alive(user) else "PC worker offline"
            slots = 1
        elif key == chat_lanes.ANTIGRAVITY:
            detail = "Pulls assigned or unassigned queue items"
            slots = 2
        else:
            detail = "Always on" if builds.always_on(user)["on"] else "Manual start"
            slots = 1
        out.append({
            "key": key,
            "label": chat_lanes.label(key),
            "paused": bool(paused_until and paused_until > now),
            "active": active,
            "slots": slots,
            "detail": detail,
        })
    return out


@router.post(NOW + "/lane-pause")
def studio_lane_pause(request: Request, runner: str = Form(...), action: str = Form("set"),
                      hours: int = Form(12), then: str = Form("")):
    """One-click pause or resume for any lane (claude, codex, antigravity)."""
    import time as _time
    admin(request)
    from core.chat import routes as chat_routes
    user = _user_id()
    builds = chat_routes.builds()
    try:
        if action == "clear":
            builds.change_runner_pause(user, runner, "clear", "manual", "curtis", "Resumed from Queue", "web")
            builds.change_runner_pause(user, runner, "clear", "local", "curtis", "Resumed from Queue", "web")
        else:
            expires = _time.time() + max(1, min(int(hours or 12), 168)) * 3600
            builds.change_runner_pause(user, runner, "set", "manual", "curtis", "Paused from Queue", "web",
                                       expires_at=expires)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=BERTHA if then == "bertha" else NOW, status_code=303)


@router.post(NOW + "/laptop-job")
def studio_laptop_job(request: Request, action: str = Form("take")):
    """Take one job: the laptop checks the queue once, then goes back to standby (Studio #394)."""
    admin(request)
    from core.chat import machine_lanes
    from core.chat import routes as chat_routes
    builds = chat_routes.builds()
    user = _user_id()
    if action == "cancel":
        machine_lanes.cancel(builds, user)
    else:
        ok, message = machine_lanes.take_one(builds, user)
        if not ok:
            raise HTTPException(status_code=409, detail=message)
    return RedirectResponse(url=NOW, status_code=303)


def _machine_lanes(builds, user):
    try:
        from core.chat import machine_lanes
        data = machine_lanes.snapshot(builds, user)
        for computer in data["computers"]:
            for lane in computer["lanes"]:
                lane["status_label"] = machine_lanes.LABELS[lane["status"]]
        return data
    except Exception as exc:  # never hides the rest of Now
        print(f"Warning: the Now screen couldn't load lanes by computer: {exc!r}")
        return None


def _codex_slots(builds, user):
    try:
        return builds.codex_slots_summary(user)
    except Exception as exc:  # never hides the rest of Now
        print(f"Warning: the Now screen couldn't load Codex slots: {exc!r}")
        return None


@router.post(NOW + "/keep-working")
def studio_keep_working(request: Request, on: str = Form("")):
    """The "Keep Claude working" switch (Studio #69). Switching it on starts the next ready thing at once."""
    admin(request)
    from core.chat import routes as chat_routes

    user = _user_id()
    chat_routes.builds().set_setting(user, "keep_working", "1" if on == "1" else "0")
    if on == "1":
        chat_routes.sweep_idle(user)
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/background-runner")
def studio_background_runner(request: Request, runner: str = Form("codex")):
    """Choose which runner every build tries first."""
    admin(request)
    from core.chat import routes as chat_routes

    user = _user_id()
    chat_routes.builds().set_setting(user, "runner_preference", "claude" if runner == "claude" else "codex")
    chat_routes.builds().drain(user)
    chat_routes.sweep_idle(user)
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/claude-weekly-floor")
def studio_claude_weekly_floor(request: Request, floor: int = Form(15)):
    """Compatibility route: the old floor now saves the minimum personal reserve."""
    admin(request)
    from core.chat import routes as chat_routes

    user = _user_id()
    chat_routes.builds().set_claude_minimum_reserve(user, floor)
    chat_routes.builds().drain(user)
    chat_routes.sweep_idle(user)
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/claude-reserve")
def studio_claude_reserve(request: Request, reserve: int = Form(10)):
    admin(request)
    from core.chat import routes as chat_routes
    user = _user_id()
    chat_routes.builds().set_claude_minimum_reserve(user, reserve)
    chat_routes.builds().drain(user)
    chat_routes.sweep_idle(user)
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/codex-slot-policy")
def studio_codex_slot_policy(request: Request, mode: str = Form("strict_pace"), reserve: int = Form(15)):
    admin(request)
    from core.chat import routes as chat_routes
    builds = chat_routes.builds()
    try:
        builds.set_codex_allowance_policy(_user_id(), mode, reserve)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    builds.drain(_user_id())
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/daily-caps")
def studio_daily_caps(request: Request, mode: str = Form(...), codex: int = Form(...),
                      claude: int = Form(...), antigravity: int = Form(...), deepseek: int = Form(...)):
    admin(request)
    from core.chat import build_caps, routes as chat_routes

    try:
        build_caps.save(chat_routes.builds(), _user_id(), mode,
                        dict(codex=codex, claude=claude, antigravity=antigravity, deepseek=deepseek))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/codex-slots")
def studio_codex_slots(request: Request, slots: int = Form(1), then: str = Form("")):
    """How many Codex builds one PC may run at once (Studio #191). Lowering it never stops a running build."""
    admin(request)
    from core.chat import routes as chat_routes

    try:
        chat_routes.builds().set_codex_slots(_user_id(), slots)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=BERTHA if then == "bertha" else NOW, status_code=303)


@router.post(NOW + "/codex-handoff")
def studio_codex_handoff(request: Request, build_id: int = Form(0)):
    """Claude's out: one tap pauses it and queues what it couldn't finish for Codex (or one build, given its ID)."""
    admin(request)
    from core.chat import routes as chat_routes

    try:
        if build_id:
            chat_routes.builds().handoff_after_limit(_user_id(), build_id)
        else:
            chat_routes.builds().handoff_all(_user_id())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/unstick")
def studio_unstick(request: Request):
    """Claude was out: its fast failures stop counting, so Always on picks those things up again."""
    admin(request)
    from core.chat import routes as chat_routes

    chat_routes.builds().forgive_quick_failures(_user_id())
    return RedirectResponse(url=NOW, status_code=303)


@router.post(NOW + "/credits-reminder")
def studio_credits_reminder(request: Request):
    """He has turned usage credits off (or doesn't want the reminder): hide it."""
    admin(request)
    from core.chat import routes as chat_routes

    chat_routes.builds().set_setting(_user_id(), "credits_reminder", "dismissed")
    return RedirectResponse(url=NOW, status_code=303)


@router.get(NOW + "/api")
def studio_now_api(request: Request):
    admin(request)
    return now_list(request)


@router.get(NOW + "/backlog")
def studio_now_backlog(request: Request):
    """The shared backlog and its rolling forecast (Studio #209)."""
    admin(request)
    return now_list(request)["backlog"]


@router.get(NOW + "/timeline")
def studio_now_timeline(request: Request):
    """Seven days of build history; the phone chooses and zooms the visible range."""
    admin(request)
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes

    user, store = _user_id(), chat_routes.builds()
    try:  # every lane's running build shows its pull request while checks run, and older ones get theirs back (#197)
        if user not in _PR_BACKFILLED:
            store.backfill_pull_requests(user)
            _PR_BACKFILLED.add(user)
        store.match_open_pulls(user, chat_builds.open_pull_requests())
        store.sync_github_pulls(user, chat_builds.all_pull_requests())  # GitHub's number and state win (#215)
    except Exception as exc:  # the timeline still shows without them
        print(f"Warning: the timeline couldn't fill pull requests: {exc!r}")
    return store.timeline(user)


_PR_BACKFILLED = set()  # users whose builds were backfilled since this process started (Studio #197)


@router.post(NOW + "/answer")
def studio_now_answer(request: Request, project_id: int = Form(...), answer: str = Form("")):
    """Answer a project's question from the Now screen (the same path as Ask Dieter and assistant_answer)."""
    admin(request)
    from core import now as core_now
    from core.notify import routes as notify_routes

    fn = core_now.source("answer")
    if not fn:
        raise HTTPException(status_code=503, detail="Projects aren't available right now.")
    try:
        fn(notify_routes.store(), project_id, answer)
    except core_now.source("invalid", ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=NOW, status_code=303)


@router.post(BASE + "/start-next")
def studio_start_next(request: Request):
    admin(request)
    start_ready()
    return RedirectResponse(url="/apps/issues/now", status_code=303)


@router.post(BASE + "/queue-all")
def studio_queue_all(request: Request):
    admin(request)
    start_ready(everything=True)
    return RedirectResponse(url="/apps/issues/now", status_code=303)


@router.post(BASE + "/{report_id}/start")
def studio_start(request: Request, report_id: int, then: str = ""):
    admin(request)
    require_report(report_id)
    start_report(report_id, manual=True)  # the page says why when it didn't start (not set up, done, or already working)
    back = {"questions": f"{BASE}/questions", "now": "/apps/issues/now"}.get(then, f"{BASE}/{report_id}")
    return RedirectResponse(url=back, status_code=303)


@router.post(BASE + "/{report_id}/stop-build")
def studio_stop_build(request: Request, report_id: int, then: str = Form(""), build_id: int = Form(0)):
    """Let Curtis stop this report's active build without opening its conversation."""
    admin(request)
    report = require_report(report_id)
    state = claude_state(report)
    build = state.get("build") or {}
    if then == "bertha" and build_id and build_id != build.get("id"):
        return _studio_back(then=then, problem="That build has changed. Refresh and check the slot.")
    if build.get("status") in ("queued", "starting", "working"):
        from core.chat import routes as chat_routes
        chat_routes.builds().stop(build["id"], source="Studio report Stop button")
    return RedirectResponse(url=BERTHA if then == "bertha" else f"{BASE}/{report_id}", status_code=303)


@router.post(BASE + "/{report_id}/project-step")
def studio_project_step(request: Request, report_id: int, operation: List[str] = Form(...),
                        selection: List[str] = Form([]), previous: List[str] = Form([])):
    from core.chat import project_steps, routes as chat_routes

    admin(request)
    require_report(report_id)
    builds = chat_routes.builds()
    if operation == ["start"] and len(previous) == 1 and not selection:
        problem = project_steps.start(builds, report_id, previous[0])
    elif operation == ["link"] and len(selection) == 1 and not previous:
        problem = project_steps.change(builds, report_id, "", selection[0])
    elif operation == ["unlink"] and len(previous) == 1 and not selection:
        problem = project_steps.change(builds, report_id, previous[0], "")
    else:
        problem = project_steps.STALE
    suffix = "?step_problem=" + quote(problem) if problem else ""
    return RedirectResponse(url=f"{BASE}/{report_id}{suffix}", status_code=303)


def _step_panel(report_id):
    from core.chat import project_steps, routes as chat_routes

    builds = chat_routes.builds()
    saved = project_steps.link(builds, report_id)
    uid = _user_id()
    if not saved:
        return {"choices": project_steps.choices(builds, report_id, uid)}
    if saved["user_id"] != uid or not builds._conn().execute(
            "SELECT 1 FROM app_feedback_reports WHERE id=? AND user_id=?", (report_id, uid)).fetchone():
        return {"problem": project_steps.STALE}
    key = saved["step_key"]
    item = project_steps.resolve(builds, report_id, uid, key)
    build = builds._conn().execute(
        "SELECT * FROM dieter_chat_builds WHERE user_id=? AND private_step_id=?",
        (uid, saved["step_id"])).fetchone()
    if build and build["status"] == "queued" and not project_steps.verified(builds, dict(build)):
        return {"key": key, "target": item, "build": build,
                "problem": "This step can no longer start. Check the link and approvals, or stop it in the conversation."}
    return {"key": key, "target": item, "build": build, "problem": "" if item else project_steps.STALE}


@router.get(BASE + "/{report_id}")
def studio_report(request: Request, report_id: int):
    admin(request)
    report = require_report(report_id)
    try:
        claude = claude_state(report)
    except Exception as exc:
        from core import errors

        errors.record("/apps/issues (start now)", exc)
        claude = None
    return render("studio_report.html", request, report=report, claude=claude,
                  step_problem=request.query_params.get("step_problem", "")[:160],
                  step_panel=_step_panel(report_id) if claude else None,
                  build_stops=store().build_stops(report_id, _user_id()),
                  questions=store().questions(report_id), priorities=PRIORITIES,
                  pictures=store().pictures(report_id), regression=store().regression(report_id))


@router.post(BASE + "/{report_id}/lane")
def studio_lane(request: Request, report_id: int, lane: str = Form("")):
    """Assign external cloud work explicitly; blank returns it to normal Claude/Codex scheduling."""
    admin(request)
    require_report(report_id)
    try:
        store().set_builder_lane(report_id, lane)
    except Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)


@router.get(BASE + "/{report_id}/pictures/{picture_id}")
def studio_picture(request: Request, report_id: int, picture_id: int):
    admin(request)
    pic = store().picture(report_id, picture_id)
    if not pic:
        raise HTTPException(status_code=404, detail="Picture not found")
    return Response(content=pic["data"], media_type=pic["content_type"] or "application/octet-stream")


@router.post(BASE + "/{report_id}/order")
def studio_order(request: Request, report_id: int, priority: str = Form(""), after: str = Form(None)):
    admin(request)
    require_report(report_id)
    numbers = None if after is None else re.findall(r"\d+", after)
    try:
        store().set_order(report_id, priority=priority or None, after=numbers)
    except Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)


@router.post(BASE + "/{report_id}/regression")
def studio_regression(request: Request, report_id: int, regression: str = Form(...), caused_by_report: str = Form(""),
                      caused_by_pr: str = Form("")):
    """He sets or corrects whether a report is a regression, and what broke it (Studio #113)."""
    admin(request)
    require_report(report_id)
    report_no, pr_no = (re.findall(r"\d+", value) for value in (caused_by_report, caused_by_pr))
    try:
        store().set_regression(report_id, regression == "1", report_no[0] if report_no else 0,
                               pr_no[0] if pr_no else 0, by="curtis")
    except Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)


@router.post(BASE + "/{report_id}/status")
def studio_status(request: Request, report_id: int, status: str = Form(...), note: str = Form("")):
    admin(request)
    require_report(report_id)
    try:
        store().set_status(report_id, status, note.strip()[:500])
    except Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError:
        raise HTTPException(status_code=400, detail="Unknown status")
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)


@router.post(BASE + "/{report_id}/delete")
def studio_delete(request: Request, report_id: int, confirm: str = Form("")):
    """Soft delete, and only with the word "delete" typed. Logged with who did it; restorable under Deleted."""
    admin(request)
    require_report(report_id)
    if confirm.strip().lower() != "delete":
        raise HTTPException(status_code=400, detail='Type "delete" to confirm.')
    who = _user_fields(request)
    store().delete(report_id, by=who["reporter_email"] or who["reporter_name"])
    logging.getLogger(__name__).warning("Studio report %s deleted (soft) by %s", report_id,
                                        who["reporter_email"] or who["reporter_name"] or "unknown")
    return RedirectResponse(url=BASE, status_code=303)


@router.post(BASE + "/{report_id}/restore")
def studio_restore(request: Request, report_id: int):
    admin(request)
    store().restore(report_id)
    return RedirectResponse(url=f"{BASE}/{report_id}", status_code=303)

