"""Who this Dieter is: the assistant's name, who it talks to, its tone and which apps are on (Studio #55, step 2).

A person's settings are a small JSON file in core/persona/profiles/<id>.json, not code. Curtis's is curtis.json and
renders word for word the text the chat always opened with (tests/test_persona.py checks it). The wording around the
fields is template.txt. There's no settings page yet: it waits on his answer in docs/personal_ai_framework_plan.md.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

_DIR = Path(__file__).parent
DEFAULT_ID = "curtis"


@dataclass(frozen=True)
class Persona:
    name: str = "Dieter"
    owner: str = ""
    personality: str = ""
    reply_rules: str = ""
    apps: tuple = field(default_factory=tuple)  # app ids that are on; empty means none

    def render(self):
        """The opening instructions for this person's chat."""
        return (_DIR / "template.txt").read_text().format(
            name=self.name, owner=self.owner, personality=self.personality, reply_rules=self.reply_rules)

    def app_enabled(self, app):
        return app in self.apps


def load(person_id=DEFAULT_ID):
    """The persona for one person. An unknown id is an error, never somebody else's persona."""
    safe = str(person_id)
    path = _DIR / "profiles" / f"{safe}.json"
    if not safe or not all(c.isalnum() or c in "-_" for c in safe) or not path.is_file():
        raise KeyError(f"No persona for {person_id!r}")
    return from_dict(json.loads(path.read_text()))


def from_dict(data):
    """A persona from its settings (what a profile file holds). Tests build made-up people this way."""
    return Persona(name=data["name"], owner=data["owner"], personality=data["personality"],
                   reply_rules=data["reply_rules"], apps=tuple(data.get("apps") or ()))
