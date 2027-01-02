"""Dieter's chat, for any app: Claude with Dieter's persona, every app's tools, page opening and proposals.

An app joins by handing over (see docs/connector.md):
- its ToolSet (apps/<app>/connector.py) and a few lines of CHAT_NOTES on how to use it;
- its pages (apps/<app>/nav.py), which Dieter can open and also uses to say which page the person is on;
- for changes that wait for an OK (core/connector/proposals.py): a saver per proposal kind and a pending() list.

answer() returns {"reply": str, "do": [actions]} where the actions are what core/ui/static/dieter-actions.js
carries out: navigate to a page, show a proposal card, reload.
"""

import contextvars
from dataclasses import dataclass, field
import re
from typing import Callable

from core import ask_labels, persona
from core.model_markdown import sanitize

from . import agent
from .pages import open_page_tool
from .proposals import is_card, said_save
from .tools import ToolError

# What the person said, while their message is being answered: a tool that makes a proposal records it with the change.
REQUEST = contextvars.ContextVar("dieter_chat_request", default="")

PERSONA = persona.load().render()  # his settings: core/persona/profiles/curtis.json

# Asked for something no tool can do: say so kindly and log it (a Studio report) instead of pretending or dropping it.
# Any app's chat can use these (Thanksgiving's brain.py does too).
LOG_TOOL = {"name": "log_for_later",
            "description": "Log something they asked for that you can't do with your tools, so it gets reviewed "
                           "later. One short line on what they wanted.",
            "input_schema": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}
LOG_NOTE = """Things you can't do: only when the user's own message explicitly asks for a feature or action none of your
tools can do (a change no tool makes, a new feature, something about how the site itself works), don't pretend and don't
just refuse. Call log_for_later with one short line on what they wanted, then tell them kindly that you can't do that
yet and you've logged it to review later. Don't log questions you answered, things you did, automated questions Dieter
opened itself, or clarification replies like "What?"."""

OPENED_QUESTION_NOTE = (
    "Dieter opened this conversation with the automated question above (from a notification or check-in) — "
    "the user did NOT ask that question. If the user asks what it means (e.g. \"What?\", \"Huh?\", \"Explain\"), "
    "read the current page's record first using your read-only tools and explain in plain English what the question is "
    "about, why it was asked, and what options they have. Never mistake Dieter's opening question for a request from "
    "the user, and never call log_for_later unless the user's own latest message explicitly asks for an unsupported action."
)

_CLARIFICATION_RE = re.compile(
    r"^(?:\?+|what|wait\s+what|huh|wdym|explain|context|confused|"
    r"what(?:'s|\s+is|\s+does|\s+do)\s+(?:this|that|it|you\s+mean|going\s+on|this\s+mean|that\s+mean)|"
    r"what\s+are\s+you\s+talking\s+about)[\s?!.]*$",
    re.IGNORECASE,
)


def _is_clarification_reply(text):
    cleaned = " ".join(str(text or "").split())
    return bool(cleaned) and bool(_CLARIFICATION_RE.match(cleaned))


# Applies to every Ask Dieter surface. App notes can be more specific, but routine tool-backed work should not
# turn into a recap or coaching monologue. This costs no additional model call: it is part of the existing prompt.
TRANSACTION_NOTE = """Keep transactional replies short, casual, and actionable. After saving or recording something,
acknowledge only what was actually saved, normally in one short sentence and occasionally two. Don't repeat their
whole message, add unsolicited advice, or ask again for information they already supplied. If a material field is
truly missing or ambiguous, ask exactly one concise question; otherwise ask none. Preserve material uncertainty,
safety warnings, and confirmation or approval requirements. When they explicitly ask for analysis, explanation,
planning, or coaching, answer usefully at the length the request needs."""

HISTORY_NOTE = """Conversation history from earlier turns shows only the text exchanged, not the tool calls or tool
outputs that produced it. Do not assume an earlier assistant reply guessed or skipped looking up records, and never
retract numbers from a previous turn unless you re-check the tools and find an actual discrepancy."""


# The Chat page (core/chat): room to think. Added after the persona, so it wins over its short-reply rules.
ROOM_NOTE = """On the Chat page (not the pop-up): this is a full conversation he'll scroll and come back to, not
read aloud. Answer at whatever length the question needs and no longer: lead with the answer, then the detail.
Simple markdown is fine and shown formatted: short paragraphs, "- " lists, numbered steps, **bold**, [links](url),
`code`. No tables. When he's thinking something through, think it through with him: say what you'd do and why,
point out what he might be missing, and disagree when you do."""


