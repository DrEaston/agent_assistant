"""Deterministic helpers for project identifiers and organization."""
import re

CATEGORIES = ("Research", "Development", "Business/Career", "Personal", "Hardware & Lab", "Other")

def label(project_id):
    return f"P{int(project_id)}"

def parse_identifier(value):
    match = re.fullmatch(r"\s*[Pp]?(\d+)\s*", str(value or ""))
    return int(match.group(1)) if match else None

def category(value):
    return value if value in CATEGORIES else "Other"


_HARDWARE_WORDS = ("workstation", "gpu", "hardware", "laboratory", "lab ", "server", "rack", "homelab", "pc build")

def suggested_category(value, name="", description=""):
    """The heading a project shows under. A saved category wins; an unset ("Other") project is
    suggested one from its words, never saved until he picks it."""
    saved = category(value)
    if saved != "Other":
        return saved
    text = f"{name} {description} ".lower()
    return "Hardware & Lab" if any(w in text for w in _HARDWARE_WORDS) else "Other"
