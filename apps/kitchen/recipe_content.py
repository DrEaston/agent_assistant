"""Parse recipe instructions into chronological steps and clearly labelled tip blocks."""

from dataclasses import dataclass
import re


TIP_HEADING = re.compile(r"^tips\s+for\s+(.+?):\s*$", re.I)
LIST_ITEM = re.compile(r"^\s*[-*\u2022]\s+")
NUMBERED_STEP = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):-]\s+", re.I)
METHOD_HEADING = re.compile(r"^(?:directions|instructions|method):\s*$", re.I)


@dataclass(frozen=True)
class RecipeInstructions:
    steps: tuple[str, ...]
    tip_title: str = ""
    tips: tuple[str, ...] = ()


def parse_instructions(value):
    """Separate one unambiguous ``Tips for …:`` block without guessing at prose.

    A block ends at a blank line or at the first explicitly numbered step. Bulleted
    tips may run directly into numbered instructions. Other headings and ordinary
    instruction lines are intentionally left alone.
    """
    lines = str(value or "").splitlines()
    heading_at = next((index for index, line in enumerate(lines) if TIP_HEADING.match(line.strip())), None)
    if heading_at is None:
        return RecipeInstructions(tuple(line.strip() for line in lines if line.strip()))

    heading = TIP_HEADING.match(lines[heading_at].strip())
    tips = []
    cursor = heading_at + 1
    while cursor < len(lines):
        line = lines[cursor]
        if not line.strip() or NUMBERED_STEP.match(line):
            break
        tips.append(LIST_ITEM.sub("", line.strip()))
        cursor += 1
    if not tips:
        return RecipeInstructions(tuple(line.strip() for line in lines if line.strip()))

    after_tips = lines[cursor:]
    first_content = next((index for index, line in enumerate(after_tips) if line.strip()), None)
    if first_content is not None and METHOD_HEADING.match(after_tips[first_content].strip()):
        after_tips.pop(first_content)
    remaining = lines[:heading_at] + after_tips
    return RecipeInstructions(
        tuple(line.strip() for line in remaining if line.strip()),
        tip_title=f"Tips for {heading.group(1).strip()}",
        tips=tuple(tips),
    )
