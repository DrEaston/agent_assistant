"""Claude working through Dieter's tools, for Dieter's own chat (the same ToolSets the connector serves).

run() is a plain tool loop on the Messages API: Claude answers or calls tools; tool results go back until it
answers. Settings: ANTHROPIC_API_KEY, DIETER_CLAUDE_MODEL (default claude-sonnet-5-5:
about half what Opus costs per token; Curtis, Dec 6, to cut Dieter's API bill).
"""

import json
import os
import time

from core import ai_usage
from .tools import ToolError

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_client = None
_clients = {}


def model_name():
    return os.getenv("DIETER_CLAUDE_MODEL") or "claude-sonnet-5-5"


def pilot_model_name():
    """Economical Tier-2 Claude model for everyday Kitchen/Trainer tool chat ($0.10/$0.50 per 1M tokens)."""
    return os.getenv("DIETER_PILOT_CLAUDE_MODEL") or "claude-haiku-5-5"


_FAMILIES = ("opus", "sonnet", "haiku", "fable")


def model_label(model):
    """A model id as a person reads it: "claude-sonnet-5-5" -> "Claude Sonnet". Unknown ids come back as they are."""
    low = (model or "").strip().lower()
    for family in _FAMILIES:
        if family in low.split("-") and low.startswith("claude"):
            return f"Claude {family.title()}"
    return (model or "").strip()


def deep_model_label():
    """What Ask Deeter's Deep checkbox names: the model a deep question goes to (model_name(), Studio #382)."""
    return model_label(model_name())


def _supports_effort(model):
    """Claude Haiku 4.5 and earlier reject output_config.effort with HTTP 400; Haiku 5.5 and Sonnet/Opus support it."""
    low = (model or "").lower()
    return not ("haiku-4" in low or "haiku-3" in low)


def _supports_fallback(model):
    """Anthropic's server-side-fallback beta applies to Sonnet/Opus, not Haiku."""
    return "haiku" not in (model or "").lower()


def _key():
    # A key pasted through PowerShell can pick up an invisible byte-order mark; Anthropic would reject it.
    return ai_usage.anthropic_api_key()


def available():
    return bool(_key())


def _anthropic():
    global _client
    key = _key()
    default_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip().lstrip("\ufeff").strip()
    if key == default_key:
        if _client is None:
            import anthropic

            # One client, reused: a fresh connection costs a noticeable moment on every request.
            _client = anthropic.Anthropic(api_key=key, timeout=60, max_retries=1)
        return _client
    if key not in _clients:
        import anthropic

        _clients[key] = anthropic.Anthropic(api_key=key, timeout=60, max_retries=1)
    return _clients[key]


def warm():
    """Open the connection to Anthropic before the first real question (a free token count, nothing generated)."""
    try:
        _anthropic().messages.count_tokens(model=model_name(), messages=[{"role": "user", "content": "hi"}])
    except Exception as exc:
        print(f"Warning: Claude warm-up failed: {exc}")


