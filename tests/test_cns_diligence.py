import json
import os
import tempfile
import unittest
import secrets
from datetime import datetime, timedelta
from unittest.mock import patch

from apps.assistant.diligence import adapter
from apps.assistant.diligence.store import DiligenceStore
from database import Database, reset_current_user_id, set_current_user_id


def payload(nct_id="NCT12345678"):
    return {"protocolSection": {
        "identificationModule": {"nctId": nct_id, "briefTitle": "Synthetic CNS study", "officialTitle": "Full title"},
        "statusModule": {"overallStatus": "RECRUITING", "primaryCompletionDateStruct": {"date": "2027-04"},
                         "studyFirstPostDateStruct": {"date": "2026-01-02"}},
        "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Example Sponsor"}},
        "conditionsModule": {"conditions": ["Condition A"]},
        "designModule": {"phases": ["PHASE2"], "enrollmentInfo": {"count": 120}},
        "armsInterventionsModule": {"armGroups": [{"label": "Active"}],
                                    "interventions": [{"name": "Example drug", "type": "DRUG"}]},
        "outcomesModule": {"primaryOutcomes": [{"measure": "Primary measure"}],
                           "secondaryOutcomes": [{"measure": "Secondary measure"}]},
    }}


class AdapterTests(unittest.TestCase):
    def test_validates_nct_ids(self):
        self.assertEqual(adapter.normalize_nct_id(" nct12345678 "), "NCT12345678")
        for bad in ("", "12345678", "NCT123", "NCT12345678/x"):
            with self.subTest(bad=bad), self.assertRaises(adapter.TrialError):
                adapter.normalize_nct_id(bad)

    def test_fetch_uses_fixed_api_and_normalizes_payload(self):
        seen = {}
        def fetch(url, **kwargs):
            seen.update(url=url, kwargs=kwargs)
            return json.dumps(payload()).encode()
        trial = adapter.fetch_trial("NCT12345678", fetch=fetch)
        self.assertEqual(seen["url"], "https://clinicaltrials.gov/api/v2/studies/NCT12345678")
        self.assertEqual(seen["kwargs"]["max_redirects"], 0)
        self.assertEqual(trial["sponsor"], "Example Sponsor")
        self.assertEqual(trial["primary_endpoints"], ["Primary measure"])

    def test_fetch_rejects_wrong_or_malformed_response(self):
        with self.assertRaises(adapter.TrialError):
            adapter.fetch_trial("NCT12345678", fetch=lambda *_args, **_kwargs: b"not json")
        with self.assertRaises(adapter.TrialError):
            adapter.fetch_trial("NCT12345678", fetch=lambda *_args, **_kwargs: json.dumps(payload("NCT87654321")).encode())


class StoreTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = Database(self.path)
        self.store = DiligenceStore(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def test_requires_an_authenticated_owner(self):
        with self.assertRaises(PermissionError):
            self.store.trials()

    def test_trials_are_owner_scoped_and_refresh_is_deduplicated(self):
        first = adapter.normalize_trial(payload())
        token = set_current_user_id(11)
        try:
            saved = self.store.save_trial(first)
            self.assertEqual(saved["protocol"]["title"], "Synthetic CNS study")
            changed = dict(first, title="Updated title")
            self.store.save_trial(changed)
            self.assertEqual(len(self.store.trials()), 1)
            self.assertEqual(self.store.trial("NCT12345678")["protocol"]["title"], "Updated title")
            self.assertEqual(len(self.store.protocol_hash("NCT12345678")), 64)
        finally:
            reset_current_user_id(token)
        token = set_current_user_id(12)
        try:
            self.assertIsNone(self.store.trial("NCT12345678"))
            self.assertEqual(self.store.trials(), [])
        finally:
            reset_current_user_id(token)

    def test_schema_has_append_only_event_tables(self):
        token = set_current_user_id(11)
        try:
            self.store.trials()
            tables = {row[0] for row in self.db.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            reset_current_user_id(token)
        self.assertTrue({"diligence_trials", "diligence_notes", "diligence_locks", "diligence_resolutions"} <= tables)

    def test_overview_summary_and_rows_are_owner_scoped(self):
        token = set_current_user_id(11)
        try:
            self.store.save_trial(adapter.normalize_trial(payload()))
            conn = self.db.connect()
            conn.execute("INSERT INTO diligence_notes (user_id,nct_id,biology,verdict,probability) VALUES (11,?,'note','Strong',70)", ("NCT12345678",))
            conn.execute("INSERT INTO diligence_locks (user_id,nct_id,verdict,probability,protocol_hash) VALUES (11,?,'Strong',70,'hash')", ("NCT12345678",))
            lock_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO diligence_resolutions (user_id,nct_id,lock_id,outcome,brier_score) VALUES (11,?,?,1,.09)", ("NCT12345678", lock_id))
            self.db._commit()
            trials, summary = self.store.overview()
            self.assertEqual((summary["memos"], summary["locked"], summary["mean_brier"]), (1, 1, .09))
            self.assertEqual(trials[0]["verdict"], "Strong")
        finally:
            reset_current_user_id(token)
        token = set_current_user_id(12)
        try:
            self.assertEqual(self.store.overview(), ([], {"memos": 0, "locked": 0, "mean_brier": None}))
        finally:
            reset_current_user_id(token)


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import api
        from fastapi.testclient import TestClient
        cls.api, cls.client = api, TestClient(api.app)
        cls.email = "cns-diligence-test@example.com"
        api.db.connect().execute("DELETE FROM users WHERE email=?", (cls.email,))
        cls.user_id = api.db.create_user(cls.email, "CNS Test", "x", "admin")
        api.db.connect().execute("UPDATE users SET role='admin', status='active' WHERE email=?", (cls.email,))
        api.db._commit()
        session = secrets.token_urlsafe(16)
        api.db.create_session(cls.user_id, api.hash_session_token(session),
                              (datetime.utcnow() + timedelta(days=1)).isoformat())
        cls.client.cookies.set(api.SESSION_COOKIE_NAME, session)

    @classmethod
    def tearDownClass(cls):
        cls.api.db.connect().execute("DELETE FROM users WHERE email=?", (cls.email,))
        cls.api.db._commit()

    def test_watchlist_add_filter_and_offline_error(self):
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial", return_value=adapter.normalize_trial(payload())):
            response = self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT12345678"})
        self.assertIn("Synthetic CNS study", response.text)
        self.assertIn("Memos logged", response.text)
        self.assertNotIn("Synthetic CNS study", self.client.get("/apps/assistant/diligence?q=missing").text)
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial", side_effect=adapter.TrialError("offline")):
            self.assertIn("offline", self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT87654321"}).text)

    def test_reader_notes_labels_and_runway_persist(self):
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial",
                   return_value=adapter.normalize_trial(payload("NCT11112222"))):
            self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT11112222"})
        self.assertIn("/apps/assistant/diligence/NCT11112222", self.client.get("/apps/assistant/diligence").text)
        page = self.client.get("/apps/assistant/diligence/nct11112222").text
        for text in ("Full title", "Primary measure", "Example drug (DRUG)", "Runway appears when", "Not investment advice",
                     "https://clinicaltrials.gov/study/NCT11112222", 'rel="noopener noreferrer"'):
            self.assertIn(text, page)
        self.assertNotIn("style=", page)
        saved = self.client.post("/apps/assistant/diligence/NCT11112222/notes", data={
            "biology": "Bio note", "design_stats": "Stats note", "financial_context": "Money note",
            "falsification": "Kill criteria", "cash_m": "120", "quarterly_burn_m": "30"})
        for text in ("Bio note", "Stats note", "Money note", "Kill criteria", "Saved.", "12.0"):
            self.assertIn(text, saved.text)
        labels = self.client.post("/apps/assistant/diligence/NCT11112222/labels",
                                  data={"ticker": "abc", "mechanism": "  Test   mechanism "})
        self.assertIn("ABC", labels.text)
        self.assertIn("Test mechanism", labels.text)
        self.assertIn("Test mechanism", self.client.get("/apps/assistant/diligence").text)
        self.assertRegex(self.client.get("/apps/assistant/diligence").text, r"[1-9]\d*</strong><span class=\"small muted\">Memos logged")

    def test_reader_rejects_bad_input_and_unknown_trials(self):
        self.assertEqual(self.client.get("/apps/assistant/diligence/NCT99990000").status_code, 404)
        self.assertEqual(self.client.get("/apps/assistant/diligence/not-an-id").status_code, 404)
        self.assertEqual(self.client.post("/apps/assistant/diligence/NCT99990000/notes", data={}).status_code, 404)
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial",
                   return_value=adapter.normalize_trial(payload("NCT33334444"))):
            self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT33334444"})
        bad = self.client.post("/apps/assistant/diligence/NCT33334444/notes", data={"cash_m": "lots"})
        self.assertIn("Cash must be a number", bad.text)
        bad = self.client.post("/apps/assistant/diligence/NCT33334444/labels", data={"ticker": "<script>"})
        self.assertIn("A ticker is up to 10", bad.text)


    def test_draft_lock_and_resolve_flow(self):
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial",
                   return_value=adapter.normalize_trial(payload("NCT55556666"))):
            self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT55556666"})
        base = "/apps/assistant/diligence/NCT55556666"
        page = self.client.get(base).text
        self.assertIn("Nothing locked yet", page)
        self.assertNotIn("Record the outcome", page)
        self.assertNotIn("style=", page)
        self.assertIn("Probability must be between", self.client.post(
            base + "/calibration", data={"verdict": "Strong", "probability": "150"}).text)
        self.assertIn("Save a verdict and a probability", self.client.post(base + "/lock", data={"confirm": "yes"}).text)
        saved = self.client.post(base + "/calibration", data={
            "verdict": "Strong", "probability": "70", "thesis": "Pass", "paper_size": "1"})
        self.assertIn("Saved.", saved.text)
        self.assertIn("Confirm the lock", self.client.post(base + "/lock", data={}).text)
        locked = self.client.post(base + "/lock", data={"confirm": "yes"}).text
        self.assertIn("Locked 20", locked)
        self.assertIn("cannot be edited", locked)
        self.assertIn("70% locked", self.client.get("/apps/assistant/diligence").text)
        self.assertIn("Confirm the outcome", self.client.post(base + "/resolve", data={"outcome": "1"}).text)
        done = self.client.post(base + "/resolve", data={"outcome": "1", "confirm": "yes", "source_note": "Release"}).text
        for text in ("Met", "0.090", "Source: Release", "Record a correction"):
            self.assertIn(text, done)
        self.assertNotIn("Lock pre-readout stamp", done)
        again = self.client.post(base + "/resolve", data={"outcome": "0", "confirm": "yes"})
        self.assertIn("Already resolved", again.text)
        fixed = self.client.post(base + "/resolve", data={"outcome": "0", "confirm": "yes", "correction": "yes"}).text
        self.assertIn("0.490", fixed)
        self.assertIn("(correction)", fixed)
        self.assertIn("Resolved", self.client.get("/apps/assistant/diligence").text)

    def test_memo_page_download_and_links(self):
        with patch("apps.assistant.routes.diligence_adapter.fetch_trial",
                   return_value=adapter.normalize_trial(payload("NCT77778888"))):
            self.client.post("/apps/assistant/diligence/add", data={"nct_id": "NCT77778888"})
        base = "/apps/assistant/diligence/NCT77778888"
        self.client.post(base + "/notes", data={"biology": "Memo bio note", "cash_m": "60", "quarterly_burn_m": "30"})
        self.client.post(base + "/calibration", data={"verdict": "Mixed", "probability": "55"})
        self.client.post(base + "/lock", data={"confirm": "yes"})
        self.assertIn(base + "/memo", self.client.get(base).text)
        page = self.client.get(base + "/memo")
        for text in ("Memo bio note", "Mixed", "runway about 6.0 months", "not investment advice", "copy-memo",
                     base + "/memo.md"):
            self.assertIn(text, page.text)
        self.assertNotIn("style=", page.text)
        download = self.client.get(base + "/memo.md")
        self.assertEqual(download.status_code, 200)
        self.assertTrue(download.headers["content-type"].startswith("text/markdown"))
        self.assertIn("NCT77778888-memo.md", download.headers["content-disposition"])
        self.assertTrue(download.text.startswith("# NCT77778888: Synthetic CNS study"))
        self.assertEqual(self.client.get("/apps/assistant/diligence/NCT99990002/memo").status_code, 404)
        self.assertEqual(self.client.get("/apps/assistant/diligence/NCT99990002/memo.md").status_code, 404)
        self.assertIn('href="/apps/assistant/diligence"', self.client.get("/apps/assistant").text)

    def test_calibration_routes_404_for_unknown_trials(self):
        for action in ("calibration", "lock", "resolve"):
            self.assertEqual(self.client.post(f"/apps/assistant/diligence/NCT99990001/{action}", data={}).status_code, 404)


class ReaderStoreTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = Database(self.path)
        self.store = DiligenceStore(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def test_runway_uses_cash_over_quarterly_burn_times_three(self):
        self.assertEqual(adapter.runway_months(100, 50), 6)
        self.assertEqual(adapter.runway_months(0, 10), 0)
        for cash, burn in ((None, 10), (100, None), (100, 0), (100, -5)):
            self.assertIsNone(adapter.runway_months(cash, burn))

    def test_research_links_are_the_four_approved_encoded_links(self):
        trial = adapter.normalize_trial(payload())
        trial["sponsor"] = "A&B <Bio> Inc"
        links = adapter.research_links(trial)
        self.assertEqual(len(links), 4)
        self.assertTrue(all(link["url"].startswith(("https://clinicaltrials.gov/", "https://pubmed.ncbi.nlm.nih.gov/",
                                                    "https://www.sec.gov/")) for link in links))
        self.assertIn("A%26B%20%3CBio%3E%20Inc", links[3]["url"])
        self.assertIn("Example+drug+Condition+A", links[2]["url"])

    def test_notes_save_per_owner_without_touching_draft_or_locks(self):
        token = set_current_user_id(21)
        try:
            self.store.save_trial(adapter.normalize_trial(payload()))
            self.db.connect().execute("INSERT INTO diligence_notes (user_id,nct_id,verdict,probability,thesis) "
                                      "VALUES (21,'NCT12345678','Strong',65,'Draft thesis')")
            self.db.connect().execute("INSERT INTO diligence_locks (user_id,nct_id,verdict,probability,protocol_hash) "
                                      "VALUES (21,'NCT12345678','Strong',65,'hash')")
            self.db._commit()
            saved = self.store.save_notes("NCT12345678", biology=" Bio ", cash_m="1,200.5", quarterly_burn_m="")
            self.assertEqual((saved["biology"], saved["cash_m"], saved["quarterly_burn_m"]), ("Bio", 1200.5, None))
            row = self.db.connect().execute("SELECT verdict, probability, thesis FROM diligence_notes").fetchone()
            self.assertEqual(tuple(row), ("Strong", 65, "Draft thesis"))
            self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM diligence_locks").fetchone()[0], 1)
            self.assertEqual(len(self.store.save_notes("NCT12345678", biology="x" * 20000)["biology"]), 10000)
            for bad in ("-1", "nan", "inf", "abc"):
                with self.subTest(bad=bad), self.assertRaises(adapter.TrialError):
                    self.store.save_notes("NCT12345678", cash_m=bad)
        finally:
            reset_current_user_id(token)
        token = set_current_user_id(22)
        try:
            self.assertEqual(self.store.notes("NCT12345678")["biology"], "")
            with self.assertRaises(adapter.TrialError):
                self.store.save_notes("NCT12345678", biology="intrusion")
            with self.assertRaises(adapter.TrialError):
                self.store.save_labels("NCT12345678", ticker="XYZ")
        finally:
            reset_current_user_id(token)

    def test_labels_are_normalized_and_validated(self):
        token = set_current_user_id(21)
        try:
            self.store.save_trial(adapter.normalize_trial(payload()))
            trial = self.store.save_labels("NCT12345678", " brk.b ", "  GLP-1   agonist ")
            self.assertEqual((trial["ticker"], trial["mechanism"]), ("BRK.B", "GLP-1 agonist"))
            self.assertEqual(self.store.save_labels("NCT12345678", "", "")["ticker"], "")
            with self.assertRaises(adapter.TrialError):
                self.store.save_labels("NCT12345678", "TOO-LONG-TICKER")
        finally:
            reset_current_user_id(token)


if __name__ == "__main__":
    unittest.main()


class CalibrationStoreTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = Database(self.path)
        self.store = DiligenceStore(self.db)
        self.token = set_current_user_id(11)
        self.store.save_trial(adapter.normalize_trial(payload()))

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def test_brier_boundary_and_midpoint_cases(self):
        brier = DiligenceStore.brier
        self.assertEqual((brier(100, 1), brier(0, 0), brier(100, 0), brier(0, 1)), (0, 0, 1, 1))
        self.assertAlmostEqual(brier(50, 1), .25)
        self.assertAlmostEqual(brier(70, 1), .09)
        self.assertAlmostEqual(brier(70, 0), .49)

    def test_draft_validation(self):
        for bad in ({"verdict": "Great"}, {"probability": "101"}, {"probability": "-1"}, {"probability": "x"},
                    {"thesis": "Buy"}, {"paper_size": "5.5"}):
            with self.subTest(bad=bad), self.assertRaises(adapter.TrialError):
                self.store.save_draft("NCT12345678", **bad)
        with self.assertRaises(adapter.TrialError):
            self.store.save_draft("NCT99999999", "Strong", 50)
        draft = self.store.save_draft("NCT12345678", "strong", "62.5%", "long", "5")
        self.assertEqual(draft, {"verdict": "Strong", "probability": 62.5, "thesis": "Long", "paper_size": 5.0})

    def test_lock_needs_a_complete_draft_and_keeps_its_snapshot(self):
        with self.assertRaises(adapter.TrialError):
            self.store.lock("NCT12345678")
        self.store.save_draft("NCT12345678", "Strong", 70, "Long", 2)
        lock = self.store.lock("NCT12345678")
        self.assertEqual((lock["verdict"], lock["probability"], lock["thesis"], lock["paper_size"]), ("Strong", 70, "Long", 2))
        self.assertRegex(lock["locked_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(lock["protocol_hash"], self.store.protocol_hash("NCT12345678"))
        self.store.save_draft("NCT12345678", "Weak", 10)
        state = self.store.calibration("NCT12345678")
        self.assertEqual((state["lock"]["verdict"], state["lock"]["probability"]), ("Strong", 70))
        self.assertTrue(state["draft_changed"])
        self.assertEqual(state["draft"]["verdict"], "Weak")

    def test_lock_rows_cannot_be_updated(self):
        self.store.save_draft("NCT12345678", "Mixed", 40)
        self.store.lock("NCT12345678")
        self.store.resolve("NCT12345678", "1")
        conn = self.db.connect()
        for table in ("diligence_locks", "diligence_resolutions"):
            with self.subTest(table=table), self.assertRaises(Exception):
                conn.execute(f"UPDATE {table} SET user_id = 11")

    def test_resolution_scores_the_locked_probability_once_and_corrections_are_events(self):
        with self.assertRaises(adapter.TrialError):
            self.store.resolve("NCT12345678", "1")
        self.store.save_draft("NCT12345678", "Strong", 70)
        self.store.lock("NCT12345678")
        self.store.save_draft("NCT12345678", "Strong", 99)
        for bad in ("2", "", "yes"):
            with self.subTest(bad=bad), self.assertRaises(adapter.TrialError):
                self.store.resolve("NCT12345678", bad)
        with self.assertRaises(adapter.TrialError):
            self.store.resolve("NCT12345678", "1", correction=True)
        first = self.store.resolve("NCT12345678", "1", " Press   release ")
        self.assertAlmostEqual(first["brier_score"], .09)
        self.assertEqual(first["source_note"], "Press release")
        with self.assertRaises(adapter.TrialError):
            self.store.resolve("NCT12345678", "0")
        fixed = self.store.resolve("NCT12345678", "0", correction=True)
        self.assertAlmostEqual(fixed["brier_score"], .49)
        self.assertEqual((fixed["correction_of"], fixed["lock_id"]), (first["id"], first["lock_id"]))
        state = self.store.calibration("NCT12345678")
        self.assertEqual([r["outcome"] for r in state["resolutions"]], [0, 1])
        trials, summary = self.store.overview()
        self.assertAlmostEqual(summary["mean_brier"], .49)
        self.assertEqual((summary["locked"], trials[0]["verdict"]), (1, "Strong"))
        with self.assertRaises(adapter.TrialError):
            self.store.lock("NCT12345678")

    def test_relocking_before_resolution_keeps_every_lock(self):
        self.store.save_draft("NCT12345678", "Mixed", 40)
        self.store.lock("NCT12345678")
        self.store.save_draft("NCT12345678", "Strong", 80)
        self.store.lock("NCT12345678")
        state = self.store.calibration("NCT12345678")
        self.assertEqual([lock["probability"] for lock in state["locks"]], [80, 40])
        self.assertFalse(state["draft_changed"])

    def test_calibration_is_owner_scoped(self):
        self.store.save_draft("NCT12345678", "Strong", 70)
        self.store.lock("NCT12345678")
        reset_current_user_id(self.token)
        self.token = set_current_user_id(12)
        with self.assertRaises(adapter.TrialError):
            self.store.save_draft("NCT12345678", "Weak", 5)
        with self.assertRaises(adapter.TrialError):
            self.store.lock("NCT12345678")
        with self.assertRaises(adapter.TrialError):
            self.store.resolve("NCT12345678", "1")
        self.assertIsNone(self.store.calibration("NCT12345678")["lock"])


class MemoTests(unittest.TestCase):
    def _trial(self):
        trial = adapter.normalize_trial(payload())
        return {"nct_id": trial["nct_id"], "protocol": trial, "ticker": "ABC", "mechanism": "Test mechanism"}

    def test_memo_has_notes_prediction_sources_and_scope_note(self):
        from apps.assistant.diligence.memo import SCOPE_NOTE, render_memo
        lock = {"locked_at": "2026-12-19T10:00:00Z", "verdict": "Strong", "probability": 70.0, "thesis": "Pass",
                "paper_size": 1.0, "protocol_hash": "a" * 64}
        resolution = {"outcome": 1, "brier_score": .09, "resolved_at": "2027-05-01T00:00:00Z", "correction_of": None,
                      "source_note": "Release"}
        notes = {"biology": "Bio note", "design_stats": "", "financial_context": "Money", "falsification": "Kill",
                 "cash_m": 120.0, "quarterly_burn_m": 30.0}
        memo = render_memo(self._trial(), notes, {"draft": {}, "lock": lock, "resolution": resolution})
        for text in ("# NCT12345678: Synthetic CNS study", "**Example Sponsor (ABC)**", "Bio note", "_No notes yet._",
                     "Locked pre-readout on 2026-12-19T10:00:00Z UTC: **Strong**, 70% probability", "paper thesis Pass",
                     "Brier score 0.090", "runway about 12.0 months", "https://clinicaltrials.gov/study/NCT12345678",
                     SCOPE_NOTE, "not investment advice"):
            self.assertIn(text, memo)

    def test_memo_without_a_lock_says_so(self):
        from apps.assistant.diligence.memo import render_memo
        empty = {"biology": "", "design_stats": "", "financial_context": "", "falsification": "",
                 "cash_m": None, "quarterly_burn_m": None}
        self.assertIn("No prediction recorded yet", render_memo(self._trial(), empty, {"draft": {}}))
        memo = render_memo(self._trial(), empty, {"draft": {"verdict": "Weak", "probability": 15.0}})
        self.assertIn("Working draft (not locked): Weak, 15%", memo)
        self.assertNotIn("Financial snapshot", memo)