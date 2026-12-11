"""Stable builder lane identities shared by Studio and scheduler runners."""

CLAUDE = "claude"
CODEX = "codex"
CLAUDE_DUET = "claude_duet"

LABELS = {CLAUDE: "Claude", CODEX: "Codex", CLAUDE_DUET: "Claude Duet"}
LANES = tuple(LABELS)


def label(key):
    return LABELS.get(str(key or ""), str(key or "").replace("_", " ").title())
