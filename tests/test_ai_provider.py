import os
import unittest
from unittest import mock

from core import ai
from core.memory import learn


class ProviderEdgeTests(unittest.TestCase):
    def tearDown(self):
        ai.set_provider(None)

    def test_fake_answers_from_script_and_records_calls(self):
        fake = ai.FakeProvider([{"add": []}])
        out, usage = fake.structured("sys", "hello", {"type": "object"}, name="save_notes")
        self.assertEqual(out, {"add": []})
        self.assertEqual(usage.provider, "fake")
        self.assertEqual(fake.calls[0]["message"], "hello")

    def test_default_is_claude_and_setting_picks_openai(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DIETER_MEMORY_PROVIDER", None)
            self.assertEqual(ai.get_provider("memory").name, "anthropic")
        with mock.patch.dict(os.environ, {"DIETER_MEMORY_PROVIDER": "openai"}):
            self.assertEqual(ai.get_provider("memory").name, "openai")

    def test_learning_pass_goes_through_the_provider(self):
        fake = ai.FakeProvider([{"add": [{"text": "x"}], "update": [], "retire": []}])
        ai.set_provider(fake)
        out = learn._model_call("instructions", [{"role": "user", "content": "the talk"}])
        self.assertEqual(out["add"][0]["text"], "x")
        self.assertEqual(fake.calls[0]["name"], "save_notes")
        self.assertEqual(fake.calls[0]["message"], "the talk")

    def test_empty_answer_means_nothing_to_save(self):
        ai.set_provider(ai.FakeProvider([{}]))
        self.assertEqual(learn._model_call("s", [{"role": "user", "content": "m"}]),
                         {"add": [], "update": [], "retire": []})

    def test_claude_is_never_forced_to_use_the_tool(self):
        # Sonnet 5.5 and Opus 5.5 answer a forced tool_choice with a 400: the tool is offered with "auto".
        from types import SimpleNamespace

        from core.connector import agent
        block = SimpleNamespace(type="tool_use", name="answer", input={"ok": True})
        reply = SimpleNamespace(content=[block], usage=None, stop_reason="tool_use")
        client = mock.Mock()
        client.messages.create.return_value = reply
        with mock.patch.object(agent, "_anthropic", return_value=client), mock.patch.object(agent, "_log_usage"):
            got, _ = ai.AnthropicProvider("claude-sonnet-5-5").structured("Be brief.", "Hi", {"type": "object"})
        self.assertEqual(got, {"ok": True})
        sent = client.messages.create.call_args.kwargs
        self.assertEqual(sent["tool_choice"], {"type": "auto"})
        self.assertIn("calling the answer tool", sent["system"])


if __name__ == "__main__":
    unittest.main()
