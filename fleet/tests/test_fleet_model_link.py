"""Model Link on the fleet coordinator: simulated phones, real TLS, real SQLite.

Each phone enrolls with the real pairing secret and speaks the real worker API over a pinned
certificate. The owner sets a per-device allowlist through the private admin socket (the same
path as `victor-fleet model-link`). This is not Android and no phone app was run.
"""
import io
import json
from unittest.mock import patch
from types import SimpleNamespace
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from simworker import SimWorker  # noqa: E402
from victorfleet import cli, model_link
from victorfleet.store import Store
from victorfleet.scheduler import Coordinator
from victorfleet.protocol import envelope
from victorfleet.server import AdminHandler
from victorfleet.cli import UnixConn  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402

INFER = {"inference.run": {"available": True, "granted": True},
         "hash_files": {"available": True, "granted": True}}


class FleetModelLinkTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fleet-model-link-")
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}).start()
        self.coord = self.svc.coord

    def tearDown(self):
        self.svc.stop()

    def phone(self, name):
        worker = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, name, ops=dict(INFER), max_concurrent=2)
        status, body = worker.enroll(self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(status, 200, body)
        self.assertEqual(worker.hello()[0], 200)
        return worker

    def call(self, method, path, body=None):
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"{}")
        finally:
            conn.close()

    def link(self, device, body):
        status, payload = self.call("POST", "/devices/%s/model-link" % device, body)
        self.assertEqual(status, 200, payload)
        return payload

    def infer(self, device, model, key="run"):
        return self.coord.submit_plan({"jobs": [{"key": key, "op": "inference.run", "device": device,
                                                  "args": {"model_id": model, "prompt": "hi"}, "idempotent": True}]})

    def job(self, pid, key="run"):
        return self.svc.store.one("SELECT * FROM jobs WHERE id=?", ("%s.%s" % (pid, key),))

    def assigned(self, pid, key="run"):
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", ("%s.%s" % (pid, key),))
        return None if row is None else row["device_id"]

    def reason(self, device_id, pid, key="run"):
        device = self.svc.store.one("SELECT * FROM devices WHERE id=?", (device_id,))
        return self.coord._eligible(device, self.job(pid, key))[1]

    def test_two_phones_keep_separate_allowlists(self):
        pixel, galaxy = self.phone("Pixel 8"), self.phone("Galaxy S24")
        self.link(pixel.device_id, {"models": ["victor-local"], "rpm": 30})
        self.link(galaxy.device_id, {"models": ["other-model"], "rpm": 30})
        own = self.infer(pixel.device_id, "victor-local")
        other = self.infer(pixel.device_id, "other-model", "other")
        theirs = self.infer(galaxy.device_id, "other-model")
        self.coord.tick()
        self.assertEqual(self.assigned(own), pixel.device_id)
        self.assertIsNone(self.assigned(other, "other"))
        self.assertEqual(self.reason(pixel.device_id, other, "other"), "model not on this device's allowlist")
        self.assertEqual(self.assigned(theirs), galaxy.device_id)
        status, rows = self.call("GET", "/model-link")
        self.assertEqual(status, 200)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id[pixel.device_id]["model_link"]["models"], ["victor-local"])
        self.assertEqual(by_id[galaxy.device_id]["model_link"]["models"], ["other-model"])
        blob = json.dumps(rows)
        self.assertNotIn(pixel.token, blob)
        self.assertNotIn(galaxy.token, blob)
        self.assertNotIn("hi", blob)

    def test_rate_limit_is_per_device(self):
        pixel, galaxy = self.phone("Pixel 8"), self.phone("Galaxy S24")
        self.link(pixel.device_id, {"models": ["victor-local"], "rpm": 1})
        self.link(galaxy.device_id, {"models": "*", "rpm": 0})
        first = self.infer(pixel.device_id, "victor-local", "one")
        self.coord.tick()
        self.assertEqual(self.assigned(first, "one"), pixel.device_id)
        second = self.infer(pixel.device_id, "victor-local", "two")
        other = self.infer(galaxy.device_id, "victor-local")
        self.coord.tick()
        self.assertIsNone(self.assigned(second, "two"))
        self.assertEqual(self.reason(pixel.device_id, second, "two"), "model link rate limit")
        self.assertEqual(self.assigned(other), galaxy.device_id)

    def test_pause_blocks_inference_only_and_revoke_is_per_device(self):
        pixel, galaxy = self.phone("Pixel 8"), self.phone("Galaxy S24")
        self.link(pixel.device_id, {"models": "*", "rpm": 0})
        self.link(pixel.device_id, {"paused": True})
        self.link(galaxy.device_id, {"models": ["victor-local"], "rpm": 10})
        digest = self.coord.submit_plan({"jobs": [{"key": "sum", "op": "hash_files", "device": pixel.device_id, "args": {}}]})
        blocked = self.infer(pixel.device_id, "victor-local")
        allowed = self.infer(galaxy.device_id, "victor-local")
        self.coord.tick()
        self.assertEqual(self.assigned(digest, "sum"), pixel.device_id)
        self.assertIsNone(self.assigned(blocked))
        self.assertEqual(self.reason(pixel.device_id, blocked), "model link paused on this device")
        self.assertEqual(self.assigned(allowed), galaxy.device_id)
        self.coord.revoke_device(pixel.device_id)
        self.assertEqual(pixel.exchange()[0], 401)
        self.assertEqual(galaxy.hello()[0], 200)
        again = self.infer(galaxy.device_id, "victor-local", "again")
        self.coord.tick()
        self.assertEqual(self.assigned(again, "again"), galaxy.device_id)
        self.assertIsNone(self.svc.store.one(
            "SELECT device_id FROM attempts a JOIN jobs j ON j.id=a.job_id WHERE a.device_id=? AND j.id=?",
            (pixel.device_id, "%s.again" % again)))

    def test_unset_policy_still_assigns_inference_run(self):
        pixel = self.phone("Pixel 8")
        pid = self.infer(pixel.device_id, "victor-local")
        self.coord.tick()
        self.assertEqual(self.assigned(pid), pixel.device_id)
        self.assertIsNone(self.call("GET", "/model-link")[1][0]["model_link"])

    def test_bad_policy_is_refused_and_unreadable_policy_fails_closed(self):
        pixel = self.phone("Pixel 8")
        status, payload = self.call("POST", "/devices/%s/model-link" % pixel.device_id, {"models": ["../secret.gguf"], "rpm": 1})
        self.assertEqual(status, 400, payload)
        status, payload = self.call("POST", "/devices/%s/model-link" % pixel.device_id, {"rpm": 1})
        self.assertEqual(status, 400, payload)
        self.link(pixel.device_id, {"models": ["victor-local"], "rpm": 5})
        self.svc.store.db.execute("UPDATE devices SET model_link_json=? WHERE id=?", ("{", pixel.device_id))
        pid = self.infer(pixel.device_id, "victor-local")
        self.coord.tick()
        self.assertIsNone(self.assigned(pid))
        self.assertEqual(self.reason(pixel.device_id, pid), "model link policy on this device is unreadable")

    def test_cli_sets_the_allowlist_without_printing_the_credential(self):
        pixel = self.phone("Pixel 8")
        env = dict(os.environ, VICTOR_FLEET_DIR=self.dir, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        proc = subprocess.run([sys.executable, "-m", "victorfleet.cli", "model-link", "set", pixel.device_id,
                               "--models", "victor-local,other-model", "--rpm", "3"],
                              capture_output=True, text=True, env=env, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = json.loads(proc.stdout)
        self.assertEqual(body["model_link"], {"models": ["victor-local", "other-model"], "rpm": 3, "paused": False})
        self.assertNotIn(pixel.token, proc.stdout + proc.stderr)
        listed = subprocess.run([sys.executable, "-m", "victorfleet.cli", "model-link", "list"],
                                capture_output=True, text=True, env=env, check=False)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("victor-local", listed.stdout)
        self.assertNotIn(pixel.token, listed.stdout)
        cleared = subprocess.run([sys.executable, "-m", "victorfleet.cli", "model-link", "clear", pixel.device_id],
                                 capture_output=True, text=True, env=env, check=False)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertIsNone(json.loads(cleared.stdout)["model_link"])
        pid = self.infer(pixel.device_id, "not-on-the-old-list")
        self.coord.tick()
        self.assertEqual(self.assigned(pid), pixel.device_id)


class VictorRouteTest(unittest.TestCase):
    """Exercise CLI parsing, admin dispatch and SQLite in-process without binding sockets."""
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "state")
        self.addCleanup(self.store.close)
        self.coord = Coordinator(self.store, {"plan_approval": False})

    def call(self, method, path, body):
        handler = AdminHandler.__new__(AdminHandler)
        handler.service = SimpleNamespace(coord=self.coord, store=self.store)
        handler.path = path
        handler._body = lambda limit: json.dumps(body)
        with patch.object(handler, "_json") as send:
            handler._dispatch(method)
        return send.call_args.args

    def candidate(self, alias, passed=90, latency=100, advertise=True):
        with self.store.tx() as db:
            db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) VALUES(?,?,?,?,?,?)",
                       (alias, "Fixture", "fixture-key", alias, alias, self.coord.now()))
        op = dict(available=True, granted=True)
        if advertise:
            op["model_id"] = alias
        caps = {"operations": {"inference.run": op}, "device_state": {},
                "vos_resources": dict(schema=1, profile="balanced", thermal="none", inference_ready=True,
                                      ram_total_bytes=4096, ram_available_bytes=2048, ai_budget_bytes=1024)}
        self.coord.handle({"id": alias}, envelope("hello", alias, "coordinator", {
            "capabilities": caps, "app_version": "fixture-1", "running": []}))
        return dict(device=alias, model_id=alias, passed=passed, total=100,
                    p95_ms=latency, estimated_bytes=1024)

    def test_victorroute_cli_ranks_without_dispatch(self):
        slow = self.candidate("slow", 97, 200)
        fast = self.candidate("fast", 97, 100)
        weak = self.candidate("weak", 89, 1)
        spec = dict(app="VictorSMS", task="draft", candidates=[slow, weak, fast])
        with patch.object(cli, "call", side_effect=lambda m, path, body: self.call(m, path, body)[1]), \
                patch.object(cli, "show") as show, patch("sys.stdin", io.StringIO(json.dumps(spec))):
            cli.main(["victorroute", "-"])
        result = show.call_args.args[0]
        self.assertTrue(result["preview_only"])
        self.assertEqual(result["selected"], fast)
        self.assertEqual(result["eligible"], [fast, slow])
        self.assertEqual(result["rejected"][0]["model_id"], "weak")
        self.assertFalse(self.store.q("SELECT id FROM jobs"))

    def test_victorroute_rechecks_policy_and_resources(self):
        top = self.candidate("top", 99)
        alt = self.candidate("alt")
        spec = dict(app="VictorBots", task="chat", candidates=[alt, top])
        self.assertEqual(self.call("POST", "/victorroute", spec)[1]["selected"], top)
        model_link.apply(self.store, top["device"], {"models": ["top"]})
        model_link.apply(self.store, top["device"], {"paused": True})
        self.assertEqual(self.call("POST", "/victorroute", spec)[1]["selected"], alt)
        alt["estimated_bytes"] += 1
        result = self.call("POST", "/victorroute", spec)[1]
        self.assertIsNone(result["selected"])
        self.assertIn("insufficient AI memory budget", [r["reason"] for r in result["rejected"]])

    def test_victorroute_alias_and_legacy(self):
        row = self.candidate("loaded")
        self.candidate("legacy", advertise=False)
        spec = dict(app="VictorSMS", task="draft", candidates=[
            dict(row, model_id="wrong"), dict(row, device="legacy")])
        self.assertIsNone(self.call("POST", "/victorroute", spec)[1]["selected"])
        pid = self.coord.submit_plan({"jobs": [{"key": "run", "op": "inference.run",
            "device": row["device"], "args": {"model_id": "wrong", "prompt": "hi"}}]})
        self.coord.tick()
        self.assertFalse(self.store.q("SELECT * FROM attempts"))
        job = self.store.one("SELECT * FROM jobs WHERE id=?", (pid + ".run",))
        device = self.store.one("SELECT * FROM devices WHERE id=?", (row["device"],))
        self.assertEqual(self.coord._eligible(device, job), (False, "worker offers a different model"))

    def test_victorroute_rejects_malformed_input(self):
        row = self.candidate("test")
        for rows in ([row, row], [dict(row, passed=True)], [dict(row, prompt="private")], []):
            spec = dict(app="VictorSMS", task="draft", candidates=rows)
            self.assertEqual(self.call("POST", "/victorroute", spec)[0], 400)


if __name__ == "__main__":
    unittest.main()
