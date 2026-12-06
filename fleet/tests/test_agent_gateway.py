"""Gateway integration tests against the real coordinator TLS/SQLite boundary."""
import json
import os
import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet.agent_gateway import GatewayError, ProposalClient, load_credential, build_server
from victorfleet.server import FleetService
from victorfleet.cli import UnixConn


class GatewayIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.svc = FleetService(tmp.name, {"port": 0, "plan_approval": False}).start()
        self.addCleanup(self.svc.stop)
        self.url = "https://127.0.0.1:" + str(self.svc.port)
        self.pin = self.svc.fingerprint
        self.spec = {"title": "Review", "jobs": [{"key": "hash", "op": "hash_files"}]}

    def admin(self, method, path, body=None):
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            return json.loads(r.read())
        finally:
            conn.close()

    def issue(self, name):
        return self.admin("POST", "/clients", {"name": name, "project": "p1", "operations": ["hash_files"]})

    def client(self, info, pin=None, project="p1"):
        return ProposalClient(self.url, pin or self.pin, project, info["credential"])

    def test_proposal_isolation_replay_and_withdraw(self):
        one = self.client(self.issue("agent-one"))
        two = self.client(self.issue("agent-two"))
        result = one.submit("stable-id", self.spec)
        self.assertEqual(result["state"], "proposed")
        plan = result["plan"]
        self.assertEqual(one.submit("stable-id", self.spec)["plan"], plan)
        self.assertEqual(one.status(plan)["state"], "proposed")
        with self.assertRaisesRegex(GatewayError, "409|conflicts"):
            one.submit("stable-id", dict(self.spec, title="Different"))
        with self.assertRaisesRegex(GatewayError, "404"):
            two.status(plan)
        with self.assertRaisesRegex(GatewayError, "404"):
            two.withdraw(plan)
        self.svc.coord.tick()
        self.assertEqual(self.svc.store.one("SELECT state FROM jobs WHERE plan_id=?", (plan,))["state"], "queued")
        one.withdraw(plan)
        self.assertEqual(one.status(plan)["state"], "cancelled")

    def test_scope_and_revoke(self):
        info = self.issue("agent")
        one = self.client(info)
        with self.assertRaisesRegex(GatewayError, "401"):
            self.client(info, project="other").submit("bad-project", self.spec)
        with self.assertRaisesRegex(GatewayError, "400"):
            one.submit("bad-op", {"jobs": [{"key": "a", "op": "coordinator.stage_files"}]})
        plan = one.submit("owner-review", self.spec)["plan"]
        self.admin("POST", "/plans/" + plan + "/approve")
        with self.assertRaisesRegex(GatewayError, "400"):
            one.withdraw(plan)
        self.admin("POST", "/clients/" + info["client_id"] + "/revoke")
        with self.assertRaisesRegex(GatewayError, "401"):
            one.status(plan)

    def test_wrong_pin_sends_no_request(self):
        one = self.client(self.issue("pin-test"), pin="0" * 64)
        with patch("victorfleet.agent_gateway.http.client.HTTPSConnection.request") as request:
            with self.assertRaisesRegex(GatewayError, "pin mismatch"):
                one.submit("never-sent", self.spec)
            request.assert_not_called()
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) n FROM plans")["n"], 0)

    def test_local_validation(self):
        one = self.client(self.issue("validation"))
        with self.assertRaises(GatewayError):
            ProposalClient("https://8.8.8.8:443", self.pin, "p1", "x" * 32)
        with patch.object(one, "_request") as request:
            for path in ("../approve", "abc/withdraw", "", "%2F", "a" * 32, "plan-" + "a" * 12 + "/withdraw"):
                with self.assertRaises(GatewayError):
                    one.status(path)
            with self.assertRaises(GatewayError):
                one.submit("valid", dict(self.spec, auto_approve=True))
            with self.assertRaises(GatewayError):
                one.submit("valid", {"jobs": [{"key": "a", "op": "hash_files", "requires_root": True}]})
            request.assert_not_called()

    def test_credential_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "token"
            token = self.issue("secret-file")["credential"]
            p.write_text(token + "\n")
            p.chmod(0o600)
            self.assertEqual(load_credential(p), token)
            link = Path(d) / "link"
            link.symlink_to(p)
            with self.assertRaises(GatewayError):
                load_credential(link)
            p.chmod(0o644)
            with self.assertRaises(GatewayError):
                load_credential(p)

    @unittest.skipUnless(os.environ.get("VICTOR_TEST_MCP") == "1", "optional SDK smoke test")
    def test_sdk_tools(self):
        import asyncio
        server = build_server(self.client(self.issue("sdk")))
        async def check():
            tools = await server.list_tools()
            self.assertEqual({t.name for t in tools},
                             {"submit_proposal", "get_proposal_status", "withdraw_proposal"})
            result = await server.call_tool("submit_proposal", {"request_id": "sdk-id", "spec": self.spec})
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["state"], "proposed")
            plan_id = result.structured_content["plan"]
            status = await server.call_tool("get_proposal_status", {"plan_id": plan_id})
            self.assertFalse(status.is_error)
            self.assertEqual(status.structured_content["plan"], plan_id)
            withdrawn = await server.call_tool("withdraw_proposal", {"plan_id": plan_id})
            self.assertFalse(withdrawn.is_error)
            self.assertEqual(withdrawn.structured_content["state"], "cancelled")
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
