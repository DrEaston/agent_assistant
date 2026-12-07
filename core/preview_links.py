"""Links for Dieter's tagged pull request previews."""

import re


def question_preview(question):
    """Link an explicit review question to its single named Dieter PR preview."""
    if not re.search(r"\bpreview\b", question, re.I):
        return None
    numbers = set(re.findall(r"\b(?:PR|pull request)\s*#(\d{1,8})\b", question, re.I))
    if len(numbers) != 1:
        return None
    number = numbers.pop()
    return f"https://pr-{number}---dieter-preview-2hu6ba6ata-uc.a.run.app"
