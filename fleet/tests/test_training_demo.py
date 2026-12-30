"""Synthetic exercise lifecycle and paired HTTPS contract."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing

import test_training_status as status
from victorfleet.protocol import ProtocolError
from victorfleet.training_demo import TrainingDemo

PHONE = "dev-" + "a" * 12
RUN = "synthetic-demo" + "1" * 28
OTHER = "synthetic-demo" + "2" * 28


class DemoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.demo = TrainingDemo(tmp.name, PHONE, lambda: 123)

    def command(self, action="start", run=RUN):
        raw = json.dumps(dict(action=action, run_id=run)).encode()
        return self.demo.request(PHONE, raw)["receipt"]

    def test_retry_and_complete(self):
        self.assertEqual(self.command(), self.command())
        self.demo.tick()
        self.assertEqual(self.command()["progress"]["done"], 1)
        with self.assertRaises(ProtocolError):
            self.command(run=OTHER)
        for _ in range(30):
            self.demo.tick()
        self.assertEqual(self.command("cancel")["stage"], "completed")
        with closing(sqlite3.connect(self.demo.path)) as db:
            self.assertAlmostEqual(db.execute("SELECT weight FROM runs").fetchone()[0], 2, places=2)
        self.command(run=OTHER)
        with self.assertRaises(ProtocolError):
            self.command()

    def test_cancel_and_restart(self):
        self.command()
        self.assertEqual(self.command("cancel")["stage"], "cancelled")
        self.demo.tick()
        self.assertEqual(self.command()["stage"], "cancelled")
        self.command(run=OTHER)
        self.demo.tick()
        self.demo = TrainingDemo(self.directory, PHONE, lambda: 124)
        self.assertEqual(self.command(run=OTHER)["stage"], "failed")

    def test_restrict_inputs(self):
        with self.assertRaises(ProtocolError):
            self.demo.request("dev-" + "b" * 12)
        for raw in (b'{"action":"start","action":"cancel"}', b'{"text":"private"}',
                    json.dumps(dict(action="start", run_id=RUN, file="x")).encode()):
            with self.assertRaises((ValueError, ProtocolError)):
                self.demo.request(PHONE, raw)
        self.assertIsNone(self.demo.request(PHONE)["receipt"])


class DemoRouteTest(unittest.TestCase):
    setUp = status.RouteTest.setUp
    service = status.RouteTest.service
    phone = status.RouteTest.phone

    def test_pairing_and_capability(self):
        svc = self.service(None)
        phone = self.phone(svc)
        path = "/v1/training/demo"
        body = dict(action="start", run_id=RUN)
        self.assertEqual(phone.req("POST", path, body)[0], 404)
        svc.training_demo = TrainingDemo(self.dir, phone.device_id, svc.coord.now)
        self.assertNotIn("demo", phone.req("GET", "/v1/training/receipt")[1])
        self.assertTrue(phone.req("GET", "/v1/training/receipt?demo=1")[1]["demo"])
        code, out, _ = phone.req("POST", path, body)
        self.assertEqual(code, 200, out)
        self.assertEqual(out["receipt"]["run_id"], RUN)
        body["action"] = "cancel"
        self.assertEqual(phone.req("POST", path, body)[1]["receipt"]["stage"], "cancelled")
