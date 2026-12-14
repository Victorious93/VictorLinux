"""Opt-in MCP subprocess smoke against a synthetic loopback coordinator.

Run with VICTOR_TEST_MCP=1 and the pinned optional gateway SDK installed.
No models, devices, jobs executing, or production credentials are involved.
"""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

FLEET = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLEET))
from victorfleet.server import FleetService, ThreadedHTTPS, WorkerHandler, tls_per_connection
from victorfleet.tlsutil import server_context


@unittest.skipUnless(os.environ.get("VICTOR_TEST_MCP") == "1", "optional gateway SDK and subprocess smoke")
class AgentStdioSmoke(unittest.TestCase):
    def test_gateway_process_is_proposal_only(self):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters

        with tempfile.TemporaryDirectory() as work:
            service = FleetService(work, {"port": 0})
            try:
                # Run the real restricted HTTPS handler without exposing the
                # administrative Unix socket, which is not part of this test.
                handler = type("SyntheticHandler", (WorkerHandler,), {"service": service})
                with ThreadedHTTPS(("127.0.0.1", 0), handler) as listener:
                    tls_per_connection(listener, server_context(service.crt, service.key))
                    thread = threading.Thread(target=listener.serve_forever, daemon=True)
                    thread.start()
                    try:
                        token = service.clients.create({
                            "name": "stdio-fixture", "project": "fixture", "operations": ["hash_files"],
                        })["credential"]
                        token_file = Path(work) / "proposal-only.credential"
                        with os.fdopen(os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                            stream.write(token + "\n")
                        params = StdioServerParameters(
                            command=sys.executable, args=["-m", "victorfleet.agent_gateway"], cwd=FLEET,
                            env={
                                "PYTHONPATH": os.pathsep.join(
                                    filter(None, [str(FLEET), os.environ.get("PYTHONPATH", "")])
                                ),
                                "VICTOR_AGENT_URL": f"https://127.0.0.1:{listener.server_port}",
                                "VICTOR_AGENT_CERT_SHA256": service.fingerprint,
                                "VICTOR_AGENT_PROJECT": "fixture",
                                "VICTOR_AGENT_CREDENTIAL_FILE": str(token_file),
                            },
                        )

                        other_client = service.clients.create({
                            "name": "other-stdio-fixture", "project": "fixture", "operations": ["hash_files"],
                        })
                        other_file = Path(work) / "other-proposal.credential"
                        with os.fdopen(os.open(other_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                            stream.write(other_client["credential"] + "\n")
                        other_params = StdioServerParameters(
                            command=params.command, args=params.args, cwd=params.cwd,
                            env={**params.env, "VICTOR_AGENT_CREDENTIAL_FILE": str(other_file)},
                        )

                        async def exercise():
                            async with Client(params, read_timeout_seconds=10) as client:
                                tools = await client.list_tools()
                                self.assertIsNone(tools.next_cursor)
                                self.assertEqual({tool.name for tool in tools.tools},
                                                 {"submit_proposal", "get_proposal_status", "withdraw_proposal"})
                                request = {"request_id": "stdio-draft", "spec": {
                                    "title": "Synthetic proposal", "jobs": [{"key": "hash", "op": "hash_files"}],
                                }}
                                offered = await client.call_tool("submit_proposal", request)
                                self.assertFalse(offered.is_error)
                                self.assertEqual(offered.structured_content["state"], "proposed")
                                plan = offered.structured_content["plan"]
                                duplicate = await client.call_tool("submit_proposal", request)
                                self.assertFalse(duplicate.is_error)
                                self.assertEqual(duplicate.structured_content["plan"], plan)
                                status = await client.call_tool("get_proposal_status", {"plan_id": plan})
                                self.assertFalse(status.is_error)
                                self.assertEqual(status.structured_content["state"], "proposed")
                                # Two real gateway processes, same project and permission,
                                # but independent proposal clients. Only the creator may read.
                                async with Client(other_params, read_timeout_seconds=10) as other:
                                    refused = await other.call_tool("get_proposal_status", {"plan_id": plan})
                                    self.assertTrue(refused.is_error)
                                    self.assertIsNone(refused.structured_content)
                                    for item in refused.content:
                                        self.assertNotIn(plan, getattr(item, "text", ""))
                                        self.assertNotIn("Synthetic proposal", getattr(item, "text", ""))
                                    # Revoke through the owner-side service while the SDK
                                    # session stays open. A cached credential is not a grant.
                                    own = await other.call_tool("submit_proposal", request)
                                    self.assertFalse(own.is_error)
                                    other_plan = own.structured_content["plan"]
                                    self.assertNotEqual(other_plan, plan)
                                    self.assertEqual(own.structured_content["state"], "proposed")
                                    service.clients.revoke(other_client["client_id"])
                                    for tool, arguments in (
                                        ("get_proposal_status", {"plan_id": other_plan}),
                                        ("withdraw_proposal", {"plan_id": other_plan}),
                                        ("submit_proposal", {**request, "request_id": "after-revoke"}),
                                    ):
                                        with self.subTest(tool=tool):
                                            rejected = await other.call_tool(tool, arguments)
                                            self.assertTrue(rejected.is_error)
                                            self.assertIsNone(rejected.structured_content)
                                    cancelled = service.store.one(
                                        "SELECT state FROM plans WHERE id=?", (other_plan,),
                                    )
                                    self.assertEqual(cancelled["state"], "cancelled")
                                    self.assertEqual(service.store.one(
                                        "SELECT COUNT(*) AS n FROM plans",
                                    )["n"], 2)
                                unchanged = await client.call_tool("get_proposal_status", {"plan_id": plan})
                                self.assertFalse(unchanged.is_error)
                                self.assertEqual(unchanged.structured_content, status.structured_content)
                                service.coord.tick()
                                row = service.store.one("SELECT state FROM jobs WHERE plan_id=?", (plan,))
                                self.assertEqual(row["state"], "queued")
                                withdrawn = await client.call_tool("withdraw_proposal", {"plan_id": plan})
                                self.assertFalse(withdrawn.is_error)
                                self.assertEqual(withdrawn.structured_content["state"], "cancelled")

                        asyncio.run(asyncio.wait_for(exercise(), timeout=45))
                    finally:
                        listener.shutdown()
                        thread.join(timeout=5)
            finally:
                service.store.close()
