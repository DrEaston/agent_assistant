from types import SimpleNamespace
import unittest

from apps.assistant import connector as assistant_connector
from core.connector import chat
from core.connector.pages import Page
from core.connector.tools import Tool, ToolSet


class DieterAsksContextTests(unittest.TestCase):
    def _setup(self, logged):
        read_tool = Tool(
            "assistant_get_project",
            "Read a project",
            "Read project actions and notes",
            lambda args: {"id": 31, "actions": [{"id": 277, "action": "Run GPU readiness check on Bertha"}]},
            {"project_id": {"type": "integer"}},
            ("project_id",),
            read_only=True,
        )
        setup = chat.ChatSetup(
            toolsets=[ToolSet("assistant", [read_tool])],
            page_lists=[[Page("assistant.project", "Project", "One project.", "/projects/{project_id}", {"project_id": "number"})]],
            notes=[assistant_connector.CHAT_NOTES],
            log_for_later=lambda summary, said, url: logged.append((summary, said, url)),
        )
        return setup

    def test_opened_question_injects_context_and_blocks_spurious_log_for_later_on_what(self):
        logged = []
        setup = self._setup(logged)
        seen_messages = []
        tool_errors = []

        def fake_model(system, messages, tools, **kw):
            seen_messages.append([dict(m) for m in messages])
            # First turn: model mistakenly tries to call log_for_later when user says "What?"
            if len(seen_messages) == 1:
                return SimpleNamespace(
                    stop_reason="tool_use",
                    content=[
                        SimpleNamespace(
                            type="tool_use",
                            id="t1",
                            name="log_for_later",
                            input={"summary": "Start #277 on Bertha"},
                        )
                    ],
                )
            # Inspect the error returned to the model
            last = messages[-1]["content"]
            for block in last:
                if block.get("type") == "tool_result" and block.get("is_error"):
                    tool_errors.append(block["content"])
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="That question is about P31 action #277 (the Bertha GPU readiness check).")],
            )

        history = [
            {
                "role": "assistant",
                "content": "Can you start #277 on Bertha with DrEaston/agent_assistant as the working repository?",
                "opened": True,
            }
        ]
        out = chat.answer(
            setup,
            "What?",
            history=history,
            page_url="/projects/31",
            page_title="AI Safety Research",
            model_call=fake_model,
        )
        self.assertEqual([], logged)
        self.assertTrue(tool_errors)
        self.assertIn("clarification", tool_errors[0].lower())
        self.assertIn("P31 action #277", out["reply"])
        # Context message explicitly warns not to treat Dieter's opening question as a user request
        first_user_payload = seen_messages[0][-1]["content"]
        self.assertIn("automated question above", first_user_payload)
        self.assertIn("project_id=31", first_user_payload)

    def test_opened_question_still_allows_log_for_later_for_real_user_feature_request(self):
        logged = []
        setup = self._setup(logged)
        calls = 0

        def fake_model(system, messages, tools, **kw):
            nonlocal calls
            calls += 1
            if calls == 1:
                return SimpleNamespace(
                    stop_reason="tool_use",
                    content=[
                        SimpleNamespace(
                            type="tool_use",
                            id="t1",
                            name="log_for_later",
                            input={"summary": "Export project timeline to PDF"},
                        )
                    ],
                )
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="I can't export to PDF yet, so I've logged that for review.")],
            )

        history = [{"role": "assistant", "content": "How did this run feel?", "opened": True}]
        out = chat.answer(
            setup,
            "Please export this whole project timeline to PDF",
            history=history,
            page_url="/projects/31",
            model_call=fake_model,
        )
        self.assertEqual(1, len(logged))
        self.assertEqual("Export project timeline to PDF", logged[0][0])
        self.assertIn("logged", out["reply"].lower())

    def test_assistant_chat_notes_explain_project_action_numbers(self):
        self.assertIn("action ID on this project", assistant_connector.CHAT_NOTES)
        self.assertIn("assistant_get_project", assistant_connector.CHAT_NOTES)


if __name__ == "__main__":
    unittest.main()
