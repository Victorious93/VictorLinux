"""The worker's hello and heartbeat carry a vos_resources block only when it offers inference. No network, no model."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_fleet  # noqa: F401  (puts fleet/ on sys.path, as the other tests do)
from victorfleet import linux_resources as lr
from victorfleet import linux_worker as lw
from victorfleet.vos_resources import validate_vos_resources

MEMINFO = {"MemTotal": 16 << 30, "MemAvailable": 8 << 30}


class Model:
    model = "victor-local"

    def __init__(self, error=None):
        self.error = error

    def available(self):
        if self.error:
            raise self.error


class Dropped:
    """Transport that never answers: the worker has queued its messages and nothing else happens."""
    def request(self, path, body):
        raise lw.ConnectionLost("test")


class WorkerResourcesTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j = lw.Journal(Path(tmp.name) / "journal")
        self.addCleanup(lambda: self.j.close())
        p = patch.object(lr, "read_meminfo", lambda: dict(MEMINFO))
        p.start()
        self.addCleanup(p.stop)

    def sent(self, model):
        w = lw.Worker(self.j, Dropped(), "dev1", model=model)
        with self.assertRaises(lw.ConnectionLost):
            w.exchange()
        return [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing ORDER BY rowid")]

    def test_no_model_means_no_block_anywhere(self):
        self.assertNotIn("vos_resources", lw.capabilities())
        for m in self.sent(None):
            self.assertNotIn("vos_resources", m["payload"].get("capabilities", m["payload"]))

    def test_hello_and_heartbeat_carry_a_valid_ready_block(self):
        hello, beat = self.sent(Model())
        self.assertEqual((hello["type"], beat["type"]), ("hello", "heartbeat"))
        for block in (hello["payload"]["capabilities"]["vos_resources"], beat["payload"]["vos_resources"]):
            validate_vos_resources(block)
            self.assertTrue(block["inference_ready"])
            self.assertEqual(block["ai_budget_bytes"], 7 << 30)  # 8 GiB available minus 1 GiB headroom

    def test_unavailable_model_is_reported_not_ready_in_both_messages(self):
        hello, beat = self.sent(Model(lw.local_inference.InferenceError("unavailable", "no server")))
        self.assertFalse(hello["payload"]["capabilities"]["vos_resources"]["inference_ready"])
        self.assertFalse(beat["payload"]["vos_resources"]["inference_ready"])

    def test_unreadable_meminfo_sends_no_block_so_the_budget_is_not_trusted(self):
        with patch.object(lr, "read_meminfo", side_effect=lr.ResourceError("x")):
            hello, beat = self.sent(Model())
        self.assertNotIn("vos_resources", hello["payload"]["capabilities"])
        self.assertNotIn("vos_resources", beat["payload"])


if __name__ == "__main__":
    unittest.main()
