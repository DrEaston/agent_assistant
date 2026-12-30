"""Dieter design system: one stylesheet, shared Jinja macros, and the template setup apps use."""

import hashlib
import os
from functools import lru_cache
from contextvars import ContextVar
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

UI_DIR = Path(__file__).parent
STATIC_DIR = UI_DIR / "static"
SHELL_DIR = UI_DIR.parent / "shell"
STATIC_URL = "/static/ui"


@lru_cache(maxsize=64)
def asset_url(name):
    """A shared static file's address with a content hash, so browsers pick up changes (e.g. dieter-actions.js)."""
    digest = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
    return f"{STATIC_URL}/{name}?v={digest}"


def _css_url():
    # The content hash in the URL lets browsers cache the file forever and still pick up changes.
    return asset_url("dieter.css")


def templates(*app_template_dirs):
    """Template environment for an app: its own folders first, then the shell and shared components."""
    env = Environment(
        loader=FileSystemLoader([str(path) for path in app_template_dirs] + [str(SHELL_DIR), str(UI_DIR)]),
        autoescape=select_autoescape(["html"]),
    )
    env.globals["css_url"] = _css_url()
    env.globals["asset_url"] = asset_url
    env.globals["preview_label"] = os.getenv("PREVIEW_LABEL", "")
    env.globals["nav_apps"] = nav_apps
    env.globals["is_pilot_scope"] = is_pilot_scope
    env.globals["admin_navigation"] = admin_navigation.get
    env.globals["deep_model_label"] = deep_model_label
    return env


# The app switcher (core/shell/dock.html): (app id, label, address).
# No Chat or Music tab (Studio #87): Chat is still at /chat ("Open as a chat" in Ask Dieter), Music at /apps/music.
NAV_APPS = (
    ("today", "Today", "/"),
    ("kitchen", "Kitchen", "/apps/recipes"),
    ("assistant", "Assistant", "/apps/assistant"),
    ("trainer", "Trainer", "/apps/trainer"),
    ("academy", "Academy", "/academy"),
    ("issues", "Studio", "/apps/issues"),
)

_VISIBLE_APPS = ContextVar("dieter_visible_apps", default=None)
# Some apps render the shared dock without passing a Request to Jinja.
admin_navigation = ContextVar("dieter_admin_navigation", default=False)


def set_visible_apps(app_ids=None):
    """Limit the shared dock for an app-scoped pilot account during one request."""
    return _VISIBLE_APPS.set(set(app_ids) if app_ids is not None else None)


def reset_visible_apps(token):
    _VISIBLE_APPS.reset(token)


def nav_apps():
    visible = _VISIBLE_APPS.get()
    return NAV_APPS if visible is None else tuple(item for item in NAV_APPS if item[0] in visible)


def is_pilot_scope():
    return _VISIBLE_APPS.get() is not None


def deep_model_label():
    """The name on Ask Deeter's Deep checkbox (core/shell/dock.html), read from the same setting that picks the model."""
    from core.connector import agent

    return agent.deep_model_label()
