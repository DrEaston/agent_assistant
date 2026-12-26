"""Tests for API model tiering, per-feature reservations, single-credit multi-round turns,
scoped Deep Help (Sonnet 3/day, 15/mo), outside-user key isolation, companion kill switch,
and live verification dry-run."""

import json
import os
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.kitchen.onboarding import Consent
from core import ai_usage
from core.chat import routes as chat_routes
from core.connector import agent as claude_agent
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id
from recipe_ocr_service import RecipeOCRService
from scripts import verify_live_models


class BillingError(Exception):
    status_code = 402
    body = {"error": {"type": "insufficient_quota", "message": "Insufficient credits"}}


class APITieringAndQuotasTests(unittest.TestCase):
    def setUp(self):
        import api

        self.api = api
        self.old_db = api.db
        self.env = patch.dict(os.environ, {
            ai_usage.GLOBAL_LIMIT_ENV: "250",
            "ANTHROPIC_API_KEY": "owner-anthropic-key",
            "OPENAI_API_KEY": "owner-openai-key",
        })
        self.env.start()
        os.environ.pop(ai_usage.RESERVATION_ENV, None)
        os.environ.pop(ai_usage.BETA_BUDGET_ENV, None)
        os.environ.pop(ai_usage.OUTSIDE_OPENAI_KEY_ENV, None)
        os.environ.pop(ai_usage.OUTSIDE_ANTHROPIC_KEY_ENV, None)
        os.environ.pop("ASK_COMPANION_ENABLED", None)

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "tiering.db"))
        self.db.init()
        api.db = self.db
        ai_usage.configure(self.db)

        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.cook = self.db.create_user("cook@example.test", "Cook", "x")
        invites = Invitations(self.db)
        made = invites.create("kitchen", "cook@example.test", "Cook", self.owner)
        invites.accept(made["token"], "cook@example.test", self.cook)
        Consent(self.db).accept(self.cook, True, True)

    def tearDown(self):
        ai_usage.configure(None)
        self.api.db = self.old_db
        self.env.stop()
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _client_for(self, user_id):
        client = TestClient(self.api.app, raise_server_exceptions=False)
        token = secrets.token_urlsafe(16)
        self.db.create_session(
            user_id,
            self.api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_per_feature_reservations_and_25_dollar_default_budget(self):
        self.assertEqual(25, ai_usage.DEFAULT_BETA_BUDGET_USD)
        self.assertEqual(40, ai_usage.DEFAULT_DAILY_LIMIT)
        self.assertEqual(400, ai_usage.DEFAULT_MONTHLY_LIMIT)
        token = set_current_user_id(self.cook)
        try:
            ai_usage.check("v1", feature_key="voice_transcription")
            ai_usage.record("openai", "gpt-4o-mini-transcribe")
            ai_usage.check("o1", feature_key="recipe_ocr")
            ai_usage.record("openai", "gpt-5.4-mini", 1000, 300)
            ai_usage.check("c1", feature_key="kitchen_chat")
            ai_usage.record("anthropic", "claude-haiku-5-5", 1000, 200)
            ai_usage.check("d1", feature_key="deep_chat")
            ai_usage.record("anthropic", "claude-sonnet-5-5", 1000, 200)
        finally:
            reset_current_user_id(token)
        rows = self.db.connect().execute(
            "SELECT request_key, reserved_microdollars, settled_microdollars FROM ai_usage_reservations ORDER BY id"
        ).fetchall()
        by_key = {r[0]: (r[1], r[2]) for r in rows}
        self.assertEqual((10_000, 3_000), by_key["v1"])
        self.assertEqual((30_000, 2_100), by_key["o1"])
        self.assertEqual((50_000, 200), by_key["c1"])
        self.assertEqual((200_000, 6_000), by_key["d1"])

    def test_multi_round_tool_turn_consumes_one_credit_and_sums_tokens(self):
        tool_block = SimpleNamespace(type="tool_use", id="tu_1", name="echo", input={"x": 1})
        text_block = SimpleNamespace(type="text", text="All done.")
        responses = [
            SimpleNamespace(stop_reason="tool_use", content=[tool_block],
                            usage=SimpleNamespace(input_tokens=500, output_tokens=100)),
            SimpleNamespace(stop_reason="end_turn", content=[text_block],
                            usage=SimpleNamespace(input_tokens=600, output_tokens=150)),
        ]
        seen_calls = []

        class FakeMessages:
            def create(self, **kwargs):
                seen_calls.append(kwargs)
                return responses.pop(0)

        fake_client = SimpleNamespace(messages=FakeMessages(), beta=SimpleNamespace(messages=FakeMessages()))
        token = set_current_user_id(self.cook)
        try:
            with patch.object(claude_agent, "_anthropic", return_value=fake_client):
                reply = claude_agent.run(
                    "sys", [{"role": "user", "content": "help"}], [], lambda name, args: {"ok": True},
                    max_rounds=3, model=claude_agent.pilot_model_name(), feature_key="kitchen_chat",
                )
        finally:
            reset_current_user_id(token)

        self.assertEqual("All done.", reply)
        self.assertEqual(["claude-haiku-5-5", "claude-haiku-5-5"], [c["model"] for c in seen_calls])
        self.assertEqual(1, ai_usage.status(self.cook)["daily"]["used"])
        row = self.db.connect().execute(
            "SELECT calls, input_tokens, output_tokens FROM ai_daily_usage WHERE user_id=?",
            (self.cook,),
        ).fetchone()
        self.assertEqual((1, 1100, 250), tuple(row))

    def test_claude_create_parameters_match_model_capabilities(self):
        plain_calls, beta_calls = [], []

        class PlainMessages:
            def create(self, **kwargs):
                plain_calls.append(kwargs)
                return SimpleNamespace(stop_reason="end_turn", content=[], usage=None)

        class BetaMessages:
            def create(self, **kwargs):
                beta_calls.append(kwargs)
                return SimpleNamespace(stop_reason="end_turn", content=[], usage=None)

        fake_client = SimpleNamespace(messages=PlainMessages(), beta=SimpleNamespace(messages=BetaMessages()))
        token = set_current_user_id(self.owner)
        try:
            with patch.object(claude_agent, "_anthropic", return_value=fake_client):
                claude_agent.create("sys", [{"role": "user", "content": "hi"}], [], model="claude-haiku-5-5")
                claude_agent.create("sys", [{"role": "user", "content": "hi"}], [], model="claude-haiku-4-5")
                claude_agent.create("sys", [{"role": "user", "content": "hi"}], [], model="claude-sonnet-5-5")
        finally:
            reset_current_user_id(token)

        # Haiku 5.5: standard messages.create, keeps output_config.effort, no server-side fallback beta.
        self.assertEqual(2, len(plain_calls))
        self.assertEqual("claude-haiku-5-5", plain_calls[0]["model"])
        self.assertEqual({"effort": "low"}, plain_calls[0]["output_config"])
        self.assertNotIn("fallbacks", plain_calls[0])
        self.assertNotIn("betas", plain_calls[0])

        # Haiku 4.5: standard messages.create, omits output_config (4.5 rejects effort with HTTP 400).
        self.assertEqual("claude-haiku-4-5", plain_calls[1]["model"])
        self.assertNotIn("output_config", plain_calls[1])
        self.assertNotIn("fallbacks", plain_calls[1])

        # Sonnet 5.5: beta.messages.create with effort + server-side fallback.
        self.assertEqual(1, len(beta_calls))
        self.assertEqual("claude-sonnet-5-5", beta_calls[0]["model"])
        self.assertEqual({"effort": "low"}, beta_calls[0]["output_config"])
        self.assertEqual("default", beta_calls[0]["fallbacks"])

    def test_kitchen_dock_uses_haiku_by_default_and_deep_help_uses_scoped_sonnet(self):
        client = self._client_for(self.cook)
        # Dock renders the Deep checkbox, named for the deep model, with the daily count (Studio #382).
        page = client.get("/apps/recipes")
        self.assertIn('id="ask-deep"', page.text)
        self.assertIn("Deep (Claude Sonnet) · 3/3 today", page.text)
        self.assertNotIn("Deep Help", page.text)
        # Outside accounts can't open the full Ask Deeter page, so the pop-up is their only Deep checkbox.
        full = client.get("/ask", follow_redirects=False)
        self.assertEqual(303, full.status_code)

        calls = []

        def fake_answer(setup, text, history=(), page_url="", page_title="", **kwargs):
            calls.append((setup, kwargs))
            return {"reply": "Answer ready.", "do": []}

        with patch.object(self.api.dieter_chat, "answer", side_effect=fake_answer):
            res_everyday = client.post("/api/dieter/action", json={
                "content": "What can I swap for buttermilk?",
                "page_url": "/apps/recipes",
                "page_title": "Kitchen",
            })
            res_deep = client.post("/api/dieter/action", json={
                "content": "Plan a whole week of dinners from my recipes.",
                "page_url": "/apps/recipes",
                "page_title": "Kitchen",
                "deep_help": True,
            })

        self.assertEqual(200, res_everyday.status_code)
        self.assertEqual("everyday", res_everyday.json()["tier"])
        self.assertEqual("claude-haiku-5-5", res_everyday.json()["model"])
        self.assertEqual("claude-haiku-5-5", calls[0][1]["model"])
        self.assertEqual("kitchen_chat", calls[0][1]["feature_key"])

        self.assertEqual(200, res_deep.status_code)
        self.assertEqual("deep", res_deep.json()["tier"])
        self.assertEqual("claude-sonnet-5-5", res_deep.json()["model"])
        self.assertEqual("claude-sonnet-5-5", calls[1][1]["model"])
        self.assertEqual("deep_chat", calls[1][1]["feature_key"])

    def test_deep_help_stops_at_3_per_day_while_everyday_chat_still_works(self):
        token = set_current_user_id(self.cook)
        try:
            for idx in range(3):
                ai_usage.check(f"deep-{idx}", feature_key="deep_chat")
                ai_usage.record("anthropic", "claude-sonnet-5-5", 200, 50)
            with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "Deep turns"):
                ai_usage.check("deep-4", feature_key="deep_chat")
            # Everyday Kitchen chat is still allowed!
            ai_usage.check("everyday-after-deep", feature_key="kitchen_chat")
            ai_usage.record("anthropic", "claude-haiku-5-5", 200, 50)
        finally:
            reset_current_user_id(token)
        st = ai_usage.status(self.cook)
        self.assertEqual(0, st["deep"]["daily_remaining"])
        self.assertEqual(3, st["deep"]["used_today"])
        self.assertEqual(36, st["daily"]["remaining"])

    def test_outside_user_capped_keys_isolate_metered_users_from_owner_keys(self):
        with patch.dict(os.environ, {
            ai_usage.OUTSIDE_OPENAI_KEY_ENV: "outside-openai-capped",
            ai_usage.OUTSIDE_ANTHROPIC_KEY_ENV: "outside-anthropic-capped",
        }):
            tok_owner = set_current_user_id(self.owner)
            try:
                self.assertEqual("owner-openai-key", ai_usage.openai_api_key())
                self.assertEqual("owner-anthropic-key", ai_usage.anthropic_api_key())
            finally:
                reset_current_user_id(tok_owner)

            tok_cook = set_current_user_id(self.cook)
            try:
                self.assertEqual("outside-openai-capped", ai_usage.openai_api_key())
                self.assertEqual("outside-anthropic-capped", ai_usage.anthropic_api_key())
            finally:
                reset_current_user_id(tok_cook)

    def test_recipe_ocr_propagates_billing_rejection_and_refunds_credit(self):
        img_path = Path(self.tmp.name) / "card.png"
        verify_live_models._sample_recipe_png(img_path)
        svc = RecipeOCRService(self.tmp.name)

        class FailingCompletions:
            def create(self, **kwargs):
                raise BillingError()

        fake_openai = SimpleNamespace(OpenAI=lambda **kw: SimpleNamespace(
            chat=SimpleNamespace(completions=FailingCompletions())))
        tok = set_current_user_id(self.cook)
        try:
            with patch.dict(sys.modules, {"openai": fake_openai}):
                with self.assertRaises(ai_usage.ProviderUnavailable):
                    svc.extract_group({"id": 1, "label": "Card",
                                       "images": [{"filename": "card.png", "side": "front",
                                                   "content_type": "image/png", "original_filename": "card.png"}]})
        finally:
            reset_current_user_id(tok)
        self.assertEqual(0, ai_usage.status(self.cook)["daily"]["used"])

    def test_companion_kill_switch_and_included_recipe_context_bound(self):
        fake_companion = SimpleNamespace(capability=lambda uid, provider: {"models": ("gpt-5.4",)})
        with patch.object(chat_routes, "_ask_companion", fake_companion):
            self.assertTrue(chat_routes._ask_providers("general.ask")[0]["available"])
            with patch.dict(os.environ, {"ASK_COMPANION_ENABLED": "false"}):
                self.assertFalse(chat_routes._ask_providers("general.ask")[0]["available"])

        with patch.object(chat_routes, "_ask_page_context", lambda req, page: "A" * 6000):
            bounded = chat_routes._included_page_context(
                None, {"capability": "kitchen.assistance"}, "/apps/recipes/meals/1"
            )
        self.assertEqual(2400, len(bounded))

    def test_owner_dock_matches_haiku_default_and_deep_help_toggle_parity(self):
        client = self._client_for(self.owner)
        page = client.get("/apps/recipes")
        self.assertEqual(200, page.status_code)
        self.assertIn('id="ask-deep"', page.text)
        self.assertIn("Deep (Claude Sonnet)", page.text)

        calls = []

        def fake_answer(setup, text, history=(), page_url="", page_title="", **kwargs):
            calls.append((setup, kwargs))
            return {"reply": "Owner reply.", "do": []}

        with patch.object(self.api.dieter_chat, "answer", side_effect=fake_answer):
            res_everyday = client.post("/api/dieter/action", json={
                "content": "What is for dinner?",
                "page_url": "/apps/recipes",
                "page_title": "Kitchen",
            })
            res_deep = client.post("/api/dieter/action", json={
                "content": "Plan a whole week of meals.",
                "page_url": "/apps/recipes",
                "page_title": "Kitchen",
                "deep_help": True,
            })

        self.assertEqual(200, res_everyday.status_code)
        self.assertEqual("everyday", res_everyday.json()["tier"])
        self.assertEqual("claude-haiku-5-5", res_everyday.json()["model_id"])
        self.assertEqual("claude-haiku-5-5", calls[0][1]["model"])

        self.assertEqual(200, res_deep.status_code)
        self.assertEqual("deep", res_deep.json()["tier"])
        self.assertEqual("claude-sonnet-5-5", res_deep.json()["model_id"])
        self.assertEqual("claude-sonnet-5-5", calls[1][1]["model"])

    def test_verify_live_models_dry_run_reports_all_pricing_known(self):
        snapshot = verify_live_models.inventory_snapshot()
        self.assertEqual("gpt-5.4-mini", snapshot["models"]["recipe_ocr"])
        self.assertTrue(all(snapshot["pricing_known"].values()), snapshot["pricing_known"])
        self.assertEqual(0, verify_live_models.main(["--json"]))

    def test_recipe_ocr_uses_gpt_5_4_mini_high_detail_and_refunds_transient_failure(self):
        img_path = Path(self.tmp.name) / "handwritten.png"
        verify_live_models._sample_recipe_png(img_path)
        with patch.dict(os.environ, {"RECIPE_OCR_MODEL": "", "OPENAI_MODEL": ""}):
            svc = RecipeOCRService(self.tmp.name)
        self.assertEqual("gpt-5.4-mini", svc.model)

        seen = []

        class FakeCompletions:
            def create(self, **kwargs):
                seen.append(kwargs)
                if len(seen) == 1:
                    raise RuntimeError("transient network timeout")
                content = json.dumps({
                    "title": "Grandma's Chili",
                    "ingredients_text": "1 lb ground beef\n1/2 tsp cumin",
                    "instructions_text": "Brown beef.\nSimmer with cumin.",
                    "sections": [],
                    "details": {},
                })
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                    usage=SimpleNamespace(prompt_tokens=1800, completion_tokens=400),
                )

        fake_openai = SimpleNamespace(OpenAI=lambda **kw: SimpleNamespace(
            chat=SimpleNamespace(completions=FakeCompletions())))
        group = {
            "id": 1,
            "label": "Grandma Chili",
            "images": [{"filename": "handwritten.png", "side": "front",
                        "content_type": "image/png", "original_filename": "handwritten.png"}],
        }
        tok = set_current_user_id(self.cook)
        try:
            with patch.dict(sys.modules, {"openai": fake_openai}):
                failed = svc.extract_group(group)
                self.assertEqual("error", failed["status"])
                # Transient error must release the reserved daily call.
                self.assertEqual(0, ai_usage.status(self.cook)["daily"]["used"])

                ok = svc.extract_group(group)
                self.assertEqual("extracted", ok["status"])
                self.assertEqual(1, ai_usage.status(self.cook)["daily"]["used"])
        finally:
            reset_current_user_id(tok)

        req = seen[1]
        self.assertEqual("gpt-5.4-mini", req["model"])
        self.assertNotIn("temperature", req)
        self.assertEqual("low", req["reasoning_effort"])
        image_parts = [p for p in req["messages"][1]["content"] if p.get("type") == "image_url"]
        self.assertEqual("high", image_parts[0]["image_url"]["detail"])

    def test_recipe_ocr_two_pass_cleanup_uses_one_daily_credit(self):
        img_path = Path(self.tmp.name) / "card2.png"
        verify_live_models._sample_recipe_png(img_path)
        with patch.dict(os.environ, {"RECIPE_OCR_MODEL": "gpt-5.4-mini", "RECIPE_CLEANUP_MODEL": "gpt-5.4-mini"}):
            svc = RecipeOCRService(self.tmp.name)

        calls = []

        class TwoPassCompletions:
            def create(self, **kwargs):
                calls.append(kwargs)
                content = json.dumps({
                    "title": "Handwritten Scones",
                    "ingredients_text": "2 cups flour\n1/2 cup cream",
                    "instructions_text": "Mix and bake at 400 F.",
                    "sections": [],
                    "details": {},
                })
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                    usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=300),
                )

        fake_openai = SimpleNamespace(OpenAI=lambda **kw: SimpleNamespace(
            chat=SimpleNamespace(completions=TwoPassCompletions())))
        tok = set_current_user_id(self.cook)
        try:
            with patch.dict(sys.modules, {"openai": fake_openai}):
                out = svc.extract_group({
                    "id": 2,
                    "label": "Scones",
                    "images": [{"filename": "card2.png", "side": "front",
                                "content_type": "image/png", "original_filename": "card2.png"}],
                })
                self.assertEqual("extracted", out["status"])
                self.assertEqual(2, len(calls))
                # Two passes still count as 1 recipe scan against the daily limit.
                self.assertEqual(1, ai_usage.status(self.cook)["daily"]["used"])
        finally:
            reset_current_user_id(tok)

    def test_kitchen_create_recipe_saves_private_recipe_for_signed_in_cook(self):
        from apps.kitchen import connector as kitchen_connector
        from apps.kitchen.shopping import router as shopping_router

        old_shopping_db = shopping_router._state.get("db")
        shopping_router._state["db"] = self.db
        try:
            tok = set_current_user_id(self.cook)
            try:
                created = kitchen_connector.create_recipe({
                    "title": "Mom's Banana Bread",
                    "ingredients": "3 ripe bananas\n1/3 cup melted butter\n1 1/2 cups flour",
                    "instructions": "Mash bananas.\nMix dry ingredients.\nBake at 350 F for 55 minutes.",
                    "source": "Mom's recipe box",
                })
            finally:
                reset_current_user_id(tok)

            self.assertEqual("private", created["visibility"])
            self.assertEqual("Mom's Banana Bread", created["title"])
            self.assertIn(f"/apps/recipes/meals/{created['recipe_id']}", created["url"])

            row = self.db.connect().execute(
                "SELECT user_id, visibility, source_attribution, ingredients_text "
                "FROM recipe_complete_meals WHERE id=?",
                (created["recipe_id"],),
            ).fetchone()
            self.assertEqual(self.cook, row["user_id"])
            self.assertEqual("private", row["visibility"])
            self.assertEqual("Mom's recipe box", row["source_attribution"])
            self.assertIn("3 ripe bananas", row["ingredients_text"])
        finally:
            shopping_router._state["db"] = old_shopping_db


if __name__ == "__main__":
    unittest.main()
