import json
import os
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
