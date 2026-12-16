"""Gateway integration tests against the real coordinator TLS/SQLite boundary."""
import hashlib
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
from victorfleet.client_api import ClientAPI
from victorfleet.protocol import ProtocolError, envelope
from victorfleet.scheduler import Coordinator
from victorfleet.store import Store, sha256_hex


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


class HarnessLifecycle(unittest.TestCase):
    def test_two_scoped_clients_and_one_owner_approved_checksum(self):
        # Real scheduler and SQLite state; synthetic worker and in-process client
        # calls. Companion tests cover TLS and stdio separately.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(tmp.name)
        self.addCleanup(store.close)
        coord = Coordinator(store, {"plan_approval": True})
        api = ClientAPI(store, coord)
        owner_a, owner_b = (api.create({"name": name, "project": "fixture",
                                        "operations": ["hash_files"]})
                            for name in ("agent-a", "agent-b"))
        first, second = (sha256_hex(client["credential"]) for client in (owner_a, owner_b))
        worker = {"id": "fixture-worker"}
        with store.tx() as db:
            db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) "
                       "VALUES(?,?,?,?,?,?)",
                       (worker["id"], "Fixture", "fixture-key", "fixture-pin", "fixture-token", coord.now()))

        def receive(kind, payload):
            return coord.handle(worker, envelope(kind, worker["id"], "coordinator", payload))

        receive("hello", {"capabilities": {
            "operations": {"hash_files": {"available": True, "granted": True}},
            "root": {"available": False, "granted": False},
            "device_state": {"battery_percent": 80, "charging": True, "thermal": "none",
                             "free_storage_bytes": 1 << 30},
            "max_concurrent": 1,
        }, "app_version": "fixture-1", "running": []})
        req = {"project": "fixture", "request_id": "checksum-1", "spec": {
            "title": "Checksum fixture", "jobs": [{"key": "hash", "op": "hash_files"}],
        }}
        proposed = api.submit(first, req)
        plan = proposed["plan"]
        self.assertEqual(proposed["state"], "proposed")
        self.assertEqual(api.submit(first, req)["plan"], plan)
        with self.assertRaises(ProtocolError) as foreign:
            api.status(second, plan)
        self.assertEqual(foreign.exception.code, "unknown_job")
        coord.tick()
        self.assertEqual(coord.drain(worker["id"]), [])

        coord.approve_plan(plan)
        coord.tick()
        messages = coord.drain(worker["id"])
        assignments = [m for m in messages if m["type"] == "assignment"]
        self.assertEqual(len(assignments), 1)
        assignment = assignments[0]["payload"]
        coord.ack_outbox(worker["id"], [m["msg_id"] for m in messages])
        ids = {"job_id": assignment["job_id"], "attempt": assignment["attempt"]}
        self.assertEqual(ids, {"job_id": f"{plan}.hash", "attempt": 1})
        receive("ack", ids)
        fixture = Path(tmp.name) / "synthetic.txt"
        fixture.write_bytes(b"victor-harness-fixture\n")
        digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
        receive("complete", dict(ids, result={"sha256": digest}))
        coord.tick()
        self.assertFalse(any(m["type"] == "assignment" for m in coord.drain(worker["id"])))

        result = api.status(first, plan)
        self.assertEqual(result["jobs"], [
            {"id": ids["job_id"], "op": "hash_files", "state": "succeeded", "attempts": 1},
        ])
        self.assertNotIn(digest, json.dumps(result))
        owner_record = store.one("SELECT result_json FROM jobs WHERE id=?", (ids["job_id"],))
        self.assertEqual(json.loads(owner_record["result_json"]), {
            "sha256": "b8be48a3ff1b37225663661cea997389d062757a48949ca44eafaa2610d83718",
        })
        api.revoke(owner_a["client_id"])
        for call in (lambda: api.status(first, plan),
                     lambda: api.submit(first, dict(req, request_id="new-checksum"))):
            with self.assertRaises(ProtocolError) as revoked:
                call()
            self.assertEqual(revoked.exception.code, "unauthorized")
        second_plan = api.submit(second, req)
        self.assertEqual(second_plan["state"], "proposed")
        self.assertNotEqual(second_plan["plan"], plan)
        coord.tick()
        self.assertFalse(any(m["type"] == "assignment" for m in coord.drain(worker["id"])))


if __name__ == "__main__":
    unittest.main()
