"""The provider edge: every one-shot AI job goes through a Provider, so the model is a setting, not code.

structured(system, message, schema, name, description) -> (dict, Usage). Providers: Anthropic (default),
OpenAI, and Fake (answers from a script; tests never need a key or the network). Which one a job uses comes from
environment variables, as before; the default stays Claude. See docs/personal_ai_framework_plan.md, step 1.
"""

import json
import os
import time
from dataclasses import dataclass

from core import ai_usage


@dataclass
class Usage:
    provider: str = ""
    model: str = ""
    ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None


class Provider:
    name = "base"
    # What this provider can do, so callers can check instead of assuming.
    capabilities = {"tools": False, "caching": False, "images": False}

    def structured(self, system, message, schema, name="answer", description="", max_tokens=4000):
        raise NotImplementedError


class AnthropicProvider(Provider):
    name = "anthropic"
    capabilities = {"tools": True, "caching": True, "images": True}

    def __init__(self, model=None, feature_key="kitchen_ai"):
        self.model = model or os.getenv("DIETER_MEMORY_MODEL") or "claude-sonnet-5-5"
        self.feature_key = feature_key

    def structured(self, system, message, schema, name="answer", description="", max_tokens=4000):
        from core.connector import agent

        ai_usage.check(feature_key=self.feature_key)
        started = time.time()
        tool = {"name": name, "description": description or name, "input_schema": schema}
        # Claude Sonnet 5.5 and Opus 5.5 reject a forced tool_choice ("tool"/"any") with a 400, so the tool is
        # offered (auto) and the instructions say to answer with it; no tool call means an empty answer.
        try:
            response = agent._anthropic().messages.create(
                model=self.model, max_tokens=max_tokens,
                system=f"{system}\n\nAnswer only by calling the {name} tool, once.",
                messages=[{"role": "user", "content": message}], tools=[tool], tool_choice={"type": "auto"})
        except Exception as exc:
            ai_usage.provider_rejected(self.name, exc)
        agent._log_usage(name, response, started)
        usage = getattr(response, "usage", None)
        used = Usage(self.name, self.model, int((time.time() - started) * 1000),
                     getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))
        for block in response.content:
            if getattr(block, "type", "") == "tool_use" and block.name == name:
                return dict(block.input), used
        return {}, used


class OpenAIProvider(Provider):
    name = "openai"
    capabilities = {"tools": True, "caching": False, "images": True}

    def __init__(self, model=None, feature_key="kitchen_ai"):
        self.model = model or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
        self.feature_key = feature_key

    def structured(self, system, message, schema, name="answer", description="", max_tokens=4000):
        from openai import OpenAI

        ai_usage.check(feature_key=self.feature_key)
        started = time.time()
        try:
            response = OpenAI(api_key=(os.getenv("OPENAI_API_KEY") or "").strip()).chat.completions.create(
                model=self.model, max_completion_tokens=max_tokens,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": message}],
                tools=[{"type": "function", "function": {"name": name, "description": description or name,
                                                         "parameters": schema}}],
                tool_choice={"type": "function", "function": {"name": name}})
        except Exception as exc:
            ai_usage.provider_rejected(self.name, exc)
        usage = getattr(response, "usage", None)
        used = Usage(self.name, self.model, int((time.time() - started) * 1000),
                     getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None))
        ai_usage.record(self.name, self.model, used.input_tokens, used.output_tokens)
        calls = response.choices[0].message.tool_calls or []
        for call in calls:
            if call.function.name == name:
                try:
                    return json.loads(call.function.arguments or "{}"), used
                except ValueError:
                    break
        return {}, used


class FakeProvider(Provider):
    """Answers from a script: a list of dicts (or a function of the call). Records every call it gets."""
    name = "fake"
    capabilities = {"tools": True, "caching": False, "images": False}

    def __init__(self, answers=None):
        self.answers = answers if answers is not None else []
        self.calls = []

    def structured(self, system, message, schema, name="answer", description="", max_tokens=4000):
        self.calls.append({"system": system, "message": message, "schema": schema, "name": name})
        if callable(self.answers):
            answer = self.answers(system, message)
        else:
            answer = self.answers.pop(0) if self.answers else {}
        return dict(answer), Usage(self.name, "fake")


_PROVIDERS = {"anthropic": AnthropicProvider, "openai": OpenAIProvider}
_override = None


def set_provider(provider):
    """Tests: use this provider for every job (None puts things back)."""
    global _override
    _override = provider


def get_provider(job="memory"):
    """The provider for a job: DIETER_<JOB>_PROVIDER (anthropic or openai), else Claude."""
    if _override is not None:
        return _override
    choice = (os.getenv(f"DIETER_{job.upper()}_PROVIDER") or "anthropic").strip().lower()
    return _PROVIDERS.get(choice, AnthropicProvider)(feature_key=str(job or "kitchen_ai")[:40])
