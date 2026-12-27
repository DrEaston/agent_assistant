"""Media tools for ChatGPT and Claude (core/connector).

media_save_image takes a file: ChatGPT marks it with `_meta["openai/fileParams"]` and sends {download_url, file_id,
mime_type, file_name}; Dieter downloads it once and stores it as waiting for Curtis's OK. Claude can't pass files to
tools, so Claude Code uploads on the Media page instead. There is deliberately no tool to keep or discard a picture:
only Curtis does that, on /media.
"""

import base64
import io
from urllib.parse import urlsplit

from core.connector.pages import Page
from core.connector.tools import IMAGES, Tool, ToolError, ToolSet, site_url

from . import fetch
from .store import Invalid, MediaStore, WAIT_DAYS

ASSISTANTS = ("chatgpt", "claude")
_state = {"store": None}


def configure(db, blobs):
    _state["store"] = MediaStore(db, blobs)


def store():
    if _state["store"] is None:
        raise ToolError("Media isn't set up on this Dieter.")
    return _state["store"]


def _brief(item):
    out = {"id": item["id"], "title": item["title"], "kind": item["kind"], "status": item["status"], "made_by": item["who"],
           "size": f"{item['width']}x{item['height']} {item['format']}", "transparent": item["has_alpha"],
           "url": site_url(item["page"])}
    for field in ("source", "note"):
        if item.get(field):
            out[field] = item[field]
    return out


def save_image(args, download=fetch.download):
    made_by = str(args.get("assistant") or "").strip().lower()
    if made_by not in ASSISTANTS:
        raise ToolError("assistant should be chatgpt or claude (who is sending this).")
    raw = args.get("image")
    if isinstance(raw, str):
        raise ToolError("The image came as text, not a file, so Dieter can't download it. Attach the image itself "
                        "as `image`; if this app can't, Curtis can upload it on the project page or /media.")
    url = str((raw or {}).get("download_url") or "") if isinstance(raw, dict) else ""
    if not url:
        raise ToolError("No image file came with the call. Attach the image itself as `image`.")
    project_id = args.get("project_id")
    data, problem = download(url)
    if data is None:
        print(f"Warning: media_save_image couldn't download from {urlsplit(url).hostname}: {problem}")
        raise ToolError(f"Dieter couldn't download the image: {problem}. Try again, or upload it on /media.")
    try:
        item = store().add(data, args.get("title"), made_by, note=args.get("note"), prompt=args.get("prompt"),
                           source=args.get("source"), file_name=raw.get("file_name"), project_id=project_id)
    except Invalid as exc:
        raise ToolError(str(exc))
    out = _brief(item)
    attached_pid = item.get("project_id")
    if attached_pid is not None:
        out["project_id"] = attached_pid
        out["project_url"] = site_url(f"/projects/{attached_pid}")
    if item.get("duplicate"):
        if attached_pid is not None:
            out["message"] = (f"Dieter already had this picture and attached it to project #{attached_pid} "
                              f"({out['project_url']}). It is kept and ready to view at {out['url']}.")
        else:
            out["message"] = f"Dieter already has this exact picture ({item['status']}); nothing new was saved."
    elif attached_pid is not None:
        out["message"] = (f"Saved to Dieter and attached to project #{attached_pid} ({out['project_url']}). "
                          f"It is kept right away and viewable at {out['url']}.")
    else:
        out["message"] = f"Saved to Dieter ({out['url']}). It is kept right away and ready for assistants to read."
    return out


def list_items(args):
    try:
        items = store().items(str(args.get("show") or "kept"))
    except Invalid as exc:
        raise ToolError(str(exc))
    return {"pictures": [_brief(i) for i in items]}


# What the assistant is shown: the picture itself, scaled so its long side is at most this, as PNG so the transparent
# background survives. Big enough to judge a pose or a face; small enough to keep the reply light.
SHOW_SIDE = 1024
SHOW_MAX_BYTES = 3 * 1024 * 1024


