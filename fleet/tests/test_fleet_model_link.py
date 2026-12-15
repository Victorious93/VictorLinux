"""Model Link on the fleet coordinator: simulated phones, real TLS, real SQLite.

Each phone enrolls with the real pairing secret and speaks the real worker API over a pinned
certificate. The owner sets a per-device allowlist through the private admin socket (the same
path as `victor-fleet model-link`). This is not Android and no phone app was run.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from simworker import SimWorker  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
