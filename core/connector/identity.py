"""Authenticated agent identities shared by connector tools.

Tool arguments describe which role an agent is using, but the OAuth client decides
which roles it is allowed to use.  Keeping that boundary here prevents individual
tools from giving a new connector client slightly different powers.
"""

from core.connector.tools import ToolError, connector_app

ROLES = ("chatgpt", "claude", "codex", "duet", "gemini")
CLIENT_ROLES = {
    "ChatGPT": ("chatgpt",),
    "Claude": ("claude", "duet"),
    "Codex worker": ("codex",),
    "Antigravity": ("gemini",),
}
PROVIDERS = {
    "chatgpt": "openai", "codex": "openai",
    "claude": "anthropic", "duet": "anthropic",
    "gemini": "google",
}
LABELS = {
    "chatgpt": "ChatGPT", "claude": "Claude", "codex": "Codex",
    "duet": "Claude Duet", "gemini": "Antigravity (Gemini)",
}


def allowed_roles(app=None):
    return CLIENT_ROLES.get(connector_app.get() if app is None else str(app or ""), ())


def acting_role(args, name="role"):
    """Return the authenticated role, refusing a missing, unknown or forged role."""
    allowed = allowed_roles()
    if not allowed:
        raise ToolError("This sign-in can't act as an agent role (ChatGPT, Claude, Codex, Duet or Antigravity only).")
    role = str(args.get(name) or "").strip().lower() or (allowed[0] if len(allowed) == 1 else "")
    if not role:
        raise ToolError(f"Say which role you act as: {', '.join(allowed)}.")
    if role not in allowed:
        raise ToolError(f"This sign-in can act only as {' or '.join(allowed)}, not {role}.")
    return role


def attributed_role(args, name="assistant", legacy_default=""):
    """Role for an attributed proposal, checked against the sign-in when there is one.

    Direct in-process callers have no connector identity, so their existing explicit
    values and defaults remain compatible. Connector calls cannot forge a source.
    """
    allowed = allowed_roles()
    supplied = str(args.get(name) or "").strip().lower()
    if allowed:
        role = supplied or (allowed[0] if len(allowed) == 1 else "")
        if not role:
            raise ToolError(f"Say which role you act as: {', '.join(allowed)}.")
        if role not in allowed:
            raise ToolError(f"This sign-in can act only as {' or '.join(allowed)}, not {role}.")
        return role
    return supplied or legacy_default
