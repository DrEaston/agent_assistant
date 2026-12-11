"""Declared provider capabilities for normalized usage readings."""

CAPABILITIES = {
    "openai": {
        "label": "OpenAI",
        "freshness": {"rolling": 6 * 3600, "weekly": 24 * 3600, "credits": 24 * 3600},
        "products": {
            "shared_agent_pool": {
                "label": "Shared agent pool / Codex",
                "usage_kinds": {"allowance", "purchased_credits"},
                "periods": {"rolling", "weekly", "credits"},
            },
            "chatgpt": {
                "label": "ChatGPT",
                "usage_kinds": {"allowance", "purchased_credits"},
                "periods": {"rolling", "daily", "weekly", "monthly", "credits"},
            },
            "api": {
                "label": "OpenAI API",
                "usage_kinds": {"api_spend"},
                "periods": {"monthly"},
            },
        },
        "unsupported": {"automatic_personal_usage": "No documented personal-account usage API."},
    },
    "anthropic": {
        "label": "Claude",
        "freshness": {"rolling": 6 * 3600, "daily": 24 * 3600, "weekly": 24 * 3600,
                      "monthly": 24 * 3600, "credits": 24 * 3600},
        "products": {
            "claude_chat": {"label": "Claude chat", "usage_kinds": {"allowance"},
                            "periods": {"rolling", "daily", "weekly", "monthly"}},
            "claude_code": {"label": "Claude Code", "usage_kinds": {"allowance"},
                            "periods": {"rolling", "daily", "weekly", "monthly"}},
            "claude_duet": {"label": "Claude Duet", "usage_kinds": {"credit_spend"},
                             "periods": {"credits"}, "separate_card": True},
            "api": {"label": "Anthropic API", "usage_kinds": {"api_spend"},
                    "periods": {"monthly"}},
        },
        "unsupported": {"purchased_credits": "A remaining Claude credit balance is not shown."},
    },
    "google": {
        "label": "Gemini",
        "freshness": {},
        "products": {},
        "unsupported": {"connection": "Not connected."},
    },
}


def provider_capabilities(provider=None):
    """Return public capability metadata without exposing mutable registry values."""
    import copy
    return copy.deepcopy(CAPABILITIES.get(provider)) if provider else copy.deepcopy(CAPABILITIES)
