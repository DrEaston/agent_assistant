"""Declared provider capabilities for normalized usage readings.

Freshness limits live in the allowance records (records.py, Studio #216); each provider reads its own here.
"""

from .records import freshness_for

CAPABILITIES = {
    "openai": {
        "label": "OpenAI",
        "freshness": freshness_for("openai"),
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
        "freshness": freshness_for("anthropic"),
        "products": {
            # Anthropic exposes these source products, but both draw on one plan. Keep the
            # product keys for collector compatibility and present the shared pool name.
            "claude_chat": {"label": "Claude plan", "usage_kinds": {"allowance"},
                            "periods": {"rolling", "daily", "weekly", "monthly"}},
            "claude_code": {"label": "Claude plan", "usage_kinds": {"allowance"},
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
