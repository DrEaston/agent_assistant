"""Private, evaluation-only provenance. No app imports in the offline Lab."""
import re


# A connector adding a field does not automatically opt it into chat history.
FIELDS = {
    "kitchen_search_recipes": {"query"},
    "kitchen_get_recipe": {"recipe_id"},
    "kitchen_get_shopping_list": {"list_id"},
    "assistant_search_projects": {"query", "include_archived"},
    "assistant_get_project": {"project_id"},
    "trainer_aerobic_history": {"through", "weeks"},
    "trainer_stimulus": {"through"},
    "studio_get_report": {"report_id"},
    "studio_recent_errors": {"limit"},
    "studio_list_reports": {"show"},
    "media_list": {"show"},
    "media_get": {"media_id", "show_image"},
    "logbook_find": {"query"},
    "logbook_get": {"table_id"},
    "logbook_read_rows": {"table_id", "version", "offset", "limit"},
    "logbook_summarize": {"table_id", "group_by"},
}
READS = tuple(FIELDS)
_SENSITIVE = re.compile(
    r"password|passphrase|passwd|secret|token|authorization|bearer|api[ _-]?key|credential|"
    r"private[ _-]?key|cookie|passcode|(?:^|\W)(?:sk-|gh[pousr]_|github_pat_|dtr_|AIza|AKIA|eyJ|xox[baprs]-)|"
    r"[\w-]{25,}|(?:\d[ -]?){13}", re.I)


def safe_args(tool, args):
    if not isinstance(tool, str) or tool not in FIELDS or not isinstance(args, dict):
        return False
    if not args.keys() <= FIELDS[tool]:
        return False
    for key, value in args.items():
        if type(value) is bool or (type(value) is int and abs(value) < 10**12):
            continue
        if (not isinstance(value, str) or not value.strip() or len(value) > 120
                or _SENSITIVE.search(value) or not re.fullmatch(r"[\w .,'’&()/-]+", value)):
            return False
        if key == "through" and not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            return False
    return True


def sanitize(calls, toolsets):
    """None means incomplete or unsafe. Only [] means known zero calls."""
    if not isinstance(calls, list) or len(calls) > 12:
        return None
    clean = []
    for call in calls:
        if not isinstance(call, dict):
            return None
        name, args = call.get("tool"), call.get("args")
        if not safe_args(name, args):
            return None
        tool = next((group.tools[name] for group in toolsets if name in getattr(group, "tools", {})), None)
        if (not tool or not tool.read_only or tool.destructive
                or not set(tool.required) <= args.keys() <= tool.params.keys()):
            return None
        for key, value in args.items():
            spec = tool.params[key]
            if (type(value) is not {"integer": int, "string": str, "boolean": bool}.get(spec["type"])
                    or ("enum" in spec and value not in spec["enum"])
                    or (type(value) is int and not spec.get("minimum", value) <= value <= spec.get("maximum", value))):
                return None
        clean.append({"tool": name, "args": dict(args)})
    return clean
