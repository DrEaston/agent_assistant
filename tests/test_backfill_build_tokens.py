import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("backfill_build_tokens", ROOT / "scripts" / "backfill_build_tokens.py")
backfill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backfill)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Database(str(self.root / "test.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(self.token))
        chats = ChatStore(self.db)
        self.builds = Builds(self.db, chats, dispatch=lambda *_: None)
        chat = chats.create("Backfill")
        cursor = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,model,report_id,created_at,updated_at) "
            "VALUES (?,1,'x','replied','codex',117,1000,1100)", (chat["id"],))
        self.db._commit()
        self.build_id = cursor.lastrowid

    def session(self, name, timestamp, total=None):
        rows = [{"type": "session_meta", "payload": {"id": name, "timestamp": timestamp}}]
        if total is not None:
            rows.append({"type": "event_msg", "payload": {"type": "token_count",
                         "info": {"total_token_usage": total}}})
        (self.root / f"{name}.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    def test_reliable_cumulative_session_is_backfilled_once(self):
        self.session("session-1", "1970-01-01T00:17:30Z", {"input_tokens": 20, "output_tokens": 5})
        first = backfill.backfill(self.db, self.root)
        second = backfill.backfill(self.db, self.root)
        self.assertEqual((1, 1), (first["scanned"], first["written"]))
        self.assertEqual(1, second["written"])
        rows = UsageMonitor(self.db).build_usage(1, self.build_id)
        self.assertEqual((1, 20, 5), (len(rows), rows[0]["input_tokens"], rows[0]["output_tokens"]))

    def test_missing_and_ambiguous_sessions_are_skipped(self):
        self.session("missing", "1970-01-01T00:17:30Z")
        chat = ChatStore(self.db).create("Overlap")
        self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,model,report_id,created_at,updated_at) "
            "VALUES (?,1,'x','replied','codex',117,1000,1100)", (chat["id"],))
        self.db._commit()
        self.session("ambiguous", "1970-01-01T00:17:30Z", {"input_tokens": 4})
        result = backfill.backfill(self.db, self.root)
        self.assertEqual((1, 1, 0), (result["missing_data"], result["ambiguous"], result["written"]))


if __name__ == "__main__":
    unittest.main()
