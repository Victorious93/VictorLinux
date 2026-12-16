"""Owner-selected checksum handoff, with an in-process coordinator and synthetic bytes."""
import hashlib
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import cli, linux_worker, workflows
from victorfleet.client_api import ClientAPI
from victorfleet.protocol import ProtocolError, envelope
from victorfleet.scheduler import Coordinator
from victorfleet.store import Store


class OwnerChecksumWorkflow(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "synthetic.txt"
        self.data = b"owner-selected synthetic checksum fixture"
        self.path.write_bytes(self.data)
        self.store = Store(Path(root.name) / "state")
        self.addCleanup(self.store.close)
        self.coord = Coordinator(self.store, {"plan_approval": False})
        workflows.register(self.coord)
        self.worker = {"id": "fixture-checksum-worker"}
        with self.store.tx() as db:
            for device in ("fixture-other-worker", self.worker["id"]):
                db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) "
                           "VALUES(?,?,?,?,?,?)", (device, "Fixture", "fixture-key", device, device, self.coord.now()))
        for device in ("fixture-other-worker", self.worker["id"]):
            self.coord.handle({"id": device}, envelope("hello", device, "coordinator", {
                "capabilities": linux_worker.capabilities(inputs=True),
                "app_version": "fixture-1", "running": [],
            }))

    def propose(self):
        spec = workflows.owner_checksum_plan(str(self.path), self.worker["id"])
        plan = self.coord.submit_plan(spec, auto_approve=False)
        self.coord.tick()
        self.assertEqual(self.store.q("SELECT id FROM artifacts"), [])
        self.assertEqual(self.coord.drain(self.worker["id"]), [])
        return plan

    def test_cli_submits_only_an_unapproved_named_worker_plan(self):
        with patch.object(cli, "call", return_value={"plan": "fixture"}) as call, patch.object(cli, "show"):
            self.assertIsNone(cli.main(["workflow", "checksum", "--file", str(self.path),
                                        "--device", self.worker["id"]]))
        method, route, body = call.call_args.args
        self.assertEqual((method, route), ("POST", "/plans"))
        self.assertIs(body["auto_approve"], False)
        self.assertEqual(body["spec"]["jobs"][1]["device"], self.worker["id"])

    def test_only_the_named_worker_gets_exact_bytes_after_approval(self):
        plan = self.propose()
        self.coord.approve_plan(plan)
        self.coord.tick()
        self.assertEqual(self.coord.drain("fixture-other-worker"), [])
        offer, = self.coord.drain(self.worker["id"])
        self.assertEqual(offer["type"], "assignment")
        self.assertEqual(offer["payload"]["op"], linux_worker.INPUT_OP)
        self.assertEqual(offer["payload"]["args"], {})
        self.assertNotIn(str(self.path), json.dumps(offer))
        ref, = offer["payload"]["inputs"]
        artifact = self.store.one("SELECT * FROM artifacts WHERE id=?", (ref["artifact_id"],))
        staged = (Path(self.store.dir) / "artifacts" / artifact["rel_path"]).read_bytes()
        self.assertEqual(staged, self.data)
        self.assertEqual(ref["sha256"], hashlib.sha256(self.data).hexdigest())

    def test_changed_file_is_not_staged_or_assigned(self):
        plan = self.propose()
        self.path.write_bytes(b"x" * len(self.data))
        self.coord.approve_plan(plan)
        self.coord.tick()
        self.assertEqual(self.store.q("SELECT id FROM artifacts"), [])
        self.assertEqual(self.coord.drain(self.worker["id"]), [])
        stage = self.store.one("SELECT state,error_json FROM jobs WHERE id=?", (f"{plan}.produce",))
        self.assertEqual(stage["state"], "failed")
        error = json.loads(stage["error_json"])["message"]
        self.assertIn("changed after it was selected", error)
        self.assertNotIn(str(self.path), error)

    def test_checksum_staging_cannot_be_granted_to_an_agent_client(self):
        api = ClientAPI(self.store, self.coord)
        with self.assertRaises(ProtocolError):
            api.create({"name": "fixture", "project": "fixture",
                        "operations": ["coordinator.stage_checksum_input"]})

    def test_refuses_symlinks_directories_named_pipes_and_oversize_files(self):
        link = self.path.with_name("symlink")
        link.symlink_to(self.path)
        pipe = self.path.with_name("pipe")
        os.mkfifo(pipe)
        large = self.path.with_name("oversize")
        with large.open("wb") as f:
            f.truncate((1 << 20) + 1)
        for p in (link, self.path.parent, pipe, large):
            with self.subTest(p=p.name), self.assertRaises(ValueError):
                workflows.owner_checksum_plan(str(p), self.worker["id"])
