import threading
import unittest
from pathlib import Path

from core.conversation import Capability, ConversationError, ConversationService, ProviderResult, ResponseState


class FakeProvider:
    def __init__(self, clock, **changes):
        values = dict(provider="fake", actual_model="fake-1", incremental_cost="none", evidence="synthetic test", evidence_checked_at=clock())
        values.update(changes)
        self._capability = Capability(**values)
        self.calls = []
        self.block = None
        self.result_changes = {}

    def capability(self):
        return self._capability

    def answer(self, request):
        self.calls.append(request)
        if self.block:
            self.block.wait(2)
        values = dict(request_id=request.request_id, conversation_id=request.conversation_id, provider=request.provider, actual_model="fake-1", text="A bounded answer.")
        values.update(self.result_changes)
        return ProviderResult(**values)


class ReadOnlyConversationTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.clock = lambda: self.now
        self.provider = FakeProvider(self.clock)
        self.service = ConversationService({"fake": self.provider}, {"issues": lambda record: f"Question {record}: choose one option."}, clock=self.clock)
        self.conversation = self.service.open("owner", "issues", "349", "fake")

    def assert_state(self, state, call):
        with self.assertRaises(ConversationError) as caught:
            call()
        self.assertEqual(state, caught.exception.state)

    def test_deterministic_explanation_does_not_call_provider(self):
        self.assertIn("349", self.service.explain(self.conversation.id, "owner", "issues"))
        self.assertEqual([], self.provider.calls)

    def test_multi_turn_is_bounded_and_reports_visible_metadata(self):
        for index in range(6):
            reply = self.service.send(self.conversation.id, "owner", "issues", f"Follow-up {index}")
        self.assertEqual("subscription_included", reply.billing_status)
        self.assertEqual("fake-1", reply.actual_model)
        self.assertLessEqual(len(self.conversation.messages), 8)
        self.assertTrue(any(message.text == "Follow-up 5" for message in self.provider.calls[-1].messages))

    def test_owner_and_app_binding_prevent_cross_scope_access(self):
        self.assert_state(ResponseState.UNAVAILABLE, lambda: self.service.send(self.conversation.id, "other", "issues", "hello"))
        self.assert_state(ResponseState.UNAVAILABLE, lambda: self.service.send(self.conversation.id, "owner", "trainer", "hello"))
        self.assertEqual([], self.provider.calls)

    def test_expiry_removes_conversation_without_provider_call(self):
        self.now += 301
        self.assert_state(ResponseState.UNAVAILABLE, lambda: self.service.send(self.conversation.id, "owner", "issues", "hello"))
        self.assertEqual([], self.provider.calls)

    def test_context_character_cap_fails_closed(self):
        self.assert_state(ResponseState.FAILED, lambda: self.service.send(self.conversation.id, "owner", "issues", "x" * 12000))
        self.assertEqual([], self.provider.calls)

    def test_unsafe_stale_paid_offline_and_overage_capabilities_are_rejected(self):
        cases = [
            ({"allows_tools": True}, ResponseState.UNAVAILABLE),
            ({"allows_actions": True}, ResponseState.UNAVAILABLE),
            ({"allows_writes": True}, ResponseState.UNAVAILABLE),
            ({"incremental_cost": "possible"}, ResponseState.UNAVAILABLE),
            ({"evidence_checked_at": -3001.0}, ResponseState.UNAVAILABLE),
            ({"worker_healthy": False}, ResponseState.UNAVAILABLE),
            ({"allowance_available": False}, ResponseState.QUOTA_EXHAUSTED),
        ]
        for changes, state in cases:
            with self.subTest(changes=changes):
                provider = FakeProvider(self.clock, **changes)
                service = ConversationService({"fake": provider}, {"issues": lambda _: "context"}, clock=self.clock)
                conversation = service.open("owner", "issues", "1", "fake")
                self.assert_state(state, lambda s=service, c=conversation: s.send(c.id, "owner", "issues", "hello"))
                self.assertEqual([], provider.calls)

    def test_provider_switch_keeps_context_and_is_local(self):
        other = FakeProvider(self.clock, provider="other", actual_model="fake-1")
        service = ConversationService({"fake": self.provider, "other": other}, {"issues": lambda _: "context"}, clock=self.clock)
        conversation = service.open("owner", "issues", "1", "fake")
        service.send(conversation.id, "owner", "issues", "first")
        service.switch_provider(conversation.id, "owner", "issues", "other")
        self.assertEqual([], other.calls)
        service.send(conversation.id, "owner", "issues", "second")
        self.assertTrue(any(message.text == "first" for message in other.calls[0].messages))

    def test_forged_worker_response_is_rejected(self):
        for change in ({"request_id": "forged"}, {"conversation_id": "other"}, {"provider": "other"}, {"actual_model": "surprise"}):
            with self.subTest(change=change):
                self.provider.result_changes = change
                self.assert_state(ResponseState.FAILED, lambda: self.service.send(self.conversation.id, "owner", "issues", "hello"))
        self.assertEqual([], self.conversation.messages)

    def test_one_retry_only(self):
        self.service.send(self.conversation.id, "owner", "issues", "hello", retry=True)
        self.assert_state(ResponseState.FAILED, lambda: self.service.send(self.conversation.id, "owner", "issues", "hello", retry=True))

    def test_concurrent_request_is_rejected_and_cancellation_discards_result(self):
        gate = threading.Event()
        self.provider.block = gate
        outcome = []
        thread = threading.Thread(target=lambda: outcome.append(self._capture_send()))
        thread.start()
        while not self.provider.calls:
            thread.join(0.01)
        self.assert_state(ResponseState.FAILED, lambda: self.service.send(self.conversation.id, "owner", "issues", "second"))
        self.assertTrue(self.service.cancel(self.conversation.id, "owner", "issues"))
        gate.set()
        thread.join()
        self.assertEqual(ResponseState.CANCELLED, outcome[0])
        self.assertEqual([], self.conversation.messages)

    def _capture_send(self):
        try:
            self.service.send(self.conversation.id, "owner", "issues", "first")
        except ConversationError as exc:
            return exc.state
        return None

    def test_module_has_no_build_or_connector_dependency(self):
        import core.conversation.service as module
        source = Path(module.__file__).read_text(encoding="utf-8")
        self.assertNotIn("core.chat", source)
        self.assertNotIn("core.connector", source)


if __name__ == "__main__":
    unittest.main()
