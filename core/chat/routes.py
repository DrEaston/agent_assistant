"""The Chat page (/chat, docs/chat_plan.md): Ask Dieter with room. Saved conversations, longer formatted answers,
the same tools, memory and limits as the Ask Dieter sheet.

api.py hands over what answering needs (configure()): the household's chat setup lives there.
Sending is safe to repeat: the page gives each message an id and resends it after a lost connection (a deploy, a
dropped signal); a message already answered gets the same answer back, one already saved is answered once.
"""

from pathlib import Path

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core import ui

from .store import ChatStore, NotFound

APP = {"id": "chat", "title": "Chat", "nav_label": "Chat", "accent": "today"}
HISTORY = 30  # messages the model sees

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_setup = {"db": None, "answer": None, "allowed": lambda request: True, "private": lambda unlock: False,
          "after": None}


def configure(db, answer, allowed=None, private=None, after=None):
    """answer(text, history, page_url, unlock) -> {"reply", "do"}; allowed(request) -> bool (household only);
    private(unlock) -> bool (restricted memories unlocked); after(said, reply, page_url, private) logs the exchange
    for the memory pass."""
    _setup.update(db=db, answer=answer)
    if allowed:
        _setup["allowed"] = allowed
    if private:
        _setup["private"] = private
    if after:
        _setup["after"] = after


def store():
    return ChatStore(_setup["db"])


def _render(template, request, **context):
    context.setdefault("app", APP)
    context.setdefault("page_url", str(request.url.path))
    return HTMLResponse(_templates.get_template(template).render(**context))


def _blocked(request):
    if _setup["allowed"](request):
        return None
    return RedirectResponse("/apps/trainer", status_code=303)


def _log(where, exc):
    from core import errors

    errors.record(where, exc)


@router.get("/chat")
def chat_home(request: Request):
    if (no := _blocked(request)):
        return no
    try:
        chats = store().chats()
    except Exception as exc:
        _log("/chat (list)", exc)
        chats = None
    return _render("chat_home.html", request, chats=chats)


@router.post("/chat/new")
def chat_new(request: Request):
    if (no := _blocked(request)):
        return no
    return RedirectResponse(f"/chat/{store().create()['id']}", status_code=303)


@router.get("/chat/{chat_id}")
def chat_page(chat_id: int, request: Request):
    if (no := _blocked(request)):
        return no
    try:
        chat = store().chat(chat_id)
        messages = store().messages(chat_id)
    except NotFound:
        return RedirectResponse("/chat", status_code=303)
    return _render("chat.html", request, chat=chat, messages=[
        {"role": m["role"], "text": m["text"], "client_id": m["client_id"], "do": m["actions"]} for m in messages])


@router.post("/chat/{chat_id}/delete")
def chat_delete(chat_id: int, request: Request):
    if (no := _blocked(request)):
        return no
    try:
        store().delete(chat_id)
    except NotFound:
        pass
    return RedirectResponse("/chat", status_code=303)


@router.post("/chat/api/from-sheet")
def chat_from_sheet(request: Request, body: dict = Body(...)):
    """Ask Dieter's "Open as a chat": a new conversation holding what's in the sheet."""
    if not _setup["allowed"](request):
        return JSONResponse({"error": "Not available here."}, status_code=403)
    chats = store()
    chat = chats.create()
    for m in list(body.get("messages") or [])[-HISTORY:]:
        role = {"me": "user", "user": "user", "dieter": "assistant", "assistant": "assistant"}.get(m.get("role"))
        text = str(m.get("text") or "").strip()
        if role and text:
            chats.add(chat["id"], role, text, private=bool(body.get("private")))
    return {"url": f"/chat/{chat['id']}"}


@router.post("/chat/api/{chat_id}/send")
def chat_send(chat_id: int, request: Request, body: dict = Body(...)):
    if not _setup["allowed"](request):
        return JSONResponse({"error": "Not available here."}, status_code=403)
    text = str(body.get("text") or "").strip()[:4000]
    client_id = str(body.get("client_id") or "")[:64]
    unlock = str(body.get("memory_unlock") or "")
    if not text:
        return JSONResponse({"error": "Say something first."}, status_code=400)
    chats = store()
    try:
        chats.chat(chat_id)
        done = chats.answered(chat_id, client_id)
    except NotFound:
        return JSONResponse({"error": "That conversation isn't here any more."}, status_code=404)
    if done and done["reply"] is not None:
        return {"reply": done["reply"], "do": done["do"]}
    private = bool(_setup["private"](unlock))
    if not done:
        chats.add(chat_id, "user", text, private=private, client_id=client_id)
    earlier = [m for m in chats.messages(chat_id) if m["role"] in ("user", "assistant")]
    if earlier and earlier[-1]["role"] == "user":
        earlier = earlier[:-1]  # this message: answer() adds it
    history = [{"role": m["role"], "content": m["text"]} for m in earlier[-HISTORY:]]
    page_url = f"/chat/{chat_id}"
    try:
        result = _setup["answer"](text, history, page_url, unlock)
    except Exception as exc:
        _log("/chat (answer)", exc)
        return JSONResponse({"error": "Sorry, I lost my train of thought. Try sending that again."}, status_code=502)
    reply = str(result.get("reply") or "Done.")
    do = [a for a in result.get("do") or [] if isinstance(a, dict)]
    kept = [a for a in do if a.get("type") in ("navigate", "proposal")]
    chats.add(chat_id, "assistant", reply, private=private, actions=kept)
    if _setup["after"]:
        try:
            _setup["after"](text, reply, page_url, private)
        except Exception as exc:
            _log("/chat (log)", exc)
    return {"reply": reply, "do": do}
