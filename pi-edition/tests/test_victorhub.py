"""VictorHub software acceptance. Temporary coordinator only. No PC wake or real devices."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PI = Path(__file__).resolve().parents[1]
ROOT = PI.parent
sys.path[:0] = [str(PI / "scripts"), str(ROOT / "fleet"), str(ROOT / "fleet/tests")]
import stage_victorhub as package
from simworker import SimWorker
from victorfleet import cli, server
from victorfleet.protocol import ProtocolError


class ProfileTests(unittest.TestCase):
    def test_profile_and_pin(self):
        pin = package.read_pin()
        self.assertEqual(len(pin["sha256"]), 10)
        for digest in pin["sha256"].values():
            self.assertRegex(digest, "^[a-f0-9]{64}$")
        self.assertIn("LICENSE", pin["sha256"])
        self.assertNotIn("hub/install.sh", pin["sha256"])
        build = (PI / "build.sh").read_text()
        self.assertIn('if [ "$PROFILE" = pi-server ]; then', build)
        self.assertIn("stage_victorhub.py", build)
        self.assertIn("PI_DESKTOP=0", (PI / "profiles/pi-server.env").read_text())
        self.assertIn("PI_LLAMACPP=%s", build)

    def test_mismatch_stops_before_staging(self):
        with tempfile.TemporaryDirectory() as work, patch.object(
                subprocess, "check_output", return_value=b"changed"):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                package.stage(Path(work), Path(work))
            self.assertEqual(list(Path(work).iterdir()), [])

    def test_config_is_explicit_and_reversible(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, VICTOR_FLEET_DIR=work):
            self.assertEqual(server.load_config(work)["max_devices"], 4)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(["config", "--max-devices", "6"])
            self.assertFalse(Path(work, "config.json").exists())
            for cap in (5, 4):
                with contextlib.redirect_stdout(io.StringIO()):
                    cli.main(["config", "--max-devices", str(cap)])
                self.assertEqual(server.load_config(work), dict(server.DEFAULT_CONFIG, max_devices=cap))
            self.assertFalse(Path(work, "admin.sock").exists())

    def test_enrollment_and_last_slot(self):
        with tempfile.TemporaryDirectory() as work:
            service = server.FleetService(directory=work, cfg_override={"max_devices": 5})
            try:
                for index in range(6):
                    worker = SimWorker("127.0.0.1", 0, service.fingerprint)
                    self.addCleanup(shutil.rmtree, worker.tmp)
                    # Pass the signed request directly into the real enrollment path.
                    worker.req = lambda method, path, body: (200, service.enroll(body), None)
                    proof = service.store.create_pairing(600, None)
                    if index < 5:
                        self.assertEqual(worker.enroll(proof)[0], 200)
                    else:
                        with self.assertRaises(ProtocolError) as refused:
                            worker.enroll(proof)
                        self.assertEqual(refused.exception.code, "quota_exceeded")
                self.assertEqual(len(service.coord._devices()), 5)
            finally:
                service.stop()


@unittest.skipUnless(os.getenv("VICTORHUB_TEST_SOURCE"), "set VICTORHUB_TEST_SOURCE to pinned Git checkout")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        package.stage(self.root, Path(os.environ["VICTORHUB_TEST_SOURCE"]))
        self.binary = self.root / "usr/local/bin/victorhub"

    def snapshot(self, *args):
        return json.loads(subprocess.check_output([self.binary, "status", "--json", *args]))

    def test_installed_command(self):
        self.assertNotIn("fleet", self.snapshot())
        self.assertEqual(self.snapshot("--fleet-dir", str(self.root))["fleet"], {"status": "unavailable"})
        self.assertFalse((self.root / "etc").exists())
        self.assertFalse((self.root / "admin.sock").exists())
        self.assertEqual(json.loads((self.root / "usr/share/victorlinux/victorhub.lock.json").read_text()),
                         package.read_pin())

    def test_live_private_coordinator(self):
        work = self.root / "state"
        work.mkdir(mode=0o700)
        now = [1700000000.0]
        service = server.FleetService(directory=str(work), cfg_override={"max_devices": 5, "port": 0},
                                      clock=lambda: now[0])
        self.addCleanup(service.stop)
        service.start()
        workers = []
        for index in range(5):
            ops = {"linux.hash_files": {"available": True, "granted": True}} if index == 4 else None
            worker = SimWorker(service.bind, service.port, service.fingerprint, name=f"private-{index}", ops=ops)
            self.addCleanup(shutil.rmtree, worker.tmp)
            self.assertEqual(worker.enroll(service.pairing_payload()["pairing_secret"])[0], 200)
            self.assertEqual(worker.hello()[0], 200)
            workers.append(worker)

        def fleet():
            data = self.snapshot("--fleet-dir", str(work))["fleet"]
            self.assertNotIn("private-", json.dumps(data))
            return data

        rows = fleet()["paired"]
        self.assertCountEqual([row["kind"] for row in rows], ["Phone"] * 4 + ["Linux"])
        self.assertTrue(all(row["connected"] for row in rows))
        now[0] += 60
        self.assertTrue(all(not row["connected"] and "battery_percent" not in row for row in fleet()["paired"]))
        phone = workers[0]
        self.assertEqual(phone.hello()[0], 200)
        with service.store.tx() as db:
            db.execute("UPDATE devices SET paused=1 WHERE id=?", (phone.device_id,))
        self.assertTrue(any(row["connected"] and row["paused"] for row in fleet()["paired"]))
        with service.store.tx() as db:
            db.execute("UPDATE devices SET state='revoked' WHERE id=?", (phone.device_id,))
        self.assertEqual(len(fleet()["paired"]), 4)