def create(system, messages, tools, effort="low", max_tokens=16000, feature_key="kitchen_chat",
           model=None, check_usage=True):
    """One Messages API call. Uses server-side fallback on Sonnet/Opus and standard messages.create on Haiku."""
    chosen_model = model or model_name()
    if check_usage:
        ai_usage.check(feature_key=feature_key)
    kwargs = {
        "model": chosen_model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": messages,
        "tools": tools,
    }
    if _supports_effort(chosen_model):
        kwargs["output_config"] = {"effort": effort}
    try:
        if _supports_fallback(chosen_model):
            return _anthropic().beta.messages.create(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
        return _anthropic().messages.create(**kwargs)
    except Exception as exc:
        ai_usage.provider_rejected("anthropic", exc)


_default_create = create


def prime(system, tools, model=None):
    """Have Anthropic read and cache the instructions and tools before the first real question.

    The first answer after a quiet spell is slow (15+ seconds) because the whole prompt is read from scratch; later
    ones reuse the cached copy and take about 2. A tiny request with the same tools and system does that reading
    ahead of time, so the first real question is quick too. Kept for an hour (cached_system)."""
    started = time.time()
    chosen_model = model or model_name()
    try:
        if create is _default_create:
            response = create(system=system, messages=[{"role": "user", "content": "Warming up. Reply OK."}],
                              tools=tools, max_tokens=8, model=chosen_model)
        else:
            response = create(system=system, messages=[{"role": "user", "content": "Warming up. Reply OK."}],
                              tools=tools, max_tokens=8)
        _log_usage("prime", response, started, model=chosen_model)
    except Exception as exc:
        print(f"Warning: Claude prime failed: {exc}")


def _log_usage(what, response, started, *, model=None, record=True):
    chosen_model = model or model_name()
    usage = getattr(response, "usage", None)
    print("Claude call: " + json.dumps({
        "what": what, "model": chosen_model, "ms": int((time.time() - started) * 1000),
        "stop": getattr(response, "stop_reason", ""),
        "input": getattr(usage, "input_tokens", None), "cache_read": getattr(usage, "cache_read_input_tokens", None),
        "cache_write": getattr(usage, "cache_creation_input_tokens", None),
        "output": getattr(usage, "output_tokens", None)}))
    if record:
        ai_usage.record("anthropic", chosen_model, getattr(usage, "input_tokens", None),
                        getattr(usage, "output_tokens", None))


def api_tools(schemas):
    """MCP-style tool schemas (ToolSet.list()) as Messages API tool definitions."""
    return [{"name": s["name"], "description": s["description"], "input_schema": s["inputSchema"]} for s in schemas]


def cached_system(text):
    """The system prompt as a cached block: it (and the tools before it) is the same on every request."""
    # An hour, not the default 5 minutes: kitchen conversations have long pauses, and a miss costs 15+ seconds.
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]


def run(system, messages, tools, call_tool, effort="low", max_rounds=6, model_call=None, max_tokens=None,
        model=None, feature_key="kitchen_chat"):
    """Loop until Claude answers. call_tool(name, input) -> result (str or JSON-able); raise ToolError for a
    problem Claude should see. Returns the final text ("" if Claude only used tools)."""
    using_default = model_call is None and create is _default_create
    model_call = model_call or create
    chosen_model = model or model_name()
    messages = list(messages)
    total_input = 0
    total_output = 0
    had_usage = False
    completed_rounds = 0
    if using_default:
        # Reserve one quota credit per logical user turn, not once per internal tool round.
        ai_usage.check(feature_key=feature_key)
    try:
        for round_number in range(max_rounds):
            started = time.time()
            if using_default:
                kwargs = {"system": system, "messages": messages, "tools": tools, "effort": effort,
                          "feature_key": feature_key, "model": chosen_model, "check_usage": False}
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                response = create(**kwargs)
            elif max_tokens is not None:
                response = model_call(system=system, messages=messages, tools=tools, effort=effort, max_tokens=max_tokens)
            else:
                response = model_call(system=system, messages=messages, tools=tools, effort=effort)
            if using_default:
                completed_rounds += 1
                usage = getattr(response, "usage", None)
                if usage is not None:
                    inp = getattr(usage, "input_tokens", None)
                    out = getattr(usage, "output_tokens", None)
                    if inp is not None or out is not None:
                        had_usage = True
                        total_input += int(inp or 0)
                        total_output += int(out or 0)
                _log_usage(f"round {round_number + 1}", response, started, model=chosen_model, record=False)
            if response.stop_reason == "refusal":
                return "I can't help with that one."
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue
            uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not uses:
                return "\n".join(b.text for b in response.content if b.type == "text").strip()
            results = []
            for use in uses:  # every result goes back in one message
                try:
                    out = call_tool(use.name, use.input if isinstance(use.input, dict) else {})
                    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
                    results.append({"type": "tool_result", "tool_use_id": use.id, "content": text or "Done."})
                except ToolError as exc:
                    results.append({"type": "tool_result", "tool_use_id": use.id, "content": str(exc), "is_error": True})
                except Exception as exc:
                    print(f"Warning: Dieter tool {use.name} failed: {exc!r}")
                    results.append({"type": "tool_result", "tool_use_id": use.id, "is_error": True,
                                    "content": f"{use.name} hit an error. Carry on without it, and say so if it matters."})
            messages.append({"role": "user", "content": results})
        return "That took more steps than I expected. Try asking it a simpler way?"
    finally:
        if using_default and completed_rounds > 0:
            ai_usage.record("anthropic", chosen_model,
                            total_input if had_usage else None,
                            total_output if had_usage else None)
