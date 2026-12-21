"""Studio #326: synthetic checks for the existing Kitchen MCP authorization boundary."""

import unittest

from core.connector.oauth import usable


class Studio326UserSponsoredAIReadinessTests(unittest.TestCase):
    def test_pending_disabled_and_guest_accounts_cannot_authenticate_to_mcp(self):
        base = {"id": 41, "role": "member"}
        self.assertIsNone(usable({**base, "status": "pending"}))
        self.assertIsNone(usable({**base, "status": "disabled"}))
        self.assertIsNone(usable({**base, "status": "active", "role": "guest"}))
        self.assertEqual(41, usable({**base, "status": "active"})["id"])

    def test_kitchen_membership_is_checked_at_discovery_and_execution(self):
        from apps.kitchen.connector import KitchenToolSet
        from core.connector.tools import Tool, ToolError

        class MembershipCheckedTools(KitchenToolSet):
            allowed = True

            def _allowed(self, user):
                return self.allowed

        tools = MembershipCheckedTools("kitchen", [
            Tool("kitchen_probe", "Probe", "Synthetic read", lambda args: {"ok": True}, read_only=True),
        ])
        user = {"id": 42, "connector_app": "Claude"}
        self.assertEqual(["kitchen_probe"], [tool["name"] for tool in tools.list(user)])
        self.assertEqual({"ok": True}, tools.call("kitchen_probe", {}, user))

        # Simulate membership removal after a client cached tools/list. A direct/guessed call is rechecked.
        tools.allowed = False
        self.assertEqual([], tools.list(user))
        with self.assertRaisesRegex(ToolError, "no longer has Kitchen access"):
            tools.call("kitchen_probe", {}, user)


if __name__ == "__main__":
    unittest.main()
