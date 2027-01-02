"""Reflect uses the signed-in athlete and server binding, never model-supplied IDs."""
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.trainer import connector, recovery, reflections, routes, shoes
from core.connector import subscription
from database import Database, set_current_user_id, reset_current_user_id
from scripts.ask_deeter_bakeoff import cases, models
from scripts.ask_deeter_bakeoff.reflections import examples, training_examples, TURNS


class ReflectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import api
        cls.api = api

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "runs.db"))
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.uid = self.db.create_user("one@example.org", "One", "x", "admin")
        self.other = self.db.create_user("two@example.org", "Two", "x", "admin")
        self.addCleanup(reset_current_user_id, set_current_user_id(self.uid))
        self.enterContext(patch.object(self.api, "db", self.db))
        self.enterContext(patch.dict(routes._state, db=self.db))
        self.enterContext(patch.object(self.api, "is_kitchen_pilot_user", return_value=False))
        self.enterContext(patch.object(self.api, "is_trainer_pilot_user", return_value=False))
        self.turn = self.enterContext(patch.object(self.api.chat_routes, "subscription_turn"))
        self.paid = self.enterContext(patch.object(self.api.claude_agent, "create"))
        self.store = shoes.ShoeStore(self.db)
        self.store._conn()
        self.workout = self.add_run("A1", "08:00")
        self.url = f"/apps/trainer?reflection_workout_id={self.workout}"
        self.msg = self.api.DieterActionMessage(content=TURNS[0], page_url=self.url)
        self.bind()

    def add_run(self, key, at, user=None):
        row = self.conn.execute("INSERT INTO trainer_imported_workouts "
                                "(source,external_id,user_id,activity_type,workout_category,title,started_at,distance_meters) "
                                "VALUES ('coros',?,?,'Run','Run','Run',?,1800)",
                                (key, user or self.uid, "2026-05-07T" + at + ":00"))
        self.db._commit()
        return row.lastrowid

    def bind(self):
        opened = self.api.open_reflection(self.msg)
        self.assertIn("Send saves", opened["prompt"])
        self.msg.reflect_thread = opened["token"]
        self.msg.submission = secrets.token_hex(12)

    def send(self, text=None):
        if text is not None:
            self.msg.content = text
            self.msg.submission = secrets.token_hex(12)
        return self.api.api_dieter_action(self.msg, None)

    def test_selected_run_two_turns_retry_and_week(self):
        near = self.add_run("A2", "08:15")
        replaced = self.add_run("A3", "08:16")
        self.conn.execute("UPDATE trainer_imported_workouts SET strava_deleted_at='held' WHERE id=?", (replaced,))
        self.assertEqual(self.db.get_trainer_weekly_run_summaries(self.uid)[0]["run_count"], 2)
        for row in examples()[:2] + [examples()[3]]:
            self.turn.return_value = {"text": json.dumps(row["expected"])}
            answer = self.send(row["message"])
            self.assertTrue(answer.get("reflection_saved"), answer)
            self.assertNotIn("Strava", answer["assistant_message"])
            self.send()
            saved = self.store.for_run(self.workout)
            self.assertEqual(saved["feel"], row["effort"])
            self.assertEqual(saved["note"], " ".join(row["context"] + [row["message"]]))
        self.assertFalse(self.store.for_run(near)["note"])
        self.assertIn(TURNS[0], self.turn.call_args.args[1])
        self.assertNotIn("reflection_workout_id", self.turn.call_args.args[1])
        self.paid.assert_not_called()

    def test_combined_note_and_wrong_write_tools(self):
        combined = examples()[2]
        for name, args in (("trainer_injury_record", {"statement": "Unrelated"}),
                           ("trainer_save_recovery", {"answer": "Unrelated"})):
            self.turn.return_value = {"text": json.dumps({"tool": name, "args": args})}
            self.assertFalse(self.send(combined["message"]).get("reflection_saved"))
        self.turn.return_value = {"text": json.dumps(combined["expected"])}
        self.assertTrue(self.send(combined["message"]).get("reflection_saved"))
        saved = self.store.for_run(self.workout)
        self.assertEqual(saved["note"], combined["message"])
        self.assertIsNone(saved["feel"])

    def test_holdout(self):
        from scripts.ask_deeter_bakeoff import router_ablation
        splits = router_ablation.multi_app_splits()
        for key, phrase in (("train", "Back pain"), ("hard_cases", "Toe pain")):
            rows = [r for r in splits[key] if phrase in r["prompt"]]
            self.assertEqual([r["expected"] for r in rows], ["clarify"])
        self.assertFalse({r["message"] for r in training_examples()[:3]} &
                         {r["message"] for r in examples()[:3]})

    def test_detail_rejects_conflicts_foreign_and_stale(self):
        foreign = self.add_run("B1", "09:00", self.other)
        for url in (self.url + "&reflection_workout_id=", self.url.replace("?", "/run/B1?"),
                    f"/apps/trainer?reflection_workout_id={foreign}", self.url + "x"):
            with self.assertRaises(ValueError):
                reflections.open_note(self.db, url)
        self.msg.page_url = self.url.replace("?", "/run/A1?")
        self.assertFalse(self.send().get("reflection_saved"))
        self.turn.assert_not_called()
        self.bind()
        def replace(*args):
            self.conn.execute("UPDATE trainer_imported_workouts SET strava_deleted_at='gone'")
            return {"text": json.dumps(examples()[0]["expected"])}
        self.turn.side_effect = replace
        self.assertFalse(self.send().get("reflection_saved"))
        self.turn.assert_called_once()
        self.assertFalse(self.store.for_run(self.workout)["note"])

    def test_closed_policy(self):
        with patch.object(self.api.dieter_chat, "prime") as prime:
            self.api.dieter_chat_warm()
            prime.assert_not_called()
        for bad in (None, "junk", '{"reply":"Saved!"}', '{"tool":"trainer_save_recovery","args":{}}',
                    '{"tool":"trainer_save_run_reflection","args":{"target":"selected","feel":3}}'):
            self.turn.return_value = {"text": bad}
            self.assertFalse(self.send().get("reflection_saved"))
        self.assertFalse(self.store.for_run(self.workout)["note"])
        self.paid.assert_not_called()

    def test_explicit_clear_form_and_connector(self):
        self.store.save(self.workout, feel=7)
        self.store.save(self.workout, note="Windy")
        self.assertEqual(self.store.for_run(self.workout)["feel"], 7)
        connector.save_run_reflection(dict(run_id="A1", clear_feel=True))
        self.assertIsNone(self.store.for_run(self.workout)["feel"])
        self.store.save(self.workout, feel=4)
        routes.after_run(self.workout, "", "clear", "", "", "")
        self.assertIsNone(self.store.for_run(self.workout)["feel"])
        self.assertEqual(self.store.for_run(self.workout)["note"], "Windy")

    def test_shoe_preview_is_bound_and_single_use(self):
        pair = self.store.add("Track")
        self.msg = self.api.DieterActionMessage(page_url="/apps/trainer/run/A1", content="I wore Track")
        self.turn.return_value = {"text": json.dumps({"tool": "trainer_set_run_shoes",
                                                       "args": {"run_id": "A1", "shoe_id": pair}})}
        result = self.send()
        self.assertIn("Track", result["assistant_message"])
        self.assertFalse(self.store.for_run(self.workout)["shoe"])
        self.msg.confirmation_token = result["confirmation_token"]
        self.send()
        self.assertEqual(self.store.for_run(self.workout)["shoe"], "Track")
        self.assertNotIn("Saved", self.send()["assistant_message"])
        self.paid.assert_not_called()

    def test_read_then_answer_and_dock_selection(self):
        self.msg = self.api.DieterActionMessage(page_url="/apps/trainer", content="Which shoes?")
        self.turn.side_effect = [{"text": '{"tool":"trainer_shoes","args":{}}'}, {"text": '{"reply":"No pairs."}'}]
        self.assertEqual(self.send()["assistant_message"], "No pairs.")
        self.assertEqual(self.turn.call_count, 2)
        self.msg.page_url = "/"
        self.turn.side_effect = None
        self.turn.return_value = {"text": '{"reply":"Hi."}'}
        with patch.object(self.api.chat_routes, "dock_companion_active", return_value=True):
            self.assertEqual(self.send("Hi")["assistant_message"], "Hi.")
        self.paid.assert_not_called()

    def test_pilot_denial_precedes_inference(self):
        with patch.object(self.api, "is_trainer_pilot_user", return_value=True), \
                patch("apps.trainer.source_policy.trainer_ai_access", return_value={"allowed": False, "reason": "No"}):
            self.assertEqual(self.send()["assistant_message"], "No")
        self.turn.assert_not_called()
        self.paid.assert_not_called()

    def test_only_the_selected_prompt_is_settled(self):
        conn = recovery.ensure(self.db)
        for key in ("A1", "B1"):
            conn.execute("INSERT INTO tr_recovery_checkins (user_id,run_ids,asked_at) VALUES (?,?,1)",
                         (self.uid, json.dumps([key])))
        self.db._commit()
        self.turn.return_value = {"text": json.dumps(examples()[0]["expected"])}
        with patch("apps.trainer.reflections.notify.store", return_value=None):
            self.assertTrue(self.send().get("reflection_saved"))
        rows = conn.execute("SELECT answer FROM tr_recovery_checkins ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], [TURNS[0], ""])

    def test_retry_table_upgrade(self):
        self.conn.execute("ALTER TABLE tr_reflect_sends RENAME TO old_receipts")
        self.conn.execute("CREATE TABLE tr_reflect_sends(token TEXT, submission TEXT, PRIMARY KEY(token, submission))")
        self.bind()
        self.turn.return_value = {"text": json.dumps(examples()[0]["expected"])}
        self.assertTrue(self.send().get("reflection_saved"))
        self.assertTrue(self.send().get("reflection_saved"))
        self.turn.assert_called_once()

    def test_reused_id_with_different_words_is_rejected(self):
        self.turn.return_value = {"text": json.dumps(examples()[0]["expected"])}
        self.send()
        self.msg.content = "Other note"
        self.assertFalse(self.send().get("reflection_saved"))
        self.turn.assert_called_once()

    def test_strict_protocol_and_router(self):
        for raw in ('{"reply":"a","reply":"b"}', '{"reply":"ok","args":{}}', '[]', '{"reply":false}',
                    '{"tool":"x","args":{"n":true}}', '{"reply":"' + "x"*3001 + '"}'):
            with self.assertRaises(ValueError):
                subscription.parse(raw, {"x": {"type": "object", "properties": {"n": {"type": "integer"}}}})
        for text in TURNS:
            self.assertIn(("clarify", text, None), cases.TEST)
            self.assertEqual(models.Lexical().route(text).ranked, ["clarify"])