def viewable(data, side=SHOW_SIDE):
    """(base64 PNG, width, height) of the picture scaled down to at most `side` on its long edge, alpha kept."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        image.load()
        picture = image.convert("RGBA") if image.mode not in ("RGBA", "RGB") else image.copy()
    while True:
        shown = picture.copy()
        shown.thumbnail((side, side))
        out = io.BytesIO()
        shown.save(out, "PNG", optimize=True)
        if out.tell() <= SHOW_MAX_BYTES or side <= 256:
            return base64.b64encode(out.getvalue()).decode("ascii"), shown.width, shown.height
        side //= 2


def get_item(args):
    try:
        item = store().item(args.get("media_id"))
    except Invalid as exc:
        raise ToolError(str(exc))
    out = _brief(item)
    out.update(file_name=item["file_name"], prompt=item["prompt"], bytes=item["bytes"])
    if item["kind"] == "video":
        out["shown"] = ("This is a video (a Firefly clip). Claude Code turns it into stills and animations; ask Curtis "
                        "to say \"check Media\" to Claude.")
        return out
    if args.get("show_image", True) is False or item["status"] == "discarded":
        return out
    try:
        data, _ = store().read(item["id"])
        encoded, width, height = viewable(data)
    except Invalid as exc:
        out["image_problem"] = str(exc)
        return out
    except Exception as exc:  # an unreadable file shouldn't hide the details
        print(f"Warning: media_get couldn't show {item['id']}: {exc!r}")
        out["image_problem"] = "Dieter couldn't open the picture file."
        return out
    out["shown"] = (f"The picture is attached below as a PNG, {width}x{height}"
                    + (" (scaled down from the original)" if (width, height) != (item["width"], item["height"]) else "")
                    + ", transparent background kept. Look at it, but this doesn't hand it to image generation: if "
                      "you need it as a reference for a new image, ask Curtis to attach the file to the chat.")
    out[IMAGES] = [{"data": encoded, "mimeType": "image/png"}]
    return out


PAGES = [
    Page("media.home", "Media", "His pictures: ones waiting for his OK, and the ones he kept.", "/media"),
    Page("media.item", "A picture", "One picture with where it came from (media_id from media_list).",
         "/media/{media_id}", {"media_id": "slug"}),
]

CHAT_NOTES = ("Media: pictures saved to Dieter are kept right away and immediately readable; pass project_id on "
              "media_save_image when a picture belongs to a Deeter project so it shows directly on the project page.")


def tools():
    return ToolSet("media", [
        Tool("media_save_image", "Save a picture to Dieter",
             "Only when Curtis asks to save or send a picture to Dieter. Attach the image itself as `image` (one per "
             "call). It's saved as kept right away (no extra approval step) and immediately readable by all "
             "assistants. Pass `project_id` whenever it belongs to a Deeter project so it appears right on the "
             "project page and in assistant_get_project. Give it a short title, and say where it came from in source.",
             save_image,
             {"image": {"type": "object", "description": "The image file.",
                        "properties": {"download_url": {"type": "string"}, "file_id": {"type": "string"},
                                       "mime_type": {"type": "string"}, "file_name": {"type": "string"}},
                        "required": ["download_url", "file_id"], "additionalProperties": False},
              "title": {"type": "string", "description": "Short, e.g. \"Corsair RTX 3090 listing — GPU\"."},
              "project_id": {"type": "integer",
                             "description": "Optional: Deeter project id (from assistant_list_projects) to attach this picture directly to."},
              "source": {"type": "string", "description": "Optional: what it was made from."},
              "prompt": {"type": "string", "description": "Optional: the prompt that made it."},
              "note": {"type": "string", "description": "Optional: why he wanted it, what it's for."},
              "assistant": {"type": "string", "enum": list(ASSISTANTS), "description": "Who is sending: you."}},
             ("image", "title", "assistant"), meta={"openai/fileParams": ["image"]}),
        Tool("media_list", "Dieter pictures",
             "His pictures, newest first: kept (default; ready to use), waiting (legacy unkept) or all.",
             list_items, {"show": {"type": "string", "enum": ["kept", "waiting", "all"]}}, read_only=True),
        Tool("media_get", "A Dieter picture",
             "One picture: its details (size, transparency, source, prompt, status) and the picture itself, so you "
             "can look at it (a PNG up to 1024 px, transparency kept). show_image false for details only.",
             get_item, {"media_id": {"type": "string", "description": "From media_list or assistant_get_project."},
                        "show_image": {"type": "boolean", "description": "Default true."}}, ("media_id",),
             read_only=True),
    ])
