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


if __name__ == "__main__":
    unittest.main()
