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
        self.assertIn("1</strong><span class=\"small muted\">Memos logged", self.client.get("/apps/assistant/diligence").text)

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
