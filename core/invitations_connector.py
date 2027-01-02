"""Members invites from a chat (Studio #198): invite, list and cancel, the same way the Members page does.

Admin only. The tools use the Members page's own store (core/invitations.py), so an invite made here shows on
/admin/members exactly like one made there, with the same single-use join link. Dieter doesn't email invites: the
page shows the link for the admin to send, and so does this tool. A Trainer invite still waits on the Strava
athlete limit in the launch checklist (core/launch_checklist.py), and the answer says so.
"""

from core.connector.tools import Tool, ToolError, ToolSet, site_url
from core.invitations import APPS, Invitations, normalize_email
from core.launch_checklist import LaunchChecklist
from database import get_current_user_id

_state = {"db": None}

STATUSES = ("pending", "accepted", "expired", "revoked")

STRAVA_LIMIT_NOTE = (
    "Strava isn't confirmed for a second athlete yet (the Strava app starts at one athlete, and the launch "
    "checklist's \"Current athlete capacity confirmed\" isn't ticked), so they can't connect Strava yet. "
    "COROS works, or they can wait until Strava capacity is raised and ticked on the Members page.")


def configure(db):
    _state["db"] = db


def _admin():
    db, user_id = _state["db"], get_current_user_id()
    if db is None:
        raise ToolError("Members invites aren't set up on this server.")
    user = db.get_user_by_id(user_id) if user_id else None
    if not user or dict(user).get("role") != "admin":
        raise ToolError("Members invites are for Dieter's admin only.")
    return db, dict(user)


def _app(value):
    app = str(value or "").strip().lower()
    if app not in APPS:
        raise ToolError("app is kitchen or trainer.")
    return app


def _unchecked(db, groups):
    return [item["label"] for item in LaunchChecklist(db).list()
            if item["group"] in groups and not item["checked_at"]]


def strava_ready(db):
    return not _unchecked(db, ("strava",))


def _summary(item):
    return {"id": item["id"], "app": item["app"], "email": item["normalized_email"],
            "name": item["display_name"], "status": item["status"],
            "created_at": item["created_at"], "expires_at": item["expires_at"],
            "accepted_at": item.get("accepted_at") or ""}


def invite(args):
    db, admin = _admin()
    app = _app(args.get("app"))
    email = normalize_email(args.get("email"))
    if "@" not in email or "." not in email.split("@")[-1]:
        raise ToolError("Give the email address he named.")
    name = " ".join(str(args.get("name") or "").split()) or email.split("@")[0]
    store = Invitations(db)
    replaced = [item for item in store.list()["invitations"]
                if item["app"] == app and item["normalized_email"] == email and item["status"] == "pending"]
    active = [m for m in store.list()["memberships"]
              if m["app"] == app and m["normalized_email"] == email and m["status"] == "active"]
    if active:
        raise ToolError(f"{email} already has {app.title()} access. Nothing was sent.")
    try:
        made = store.create(app, email, name, admin["id"])
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    notes = []
    if replaced:
        notes.append("Their earlier pending invite was cancelled; only this new link works.")
    open_checks = _unchecked(db, ("general",))
    if open_checks:
        notes.append("Launch checklist items not ticked yet: " + "; ".join(open_checks) + ".")
    if app == "trainer":
        if not strava_ready(db):
            notes.append(STRAVA_LIMIT_NOTE)
        if _unchecked(db, ("providers",)):
            notes.append("\"Provider documentation rechecked before first Trainer invite\" isn't ticked yet.")
    return {
        "invited": True, "id": made["id"], "app": app, "email": email, "name": made["display_name"],
        "link": site_url(f"/join/{made['token']}"),
        "expires_in_days": 7,
        "strava_ready": strava_ready(db) if app == "trainer" else None,
        "notes": notes,
        "message": ("Invite made, the same as on the Members page. Dieter doesn't email it: send them this link "
                    "(single use, for that email only, good for 7 days). It's also listed on the Members page."),
    }


def list_invites(args):
    db, _ = _admin()
    wanted = str(args.get("status") or "").strip().lower()
    if wanted and wanted not in STATUSES:
        raise ToolError("status is pending, accepted, expired or revoked.")
    app = _app(args["app"]) if args.get("app") else ""
    items = [_summary(item) for item in Invitations(db).list()["invitations"] if item["app"] in APPS]
    items = [i for i in items if (not wanted or i["status"] == wanted) and (not app or i["app"] == app)]
    counts = {status: sum(1 for i in items if i["status"] == status) for status in STATUSES}
    return {"invites": items[:50], "counts": counts,
            "note": "Links aren't shown again after an invite is made; cancel and invite again for a new one."}


def cancel(args):
    db, _ = _admin()
    store = Invitations(db)
    invites = [item for item in store.list()["invitations"] if item["app"] in APPS]
    if args.get("id") not in (None, ""):
        try:
            wanted = int(args["id"])
        except (TypeError, ValueError):
            raise ToolError("id is the invite's number from members_list_invites.") from None
        matches = [i for i in invites if i["id"] == wanted]
    else:
        email = normalize_email(args.get("email"))
        if not email:
            raise ToolError("Give the invite's id, or the email (and app) it was sent to.")
        app = _app(args["app"]) if args.get("app") else ""
        matches = [i for i in invites if i["normalized_email"] == email and i["status"] == "pending"
                   and (not app or i["app"] == app)]
        if len(matches) > 1:
            raise ToolError("That email has a pending invite for both apps: say which app.")
    if not matches:
        raise ToolError("No such invite.")
    item = matches[0]
    if item["status"] != "pending":
        raise ToolError(f"That invite is {item['status']}, so there's nothing to cancel.")
    store.revoke(item["id"])
    return {"cancelled": True, "invite": _summary(item) | {"status": "revoked"},
            "message": "Cancelled: the link no longer works. It shows as Revoked on the Members page."}


def tools():
    return ToolSet("members", [
        Tool("members_invite", "Invite someone to Kitchen or Trainer",
             "Make a Members invite for one person, exactly as the Members page does, and get their join link "
             "to send them. Only when he named this person and email in his own message and asked for the "
             "invite: never invite anyone he didn't name. Dieter doesn't email the link; hand it to him to send. "
             "Trainer invites also say whether the new person can connect Strava yet.",
             invite, {"app": {"type": "string", "enum": sorted(APPS)},
                      "email": {"type": "string"},
                      "name": {"type": "string", "description": "Their name as he gave it (optional)."}},
             ("app", "email")),
        Tool("members_list_invites", "List Members invites",
             "The Kitchen and Trainer invites: who, which app, and whether each is pending, accepted, expired "
             "or revoked. Filter by status or app.",
             list_invites, {"status": {"type": "string", "enum": list(STATUSES)},
                            "app": {"type": "string", "enum": sorted(APPS)}}),
        Tool("members_cancel_invite", "Cancel a pending invite",
             "Cancel a pending Members invite when he asks, by its id or by the email (and app) it went to. "
             "Its link stops working at once.",
             cancel, {"id": {"type": "integer"},
                      "email": {"type": "string"},
                      "app": {"type": "string", "enum": sorted(APPS)}}),
    ])
