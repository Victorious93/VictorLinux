"""Offline checks for the Codex request sequence, not host interoperability."""
from pathlib import Path
import unittest

from smoke_codex_gateway import check_proposal_calls


class CodexProposalSmokeTests(unittest.TestCase):
    def check_fixture(self, *, attempts=0, error=False, retry="fixture-plan"):
        calls = []

        def respond(number, method, params):
            calls.append((number, method, params))
            if number == 3:
                return {"thread": {"id": "fixture-thread"}}
            data = {
                "plan": retry if number == 5 else "fixture-plan",
                "state": "cancelled" if number == 7 else "proposed",
                "jobs": [{"attempts": attempts}],
            }
            return {"structuredContent": data, "isError": error}

        check_proposal_calls(respond, Path("/fixture"))
        return calls

    def test_only_proposal_tools_are_called_without_a_model_turn(self):
        calls = self.check_fixture()
        self.assertEqual(calls[0], (3, "thread/start", {
            "cwd": "/fixture", "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only",
        }))
        self.assertEqual([method for _, method, _ in calls[1:]], ["mcpServer/tool/call"] * 4)
        tools = [params for _, _, params in calls[1:]]
        self.assertEqual([p["tool"] for p in tools], [
            "submit_proposal", "submit_proposal", "get_proposal_status", "withdraw_proposal",
        ])
        self.assertEqual(tools[0], tools[1])
        self.assertTrue(all(p["server"] == "victor-fleet" and p["threadId"] == "fixture-thread"
                            for p in tools))
        self.assertEqual(tools[2]["arguments"], {"plan_id": "fixture-plan"})
        self.assertEqual(tools[2]["arguments"], tools[3]["arguments"])

    def test_an_attempt_before_approval_fails(self):
        with self.assertRaisesRegex(RuntimeError, "single unassigned job"):
            self.check_fixture(attempts=1)

    def test_a_retry_with_a_new_plan_fails(self):
        with self.assertRaisesRegex(RuntimeError, "one unapproved plan"):
            self.check_fixture(retry="another-plan")

    def test_a_tool_error_is_never_counted_as_success(self):
        with self.assertRaisesRegex(RuntimeError, "tool returned an error"):
            self.check_fixture(error=True)


if __name__ == "__main__":
    unittest.main()
