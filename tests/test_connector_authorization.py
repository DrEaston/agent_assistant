import json
import tempfile
import unittest
from pathlib import Path

from core.connector.authorization import ConnectorAuthorization


class ConnectorAuthorizationRevocationTests(unittest.TestCase):
    def test_revoked_client_stays_denied_across_families_and_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            audit = Path(folder) / "audit.jsonl"
            gate = ConnectorAuthorization(audit_path=audit)
            client = {"id": 1, "connector_client": "client-a", "connector_app": "Claude"}
            other = {"id": 2, "connector_client": "client-b", "connector_app": "Claude"}
            visible = {"studio_list_reports", "memory_search"}
            self.assertTrue(gate.check(client, "memory_search", visible))
            gate.revoke_client("client-a", "controller", "synthetic compromise")
            self.assertFalse(gate.check(client, "memory_search", visible))
            self.assertFalse(gate.check(client, "studio_list_reports", visible))
            self.assertTrue(gate.check(other, "memory_search", visible))
            records = [json.loads(line) for line in audit.read_text().splitlines()]
            self.assertEqual("client_revoked", records[1]["kind"])
            self.assertEqual("client_revoked", records[2]["reason"])


if __name__ == "__main__":
    unittest.main()
