"""Read-only catalog of mocked-up Academy classes framed as structured assignments."""

from functools import lru_cache
import json
from pathlib import Path

CATALOG_PATH = Path(__file__).resolve().parent / "content" / "classes_catalog.json"


@lru_cache(maxsize=4)
def _load_catalog():
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    classes = []
    for item in raw:
        assignments = list(item.get("assignments") or [])
        classes.append({
            **item,
            "assignments": assignments,
            "assignment_count": len(assignments),
            "minutes": sum(int(a.get("minutes") or 0) for a in assignments),
        })
    return tuple(classes)


def list_classes():
    """Return all mocked-up Academy classes with summary counts."""
    return [dict(c, assignments=[dict(a) for a in c["assignments"]]) for c in _load_catalog()]


def get_class(class_slug):
    """Return one class by slug, or None."""
    slug = str(class_slug or "").strip()
    for item in _load_catalog():
        if item["slug"] == slug:
            return dict(item, assignments=[dict(a) for a in item["assignments"]])
    return None


def add_progress(course, checks):
    """Annotate a request's catalog copy. Reordering a rubric never transfers credit."""
    for assignment in course["assignments"]:
        rubric = assignment.get("rubric") or []
        checked = {item for item in rubric if (course["slug"], assignment["slug"], item) in checks}
        assignment["checked"] = checked
        assignment["complete"] = bool(rubric) and len(checked) == len(rubric)
    course["completed"] = sum(a["complete"] for a in course["assignments"])


def get_assignment(class_slug, assignment_slug):
    """Return (class_dict, assignment_dict, prev_assignment, next_assignment), or (None, None, None, None)."""
    course = get_class(class_slug)
    if not course:
        return None, None, None, None
    slug = str(assignment_slug or "").strip()
    assignments = course["assignments"]
    for idx, assignment in enumerate(assignments):
        if assignment["slug"] == slug:
            prev_item = assignments[idx - 1] if idx > 0 else None
            next_item = assignments[idx + 1] if idx + 1 < len(assignments) else None
            return course, assignment, prev_item, next_item
    return None, None, None, None
