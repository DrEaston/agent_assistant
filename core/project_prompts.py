"""Small, read-only project status messages supplied by other Dieter apps."""

from apps.trainer import capstone_labels


CAPSTONE_PROJECT = "dieter capstone"


def for_project(db, project):
    """Return a project-page prompt, or ``None`` when the project has no pending prompt."""
    if (project.get("name") or "").strip().casefold() != CAPSTONE_PROJECT:
        return None

    stats = capstone_labels.summary(db)
    if not stats["total"]:
        return None
    return {"message": capstone_labels.summary_text(stats)}
