"""The Assistant's pages, in the shared design: To-dos (home), Projects, a project, a project action, Reading.

api.py still owns the project and to-do data; it loads them and calls these render functions. The form posts it
already has (/scheduler/*, /projects/*) do the changes.
"""

import re
from datetime import date, datetime
from pathlib import Path

from fastapi.responses import HTMLResponse
from markupsafe import Markup, escape

from core import ui

from .manifest import APP
from .reading import SHELF, STATUS_LABELS, STATUSES

# core/notify/templates: the For you list, shown on the Board.
_templates = ui.templates(Path(__file__).parent / "templates", Path(__file__).parents[2] / "core" / "notify" / "templates")
REPORT_URL = "/apps/assistant/feedback"

_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)|(https?://[^\s<>\"]+)")


def _linkify(text):
    """Safely render markdown [label](https://...) and bare https:// links inside plain text."""
    raw = str(text or "")
    parts = []
    pos = 0
    for match in _LINK_RE.finditer(raw):
        start, end = match.span()
        if start > pos:
            parts.append(escape(raw[pos:start]))
        if match.group(1) and match.group(2):
            label, url = match.group(1), match.group(2)
        else:
            url = match.group(3)
            trimmed = url.rstrip(".,;:!?")
            extra = url[len(trimmed):]
            url = trimmed
            label = trimmed
            end -= len(extra)
        parts.append(
            Markup('<a href="') + escape(url) + Markup('" target="_blank" rel="noopener noreferrer">')
            + escape(label) + Markup("</a>")
        )
        pos = end
    if pos < len(raw):
        parts.append(escape(raw[pos:]))
    return Markup("").join(parts)


_templates.filters["linkify"] = _linkify

TABS = (
    ("To-dos", "/apps/assistant"),
    ("Board", "/apps/assistant/board"),
    ("Projects", "/apps/assistant/projects"),
    ("Reading", "/apps/assistant/reading"),
)


def render(name, **context):
    context.setdefault("app", APP)
    context.setdefault("tabs", TABS)
    context.setdefault("report_url", REPORT_URL)
    return HTMLResponse(_templates.get_template(name).render(**context))


def todo_view(item, today=None):
    """A to-do for the list: id, title, notes, when ("Overdue · Nov 20", "Today", "Fri, Nov 27"), tone."""
    today = today or date.today()
    when, tone = "", None
    raw = (item.get("scheduled_for") or "")[:10]
    try:
        day = date.fromisoformat(raw) if raw else None
    except ValueError:
        day = None
    if day:
        label = f"{day.strftime('%a')}, {day.strftime('%b')} {day.day}"
        if day < today:
            when, tone = f"Overdue · {label}", "warn"
        elif day == today:
            when, tone = "Today", "info"
        else:
            when = label
    time_label = ""
    if item.get("starts_at") and item.get("ends_at"):
        try:
            start, end = datetime.fromisoformat(item["starts_at"]), datetime.fromisoformat(item["ends_at"])
            time_label = f"{start.strftime('%I:%M %p').lstrip('0')}–{end.strftime('%I:%M %p').lstrip('0')} · {item.get('time_zone') or 'America/Phoenix'}"
        except ValueError: pass
    return {"id": item["id"], "title": item.get("title") or "To-do", "notes": item.get("notes") or "",
            "when": when, "tone": tone, "date": raw, "project": item.get("project_name") or "",
            "done": item.get("status") == "done", "time": time_label, "url": item.get("url") or ""}


def home_page(*, todos, done, projects, reading, calendar=None, calendar_message="", conflict=None, decision_count=0, added=False):
    calendar = calendar or {"connected": False, "label": "Not connected", "needs_attention": False}
    return render("assistant_home.html", title="To-dos", todos=todos, done=done, projects=projects, reading=reading,
                  calendar=calendar, calendar_message=calendar_message, conflict=conflict, decision_count=decision_count, added=added, current="/apps/assistant",
                  page_url="/apps/assistant", today=date.today().isoformat())


def projects_page(*, projects, categories=()):
    return render("assistant_projects.html", title="Projects", projects=projects, categories=categories,
                  current="/apps/assistant/projects",
                  page_url="/apps/assistant/projects")


def project_page(*, project, actions, goals, blockers, notes, todos, photos=(), notebooks=(), done="", error="",
                 home=None, activity=None, prompt=None, time=None, start=None):
    from .projects import CATEGORIES, category, label
    project = dict(project, number=label(project["id"]), category=category(project.get("category")))
    return render("assistant_project.html", title=project["name"], project=project, categories=CATEGORIES,
                  actions=actions, goals=goals,
                  blockers=blockers, notes=notes, todos=todos, photos=list(photos or ()),
                  notebooks=list(notebooks or ()), done=done, error=error,
                  home=home or {"lives_in": "dieter", "label": ""},
                  activity=activity, prompt=prompt, time=time or {}, start=start, current="/apps/assistant/projects",
                  page_url=f"/projects/{project['id']}")


def research_notebook_page(*, project, notebook, notebooks=(), done=""):
    from .projects import label
    project = dict(project, number=label(project["id"]))
    title = notebook["title"] if notebook else f"Research Notebooks · {project['name']}"
    page_url = notebook["url"] if notebook else f"/projects/{project['id']}/notebooks"
    return render("assistant_research_notebook.html", title=title, project=project, notebook=notebook,
                  notebooks=list(notebooks or ()), done=done, current="/apps/assistant/projects",
                  page_url=page_url)


def action_page(*, project, action, steps):
    return render("assistant_action.html", title=action.get("action") or "Action", project=project, action=action,
                  steps=steps, current="/apps/assistant/projects",
                  page_url=f"/projects/{project['id']}/actions/{action['id']}")


def reading_page(*, books, show, suggestions=()):
    groups = {}
    shown = [b for b in books if (b["status"] == show if show else b["status"] in SHELF)]
    for book in shown:
        groups.setdefault(book["author_sort"] or "~", {"author": book["author"] or "Unknown author", "books": []})["books"].append(book)
    counts = {s: sum(1 for b in books if b["status"] == s) for s in STATUSES}
    return render("assistant_reading.html", title="Reading", groups=[groups[k] for k in sorted(groups)],
                  counts=counts, statuses=STATUSES, labels=STATUS_LABELS, show=show,
                  total=sum(1 for b in books if b["status"] in SHELF), suggestions=list(suggestions),
                  reading_now=[b for b in books if b["status"] == "reading"],
                  current="/apps/assistant/reading", page_url="/apps/assistant/reading")


def diligence_reader_page(*, trial, notes, runway, links, calibration, error="", saved=""):
    return render("assistant_diligence_reader.html", title=trial["protocol"].get("title") or trial["nct_id"],
                  trial=trial, p=trial["protocol"], notes=notes, runway=runway, links=links, cal=calibration, error=error,
                  saved=saved, current="/apps/assistant/diligence",
                  page_url=f"/apps/assistant/diligence/{trial['nct_id']}")


def diligence_memo_page(*, trial, memo):
    return render("assistant_diligence_memo.html", title=f"Memo {trial['nct_id']}", trial=trial, memo=memo,
                  current="/apps/assistant/diligence",
                  page_url=f"/apps/assistant/diligence/{trial['nct_id']}/memo")


def diligence_page(*, trials, summary, starters, query="", error=""):
    return render("assistant_diligence.html", title="CNS Diligence", trials=trials, summary=summary,
                  starters=starters, query=query, error=error, current="/apps/assistant/diligence",
                  page_url="/apps/assistant/diligence")


def bookstore_page(*, checklist):
    return render("assistant_bookstore.html", title="At the bookstore", checklist=checklist,
                  checked=sum(1 for g in checklist if g["checked"]), current="/apps/assistant/reading",
                  page_url="/apps/assistant/reading/bookstore")


def repos_page(*, tokens, new_token="", error=""):
    return render("assistant_repos.html", title="Tracked repos", tokens=tokens, new_token=new_token, error=error,
                  current="/apps/assistant/projects", page_url="/apps/assistant/repos")