def log_reply(text):
    """The tool's answer to Claude."""
    return "Logged for later review. Tell them kindly you can't do that yet and that you've logged it."


SAVE_TOOL = {"name": "save_change",
             "description": "Save a change waiting for an OK (listed under 'Waiting for their OK'). Only when the "
                            "person's latest message plainly says to save it.",
             "input_schema": {"type": "object", "properties": {"proposal_id": {"type": "string"}},
                              "required": ["proposal_id"]}}


@dataclass
class ChatSetup:
    """Everything one site's chat can do. Build it once; answer() is called per message."""
    toolsets: list  # ToolSet / RemoteToolSet
    page_lists: list  # [nav.PAGES, ...]
    notes: list = field(default_factory=list)  # each app's CHAT_NOTES
    savers: dict = field(default_factory=dict)  # proposal kind -> save(proposal_id) -> card
    pending: Callable[[], list] = lambda: []  # cards waiting for an OK (this person's)
    offer: Callable[[dict], bool] = lambda schema: True  # which tools (schemas) this chat offers
    log_for_later: Callable = None  # (summary, what they said, page_url) -> None: files it for review (LOG_TOOL)
    memory: Callable[[], str] = None  # the signed-in person's notes (core/memory) for the context, "" if none
    persona: str = PERSONA
    model: str | Callable[[], str] | None = None  # optional per-lane Claude model (e.g., Haiku for pilot accounts)
    feature_key: str = "kitchen_chat"

    def pages(self):
        return {p.name: p for pages in self.page_lists for p in pages}

    def where(self, page_url, page_title=""):
        """Which page the person is on, as Dieter's page names and params where it's one of them."""
        path = (page_url or "").split("#")[0].split("?")[0]
        for page in self.pages().values():
            params = page.match(path)
            if params is not None:
                shown = ", ".join(f"{k}={v}" for k, v in params.items())
                return f"{page.name} ({page.title}{': ' + shown if shown else ''}), titled {page_title!r}"
        return f"{path or '/'} titled {page_title!r}"


def _schemas(setup):
    schemas = []
    for toolset in setup.toolsets:
        try:
            schemas += [s for s in toolset.list() if setup.offer(s)]
        except Exception as exc:
            print(f"Warning: {getattr(toolset, 'prefix', 'some')} tools unavailable: {exc}")
    return schemas


def _system(setup, room=False, more=()):
    notes = ([TRANSACTION_NOTE, HISTORY_NOTE] + list(setup.notes)
             + ([LOG_NOTE] if setup.log_for_later else []) + ([ROOM_NOTE] if room else []) + list(more))
    return agent.cached_system(setup.persona + "".join("\n\n" + n.strip() for n in notes if n))


def _tools(setup, schemas):
    open_page = open_page_tool(setup.page_lists, on_open=lambda url, page: "")
    return (agent.api_tools(schemas + [open_page.schema()]) + ([SAVE_TOOL] if setup.savers else [])
            + ([LOG_TOOL] if setup.log_for_later else []))


def prime(setup, model=None):
    """When the chat opens: have Claude read and cache the instructions and tools, so the first answer is quick."""
    chosen_model = model or (setup.model() if callable(setup.model) else setup.model)
    agent.prime(_system(setup), _tools(setup, _schemas(setup)), model=chosen_model)


