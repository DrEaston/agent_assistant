"""Stable builder lane identities shared by Studio and scheduler runners."""

CLAUDE = "claude"
CODEX = "codex"
ANTIGRAVITY = "antigravity"
CLAUDE_DUET = "claude_duet"

LABELS = {
    CLAUDE: "Claude",
    CODEX: "Codex",
    ANTIGRAVITY: "Antigravity",
    CLAUDE_DUET: "Claude Duet",
}
LANES = tuple(LABELS)

PROVIDERS = {
    CLAUDE: {
        "key": CLAUDE, "label": "Claude", "gets_work": "dispatched", "slots": 1, "switch": "on",
        "capabilities": ("dieter_repo",),
    },
    CODEX: {
        "key": CODEX, "label": "Codex", "gets_work": "claims", "slots": 2, "switch": "on",
        "capabilities": ("dieter_repo", "on_pc"),
    },
    ANTIGRAVITY: {
        "key": ANTIGRAVITY, "label": "Antigravity", "gets_work": "claims", "slots": 2, "switch": "on",
        "capabilities": ("dieter_repo",),
    },
    CLAUDE_DUET: {
        "key": CLAUDE_DUET, "label": "Claude Duet", "gets_work": "claims", "slots": 1, "switch": "on",
        "capabilities": ("dieter_repo", "dieter_connector"),
    },
}


def label(key):
    return LABELS.get(str(key or ""), str(key or "").replace("_", " ").title())
