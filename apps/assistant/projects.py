"""Deterministic helpers for project identifiers and organization."""
import re

CATEGORIES = ("Research", "Development", "Business/Career", "Personal", "Other")

def label(project_id):
    return f"P{int(project_id)}"

def parse_identifier(value):
    match = re.fullmatch(r"\s*[Pp]?(\d+)\s*", str(value or ""))
    return int(match.group(1)) if match else None

def category(value):
    return value if value in CATEGORIES else "Other"
