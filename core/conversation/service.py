"""Bounded conversation state and strict provider admission.

The module is intentionally independent of connector and build infrastructure.
Provider implementations receive text-only requests and cannot be given tools.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Mapping

from .types import (
    Capability,
    Conversation,
    ConversationError,
    ConversationReply,
    Message,
    Provider,
    ProviderRequest,
    ProviderResult,
    ResponseState,
)

MAX_MESSAGES = 8
MAX_INPUT_CHARS = 12_000
IDLE_SECONDS = 300

ContextBuilder = Callable[[str], str]


class ConversationService:
    def __init__(
        self,
        providers: Mapping[str, Provider] | None = None,
        contexts: Mapping[str, ContextBuilder] | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ):
        self._providers = dict(providers or {})
        self._contexts = dict(contexts or {})
        self._clock = clock
        self._conversations: dict[str, Conversation] = {}
        self._lock = threading.RLock()

    def open(self, owner_id: str, source_app: str, source_record: str, provider: str) -> Conversation:
        if not owner_id or source_app not in self._contexts or provider not in self._providers:
            raise ConversationError(ResponseState.UNAVAILABLE, "That conversation source or provider is unavailable.")
        now = self._clock()
        conversation = Conversation(
            id=secrets.token_urlsafe(18), owner_id=owner_id, source_app=source_app,
            source_record=source_record, provider=provider, created_at=now, touched_at=now,
        )
        with self._lock:
            self._conversations[conversation.id] = conversation
        return conversation

    def explain(self, conversation_id: str, owner_id: str, source_app: str) -> str:
        conversation = self._bound(conversation_id, owner_id, source_app)
        return self._contexts[source_app](conversation.source_record)

    def switch_provider(self, conversation_id: str, owner_id: str, source_app: str, provider: str) -> None:
        conversation = self._bound(conversation_id, owner_id, source_app)
        if provider not in self._providers:
            raise ConversationError(ResponseState.UNAVAILABLE, "That provider is unavailable.")
        if conversation.in_flight:
            raise ConversationError(ResponseState.FAILED, "Wait for the current response before switching providers.")
        conversation.provider = provider
        conversation.messages.append(Message("system", f"Provider switched to {provider}."))
        self._trim(conversation)

    def send(self, conversation_id: str, owner_id: str, source_app: str, text: str, *, retry: bool = False) -> ConversationReply:
        conversation = self._bound(conversation_id, owner_id, source_app)
        clean_text = text.strip()
        if not clean_text:
            raise ConversationError(ResponseState.FAILED, "Enter a question first.")
        with self._lock:
            if conversation.in_flight:
                raise ConversationError(ResponseState.FAILED, "A response is already in progress.")
            if retry:
                if conversation.retries >= 1:
                    raise ConversationError(ResponseState.FAILED, "This request has already been retried once.")
                conversation.retries += 1
            else:
                conversation.retries = 0
            provider = self._providers[conversation.provider]
            capability = self._admit(provider.capability(), conversation.provider)
            context = self._contexts[source_app](conversation.source_record)
            request_id = secrets.token_urlsafe(18)
            conversation.in_flight = request_id
            messages = list(conversation.messages) + [Message("context", context), Message("user", clean_text)]
            if sum(len(item.text) for item in messages) > MAX_INPUT_CHARS:
                conversation.in_flight = None
                raise ConversationError(ResponseState.FAILED, "This conversation has reached its context limit.")
            request = ProviderRequest(request_id, conversation.id, conversation.provider, tuple(messages))
        try:
            result = provider.answer(request)
        except ConversationError:
            raise
        except Exception as exc:
            raise ConversationError(ResponseState.FAILED, "The provider could not complete this response.") from exc
        finally:
            with self._lock:
                if conversation.in_flight == request_id:
                    conversation.in_flight = None
        return self._accept(conversation, request, result, capability, clean_text)

    def cancel(self, conversation_id: str, owner_id: str, source_app: str) -> bool:
        conversation = self._bound(conversation_id, owner_id, source_app)
        with self._lock:
            if not conversation.in_flight:
                return False
            conversation.cancelled_requests.add(conversation.in_flight)
            conversation.in_flight = None
            return True

    def _bound(self, conversation_id: str, owner_id: str, source_app: str) -> Conversation:
        with self._lock:
            conversation = self._conversations.get(conversation_id)
            if not conversation or conversation.owner_id != owner_id or conversation.source_app != source_app:
                raise ConversationError(ResponseState.UNAVAILABLE, "That conversation is unavailable.")
            now = self._clock()
            if now - conversation.touched_at > IDLE_SECONDS:
                del self._conversations[conversation_id]
                raise ConversationError(ResponseState.UNAVAILABLE, "That conversation expired. Start a new one.")
            conversation.touched_at = now
            return conversation

    def _admit(self, capability: Capability, requested_provider: str) -> Capability:
        now = self._clock()
        unsafe = capability.allows_tools or capability.allows_actions or capability.allows_writes
        if capability.provider != requested_provider or unsafe:
            raise ConversationError(ResponseState.UNAVAILABLE, "The provider does not meet the read-only policy.")
        if capability.incremental_cost != "none" or not capability.evidence:
            raise ConversationError(ResponseState.UNAVAILABLE, "No verified subscription-included route is available.")
        if now - capability.evidence_checked_at > capability.evidence_ttl_seconds:
            raise ConversationError(ResponseState.UNAVAILABLE, "The provider billing evidence is stale.")
        if not capability.worker_healthy:
            raise ConversationError(ResponseState.UNAVAILABLE, "The local provider worker is offline.")
        if not capability.allowance_available:
            raise ConversationError(ResponseState.QUOTA_EXHAUSTED, "The provider allowance is unavailable.")
        return capability

    def _accept(self, conversation: Conversation, request: ProviderRequest, result: ProviderResult, capability: Capability, user_text: str) -> ConversationReply:
        with self._lock:
            if request.request_id in conversation.cancelled_requests:
                raise ConversationError(ResponseState.CANCELLED, "The response was cancelled.")
            if (result.request_id != request.request_id or result.conversation_id != conversation.id
                    or result.provider != conversation.provider or result.actual_model != capability.actual_model):
                raise ConversationError(ResponseState.FAILED, "The provider returned an invalid response.")
            if result.state != ResponseState.READY:
                raise ConversationError(result.state, "The provider did not return a usable response.")
            conversation.messages.extend((Message("user", user_text), Message("assistant", result.text)))
            self._trim(conversation)
        return ConversationReply(
            conversation.id, request.provider, result.provider, result.actual_model,
            "subscription_included", capability.evidence, result.state, result.text,
            result.input_units, result.output_units, result.latency_ms,
        )

    @staticmethod
    def _trim(conversation: Conversation) -> None:
        if len(conversation.messages) > MAX_MESSAGES:
            conversation.messages[:] = conversation.messages[-MAX_MESSAGES:]