def answer(setup, text, history=(), page_url="", page_title="", model_call=None, room=False, extra=None,
           max_rounds=6, max_tokens=None, model=None, feature_key=None):
    """room: the Chat page (more history, longer formatted answers); otherwise the Ask Dieter sheet.
    extra: {"tools": [schemas], "notes": [text], "call": {name: fn(args)}}, tools for this page only."""
    extra = extra or {}
    keep, each, reply_chars = (30, 8000, 12000) if room else (8, 2000, 1200)
    text = str(text or "").strip()[:4000 if room else 1000]
    state = {"do": [], "mutated": False}
    calls = []

    def opened(url, page):
        state["do"] = [a for a in state["do"] if a.get("type") != "navigate"]
        state["do"].append({"type": "navigate", "url": url, "title": page.title})  # one page per answer: the last
        return f"Opening {page.title} on their screen now."

    open_page = open_page_tool(setup.page_lists, on_open=opened)
    schemas = _schemas(setup)
    names = {s["name"] for s in schemas}
    tools = _tools(setup, schemas) + list(extra.get("tools") or [])
    # Isolated turns (including pilots) must reject unsolicited calls even if a
    # model ignores the list of tools it was offered.
    if "dispatch" in extra:
        tools = extra["tools"]
    pending = []
    try:
        pending = list(setup.pending() or [])
    except Exception as exc:
        print(f"Warning: pending proposals unavailable: {exc}")

    kept = [h for h in list(history)[-keep:]
            if isinstance(h, dict) and h.get("role") in ("user", "assistant") and str(h.get("content") or "").strip()]
    opened_question = bool(kept and kept[0]["role"] == "assistant" and kept[0].get("opened"))

    def call_tool(name, args):
        # Count every attempt, including failed reads, writes and UI actions.
        # Only successful connector reads can replace their placeholder.
        calls.append(None)
        if "dispatch" in extra:
            return extra["dispatch"](name, args)
        if name in (extra.get("call") or {}):
            out = extra["call"][name](args)
            state["mutated"] = True
            return out
        if name == open_page.name:
            return open_page.handler(args)
        if name == "save_change":
            if not said_save(text):
                raise ToolError("Not saved: they haven't plainly said to save it. Ask them to tap Save on the card "
                                "or say \"save it\".")
            proposal_id = str(args.get("proposal_id") or "")
            card = next((c for c in pending if c.get("id") == proposal_id), None)
            saver = setup.savers.get(card.get("kind")) if card else None
            if not saver:
                raise ToolError("That change isn't waiting any more.")
            saved = saver(proposal_id)
            state["mutated"] = True
            state["do"] = [a for a in state["do"] if a.get("type") != "reload"] + [
                {"type": "decided", "id": proposal_id, "status": "saved"}, {"type": "reload"}]
            return {"saved": True, "title": saved.get("title", "")}
        if name == "log_for_later" and setup.log_for_later:
            if opened_question and _is_clarification_reply(text):
                raise ToolError(
                    "Not logged: the user is asking for clarification about Dieter's opening question, not requesting "
                    "an unsupported action. Read the current page's context with your read tools and explain plainly."
                )
            setup.log_for_later(str(args.get("summary") or "").strip()[:200] or text[:200], text, page_url)
            state["mutated"] = True
            return log_reply(text)
        if name not in names:
            raise ToolError(f"There's no tool called {name}.")
        toolset = next(t for t in setup.toolsets if t.owns(name))
        tool = toolset.tools.get(name)
        out = toolset.call(name, args)
        if getattr(tool, "read_only", False) and not tool.destructive:
            calls[-1] = {"tool": name, "args": args}
        if not getattr(tool, "read_only", False):
            state["mutated"] = True
        if is_card(out):
            state["do"] = [a for a in state["do"] if a.get("type") != "proposal"] + [{"type": "proposal", "card": out}]
            here = (page_url or "").split("#")[0]
            if out.get("open_url") and out["open_url"] != here and not any(a["type"] == "navigate" for a in state["do"]):
                state["do"].append({"type": "navigate", "url": out["open_url"], "title": out.get("title", "")})
        return out

    system = _system(setup, room, extra.get("notes") or ())
    messages = [{"role": h["role"], "content": str(h["content"])[:each]} for h in kept]
    if opened_question:
        # Dieter started this conversation (a check-in it asked, core/shell/dock.html ?dieter_asks=): keep its
        # question; the API wants a user turn first.
        messages.insert(0, {"role": "user", "content": "(Dieter opened the conversation with an automated question.)"})
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    while messages and messages[-1]["role"] == "user":  # an unanswered message (e.g. it failed): drop it
        messages.pop()
    context = f"They're looking at: {setup.where(page_url, page_title)}."
    if opened_question:
        context += "\n" + OPENED_QUESTION_NOTE
    if pending:
        context += "\nWaiting for their OK: " + "; ".join(f"{c['title']} (proposal_id {c['id']})" for c in pending[:5])
    if setup.memory:
        try:
            remembered = setup.memory() or ""
        except Exception as exc:  # memory must never break a chat
            print(f"Warning: memory unavailable: {exc!r}")
            remembered = ""
        if remembered:
            context += "\n\n" + remembered  # after the cached instructions, so the cache still works
    messages.append({"role": "user", "content": f"{context}\n\n---\nThey say: {text}"})
    chosen_model = model or (setup.model() if callable(setup.model) else setup.model)
    chosen_feature = feature_key or setup.feature_key
    token = REQUEST.set(text)
    try:
        reply = agent.run(system, messages, tools, call_tool, effort="medium" if room else "low",
                          max_rounds=max_rounds, model_call=model_call, max_tokens=max_tokens,
                          model=chosen_model, feature_key=chosen_feature)
    finally:
        REQUEST.reset(token)
    return {"reply": sanitize(reply or "Done.")[:reply_chars], "do": state["do"], "mutated": state["mutated"],
            "tool_calls": ask_labels.sanitize(calls, setup.toolsets)}
