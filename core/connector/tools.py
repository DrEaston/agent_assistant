"""Tools Claude can call through Dieter's connector, grouped into one ToolSet per app."""

import contextvars
import os
from dataclasses import dataclass, field
from typing import Callable

from fastapi import Body
from fastapi.responses import JSONResponse

from core import internal


# Which connector client this call came from ("ChatGPT", "Claude", "Codex worker"; "" for Dieter's own chat): set by
# api.connector_run_as from the sign-in, read by tools that act as an agent role (core/coordination/connector.py).
connector_app = contextvars.ContextVar("dieter_connector_app", default="")


class ToolError(Exception):
    """Something Claude should know about (not found, bad input). The message becomes the tool's answer."""


def site_url(path):
    """A full link to a Dieter page, for Claude to hand to the person."""
    path = str(path or "")
    if path.startswith(("http://", "https://")):
        return path
    if not path.startswith("/"):
        path = "/" + path if path else ""
    return (os.getenv("DIETER_PUBLIC_URL") or "https://askdieter.ai").rstrip("/") + path


def text_list(value, what, limit=100):
    """A list of non-empty strings from a tool argument (a single string is accepted too)."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ToolError(f"{what} should be a list.")
    out = [" ".join(str(v).split())[:200] for v in value if str(v).strip()]
    if not out:
        raise ToolError(f"{what} is empty.")
    return out[:limit]


def whole_number(value, what):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{what} should be a number.") from None


STRINGS = {"type": "array", "items": {"type": "string"}}


CLAUDE_ONLY = "dieter/claudeOnly"  # in a tool's _meta: shown to Claude sign-ins, not ChatGPT's


@dataclass
class Tool:
    name: str  # "<app>_<verb>_<thing>", e.g. kitchen_add_items
    title: str
    description: str
    handler: Callable[[dict], object]  # (arguments) -> anything JSON can hold; runs as the signed-in user
    params: dict = field(default_factory=dict)  # JSON Schema "properties"
    required: tuple = ()
    read_only: bool = False
    destructive: bool = False
    meta: dict = field(default_factory=dict)  # the tool's _meta, e.g. {"openai/fileParams": ["image"]} for ChatGPT
    claude_only: bool = False  # left out of ChatGPT's list (tools/list, dieter_find_tools, dieter_use_tool)

    def schema(self):
        annotations = {"title": self.title, "readOnlyHint": self.read_only, "openWorldHint": False}
        if not self.read_only:
            annotations["destructiveHint"] = self.destructive
        schema = {"name": self.name, "title": self.title, "description": self.description,
                  "inputSchema": {"type": "object", "properties": self.params, "required": list(self.required)},
                  "annotations": annotations}
        meta = dict(self.meta)
        if self.claude_only:
            meta[CLAUDE_ONLY] = True
        if meta:
            schema["_meta"] = meta
        return schema


IMAGES = "_images"  # a tool result dict may carry [{"data": base64, "mimeType": ...}] here to show pictures


class ToolSet:
    """One app's tools. Every name starts with `prefix` + "_", so the server knows which set to ask."""

    def __init__(self, prefix, tools):
        self.prefix = prefix
        self.tools = {t.name: t for t in tools}
        for name in self.tools:
            if not name.startswith(prefix + "_"):
                raise ValueError(f"{name} should start with {prefix}_")

    def owns(self, name):
        return name.startswith(self.prefix + "_")

    def list(self, user=None):
        return [t.schema() for t in self.tools.values()]

    def call(self, name, arguments, user=None):
        tool = self.tools.get(name)
        if not tool:
            raise ToolError(f"There's no tool called {name}.")
        return tool.handler(dict(arguments or {}))


class RemoteToolSet:
    """The ToolSet of an app that runs as its own service, reached with signed calls (core/internal.py)."""

    LIST_SECONDS = 600  # tool lists change only when the other service is deployed

    def __init__(self, prefix, base_url, path, call=None):
        self.prefix, self.base_url, self.path = prefix, base_url, path
        self._call = call or internal.call
        self._listed = (0, None)

    def owns(self, name):
        return name.startswith(self.prefix + "_")

    def list(self, user=None):
        import time

        listed_at, tools = self._listed
        if tools is not None and time.time() - listed_at < self.LIST_SECONDS:
            return tools
        user = user or internal.current_user.get()
        try:
            tools = self._call(self.base_url, "GET", self.path, user, timeout=10)["tools"]
            self._listed = (time.time(), tools)
            return tools
        except Exception as exc:
            print(f"Warning: {self.prefix} tools unavailable: {exc}")
            return []

    def call(self, name, arguments, user=None):
        user = user or internal.current_user.get()
        try:
            data = self._call(self.base_url, "POST", f"{self.path}/{name}", user, {"arguments": arguments or {}},
                              timeout=60)
        except Exception as exc:  # an HTTP status error from httpx (or httpx2): the service's own message
            if getattr(getattr(exc, "response", None), "status_code", None) is None:
                raise
            try:
                detail = exc.response.json().get("error")
            except ValueError:
                detail = None
            raise ToolError(detail or f"{self.prefix} couldn't do that ({exc.response.status_code}).") from exc
        return data.get("result")


def serve_tools(router, path, toolset):
    """Expose `toolset` on an app service's router: GET path lists the tools, POST path/{name} runs one.
    The service's own middleware has already checked the signed user."""

    @router.get(path)
    def list_tools():
        return {"tools": toolset.list()}

    @router.post(path + "/{name}")
    def call_tool(name: str, payload: dict = Body(default={})):
        try:
            return {"result": toolset.call(name, payload.get("arguments") or {})}
        except ToolError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)


def whole_minutes(value):
    """Claude's estimate of how long he needs: a whole number of minutes from 1 to 240, or None (use the default)."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    return minutes if 1 <= minutes <= 240 else None
